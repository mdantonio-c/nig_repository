import os
import shutil
from pathlib import Path
from typing import List, Optional

from nig.endpoints import INPUT_ROOT, OUTPUT_ROOT
from nig.services.joint_analysis import (
    JOINT_CONFIG_FILE,
    JOINT_MANIFEST_FILE,
    JOINT_RUN_CONFIG_FILE,
    JointAnalysisSelectionError,
    JointDataset,
    exome_joint_entries,
    genome_joint_enabled,
    genome_joint_entry,
    joint_workdir,
    load_joint_settings,
    require_homogeneous,
    workspace_update_mode,
    write_joint_manifest,
    write_joint_run_config,
    write_reference_marker,
)
from restapi.config import DATA_PATH
from restapi.connectors import neo4j
from restapi.connectors.celery import CeleryExt, Task
from restapi.utilities.logs import log
from snakemake import snakemake

SNAKEMAKE_DIR = Path("/snakemake")


# Early ACK: a joint update can exceed Redis' visibility timeout (#86).
@CeleryExt.task(idempotent=False, autoretry_for=(ConnectionResetError,))
def launch_joint_analysis(
    self: Task[[List[str], str, bool, Optional[str]], None],
    dataset_list: List[str],
    snakefile: str = "Joint_samples.smk",
    force: bool = False,
    study_type: Optional[str] = None,
) -> None:
    task_id = self.request.id
    log.info("Start {} joint analysis task [{}:{}]", study_type, task_id, self.name)
    graph = neo4j.get_instance()

    # Fail closed on redelivery/retry after job creation. Do not rerun an
    # update on the same workspace, even when historical duplicates exist.
    existing = graph.JointAnalysisJob.nodes.filter(uuid=task_id).all()
    if existing:
        if all(getattr(job, "status", None) == "COMPLETED" for job in existing):
            log.warning("Joint job {} already completed; execution skipped", task_id)
            return None
        raise RuntimeError(
            f"Joint job {task_id} already exists; inspect it before manual recovery"
        )

    # validate the whole cohort before creating anything (fail closed)
    if study_type is None:
        raise JointAnalysisSelectionError("Joint analysis requires a study type")
    datasets = []
    for d in dataset_list:
        dataset = graph.Dataset.nodes.get_or_none(uuid=d)
        if dataset is None:
            raise JointAnalysisSelectionError(f"Dataset {d} not found")
        datasets.append(dataset)
    require_homogeneous(datasets, study_type)
    if study_type == "genome" and not genome_joint_enabled():
        raise JointAnalysisSelectionError(
            "JOINT_GENOME_ENABLE is off, genome joint analysis not executed"
        )

    settings = load_joint_settings(SNAKEMAKE_DIR.joinpath(JOINT_CONFIG_FILE), study_type)
    reference_id = settings["reference_id"]
    workspace = Path(settings["workspace"])
    update = workspace_update_mode(
        workspace, reference_id, settings["allow_unmarked_workspace"]
    )

    # gVCF of every sample, with its explicit path
    entries: List[JointDataset] = []
    analysed = []
    for dataset in datasets:
        if study_type == "genome":
            entries.append(genome_joint_entry(dataset))
            analysed.append(dataset)
            continue
        # get the path of the dataset directory
        owner = dataset.ownership.single()
        group = owner.belongs_to.single()
        study = dataset.parent_study.single()
        datasetDirectory = INPUT_ROOT.joinpath(group.uuid, study.uuid, dataset.uuid)
        # check if the directory exists
        if not datasetDirectory.exists():
            # an error should be raised?
            log.warning("Folder for dataset {} not found", dataset.uuid)
            continue
        output_path = OUTPUT_ROOT.joinpath(datasetDirectory.relative_to(INPUT_ROOT))
        entries.extend(exome_joint_entries(dataset, datasetDirectory, output_path))
        analysed.append(dataset)

    # create a job node related to the task
    job = graph.JointAnalysisJob(
        uuid=task_id,
        study_type=study_type,
        reference_id=reference_id,
        status="RUNNING",
        error_message=None,
    ).save()

    try:
        # exome keeps its historical location
        if study_type == "exome":
            wrkdir = DATA_PATH.joinpath("jobs", task_id)
        else:
            wrkdir = joint_workdir(DATA_PATH, task_id, study_type)
        wrkdir.mkdir(parents=True, exist_ok=True)
        for snk_file in SNAKEMAKE_DIR.glob("*"):
            if snk_file.is_file():
                shutil.copy(snk_file, wrkdir)

        tmp_dir = wrkdir.joinpath("tmp")
        tmp_dir.mkdir(exist_ok=True)

        for dataset in analysed:
            # Historical launch flag, not proof of workflow success.
            dataset.joint_analysis = True
            dataset.job.connect(job)
            dataset.save()

        manifest = wrkdir.joinpath(JOINT_MANIFEST_FILE)
        write_joint_manifest(entries, manifest)
        run_config = wrkdir.joinpath(JOINT_RUN_CONFIG_FILE)
        write_joint_run_config(settings, study_type, update, run_config)
        log.info("*************************************")
        log.info("New file {} is now created", manifest)
        log.info("Total Number Of gVCF identified:{}\n", len(entries))

        if not update:
            write_reference_marker(workspace, reference_id)

        config = [wrkdir.joinpath("config.yaml"), run_config]
        cores = os.cpu_count()
        log.info(
            "Calling Snakemake with {} cores, forceall {}, update {}, reference {}",
            cores,
            force,
            update,
            reference_id,
        )
        snakefile_path = wrkdir.joinpath(snakefile)
        succeeded = snakemake(
            snakefile_path,
            cores=cores,
            workdir=wrkdir,
            configfiles=config,
            forceall=force,
            keepgoing=True,
            force_incomplete=True,
            lock=False,
        )
        if not succeeded:
            raise RuntimeError("Snakemake reported an unsuccessful workflow")

        job.status = "COMPLETED"
        job.save()
    except Exception as exc:
        # Once a job exists, its workspace may already have changed. Wrap even
        # retriable errors so Celery cannot blindly retry a partial joint update.
        message = (
            f"Joint job {task_id} failed ({type(exc).__name__}); "
            "Snakemake/preparation requires manual recovery"
        )
        log.error(message)
        try:
            job.status = "ERROR"
            job.error_message = message
            job.save()
        except Exception:
            # A graph outage must not replace the original workflow failure or
            # trigger an automatic retry. The persisted job may remain RUNNING.
            log.error("Unable to persist failure for joint job {}", task_id)
        raise RuntimeError(message) from exc

    log.info(f"job {task_id} completed")

    return None
