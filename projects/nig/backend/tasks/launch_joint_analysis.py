import os
import shutil
from tempfile import TemporaryDirectory
from pathlib import Path
from typing import List, Optional

from nig.endpoints import OUTPUT_ROOT
from nig.services.joint_analysis import (
    JOINT_MANIFEST_FILE,
    JOINT_RUN_CONFIG_FILE,
    JointAnalysisSelectionError,
    joint_enabled,
    joint_workdir,
    ordinary_joint_settings,
    plan_joint,
    release_joint,
    start_joint,
    write_joint_manifest,
    write_joint_run_config,
    write_reference_marker,
)
from nig.snakemake.joint_inputs import imported_samples
from restapi.config import DATA_PATH
from restapi.connectors import neo4j
from restapi.connectors.celery import CeleryExt, Task
from restapi.env import Env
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

    if study_type is None or not joint_enabled(study_type):
        raise JointAnalysisSelectionError("Joint flow disabled or unspecified")
    if snakefile != "Joint_samples.smk" or force:
        raise JointAnalysisSelectionError("Unsupported ordinary Joint invocation")
    if not dataset_list or len(dataset_list) != len(set(dataset_list)):
        raise JointAnalysisSelectionError("Joint requires distinct, explicitly reviewed datasets")
    settings = ordinary_joint_settings(SNAKEMAKE_DIR, study_type)
    reference_id = settings["reference_id"]
    workspace = Path(settings["workspace"])
    start_joint(workspace, task_id)
    try:
        datasets = []
        for d in dataset_list:
            dataset = graph.Dataset.nodes.get_or_none(uuid=d)
            if dataset is None:
                raise JointAnalysisSelectionError(f"Dataset {d} not found")
            datasets.append(dataset)
        update, entries, skipped = plan_joint(datasets, study_type, OUTPUT_ROOT, settings)
        if skipped or not entries or (not update and len(entries) < 2):
            raise JointAnalysisSelectionError("Reviewed Joint inputs changed after submission")
        expected = {entry.sample for entry in entries}
        if update:
            expected.update(imported_samples(workspace / "callset.json"))
        job = graph.JointAnalysisJob(
            uuid=task_id,
            study_type=study_type,
            reference_id=reference_id,
            status="RUNNING",
            error_message=None,
        ).save()
    except ConnectionResetError as exc:
        raise RuntimeError("Joint reservation started; inspect before recovery") from exc

    try:
        wrkdir = joint_workdir(DATA_PATH, task_id, study_type)
        wrkdir.mkdir(parents=True)
        for snk_file in SNAKEMAKE_DIR.glob("*"):
            if snk_file.is_file():
                shutil.copy(snk_file, wrkdir)

        manifest = wrkdir.joinpath(JOINT_MANIFEST_FILE)
        write_joint_manifest(entries, manifest)
        run_config = wrkdir.joinpath(JOINT_RUN_CONFIG_FILE)
        log.info("*************************************")
        log.info("New file {} is now created", manifest)
        log.info("Total Number Of gVCF identified:{}\n", len(entries))

        config = [wrkdir.joinpath("config.yaml"), run_config]
        cores = min(os.cpu_count() or 1, settings["reader_threads"])
        log.info(
            "Calling Snakemake with {} cores, forceall {}, update {}, reference {}",
            cores,
            update,
            update,
            reference_id,
        )
        snakefile_path = wrkdir.joinpath(snakefile)
        # GenomicsDB extracts and loads a native library from its GATK temp
        # directory; jobs/output may be permanently mounted noexec on NFS.
        with TemporaryDirectory(prefix="nig-joint-", dir=Env.get("JOINT_GATK_TMP_ROOT", "/var/tmp")) as tmp:
            write_joint_run_config(dict(settings, tmp_dir=tmp), study_type, update, run_config)
            succeeded = snakemake(
                snakefile_path,
                cores=cores,
                workdir=wrkdir,
                configfiles=config,
                forceall=update,
            )
        if not succeeded:
            raise RuntimeError("Snakemake reported an unsuccessful workflow")

        imported = imported_samples(workspace / "callset.json")
        final = Path(settings["filtered_dir"]) / "multisample_filtered_vars.vcf"
        with final.open() as stream:
            header = next((line for line in stream if line.startswith("#CHROM\t")), "")
        samples = header.rstrip("\n").split("\t")[9:]
        if imported != expected or sorted(samples) != sorted(expected):
            raise RuntimeError("Joint output and workspace samples do not agree")
        if not update:
            write_reference_marker(workspace, reference_id)
        for dataset in datasets:
            dataset.joint_analysis = True
            dataset.job.connect(job)
            dataset.save()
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

    release_joint(workspace, task_id)
    log.info(f"job {task_id} completed")

    return None
