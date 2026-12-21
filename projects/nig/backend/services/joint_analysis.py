"""Safe preparation of study-type-separated joint analyses.

Exome and genome cohorts are never aggregated together: each study type has
its own manifest, GenomicsDB workspace, outputs and reference bundle, all read
from ``snakemake/joint.yaml``. The genome branch stays disabled until
``JOINT_GENOME_ENABLE`` is explicitly set, after validation on real Omics gVCFs.
"""

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

import yaml
from pandas import DataFrame
from restapi.env import Env

from nig.services.exome_publication import read_publication
from nig.services.exome_reference import P14_ID, load_exome_reference
from nig.services.result_download import select_result
from nig.snakemake.joint_inputs import imported_samples

SUPPORTED_STUDY_TYPES = {"exome", "genome"}
JOINT_CONFIG_FILE = "joint.yaml"
JOINT_MANIFEST_FILE = "joint.csv"
JOINT_RUN_CONFIG_FILE = "joint_run.yaml"
REQUIRED_SETTINGS = {
    "reference_id",
    "fasta",
    "intervals",
    "workspace",
    "genotype_dir",
    "filtered_dir",
    "java_heap",
    "reader_threads",
    "batch_size",
    "annotations",
    "allow_unmarked_workspace",
}
GVCF_SUFFIX = ".g.vcf.gz"
LOCAL_ARTIFACT_STATUSES = {"DOWNLOADED", "DELETED"}


class JointAnalysisSelectionError(ValueError):
    """The selected datasets cannot safely form a joint-analysis cohort."""


@dataclass(frozen=True)
class JointDataset:
    uuid: str
    sample: str
    gvcf: Path
    study_type: str


def genome_joint_enabled() -> bool:
    return Env.get_bool("JOINT_GENOME_ENABLE", False)


def joint_enabled(study_type: str) -> bool:
    if study_type == "genome":
        return genome_joint_enabled()
    return study_type == "exome" and Env.get_bool("JOINT_EXOME_ENABLE", False)


def select_joint_datasets(datasets: Iterable[Any]) -> Dict[str, List[Any]]:
    """Partition completed datasets by study type, failing closed if untyped."""
    cohorts: Dict[str, List[Any]] = {"exome": [], "genome": []}
    for dataset in datasets:
        study = dataset.parent_study.single()
        study_type = study.study_type if study is not None else None
        if study_type not in SUPPORTED_STUDY_TYPES:
            raise JointAnalysisSelectionError(
                f"Dataset {dataset.uuid} has no supported study type"
            )
        cohorts[study_type].append(dataset)
    return cohorts


def require_homogeneous(datasets: Iterable[Any], study_type: str) -> List[Any]:
    """Return a non-empty, single-study-type cohort or raise an explicit error."""
    selected = list(datasets)
    if study_type not in SUPPORTED_STUDY_TYPES:
        raise JointAnalysisSelectionError(f"Unsupported study type: {study_type}")
    if not selected:
        raise JointAnalysisSelectionError("Joint analysis requires at least one dataset")
    actual = select_joint_datasets(selected)
    mixed = [kind for kind, members in actual.items() if members]
    if mixed != [study_type]:
        raise JointAnalysisSelectionError(
            f"Joint analysis cohort must contain only {study_type} datasets"
        )
    return selected


def joint_workdir(root: Path, task_id: str, study_type: str) -> Path:
    """Return a type-namespaced work directory for a future joint task."""
    if study_type not in SUPPORTED_STUDY_TYPES:
        raise JointAnalysisSelectionError(f"Unsupported study type: {study_type}")
    return root.joinpath("jobs", "joint", study_type, task_id)


def load_joint_settings(config_file: Path, study_type: str) -> Dict[str, Any]:
    """Read the joint settings of one study type from ``joint.yaml``."""
    if study_type not in SUPPORTED_STUDY_TYPES | {"legacy_exome"}:
        raise JointAnalysisSelectionError(f"Unsupported study type: {study_type}")
    with open(config_file) as f:
        settings = yaml.safe_load(f)[study_type]
    missing = REQUIRED_SETTINGS - set(settings)
    if missing:
        raise JointAnalysisSelectionError(
            f"Joint settings for {study_type} miss {sorted(missing)}"
        )
    return dict(settings)


def reference_marker(workspace: Path) -> Path:
    """File beside (never inside) a workspace recording its reference_id."""
    return workspace.with_name(f"{workspace.name}.reference_id")


def workspace_update_mode(
    workspace: Path, reference_id: str, allow_unmarked: bool = False
) -> bool:
    """Return True to update an existing workspace, False to create it.

    A workspace created with another reference bundle is refused, as is an
    incomplete one (directory without ``callset.json``). A workspace without
    a reference marker is accepted only when ``allow_unmarked`` is set (the
    legacy exome workspace, created before reference tracking).
    """
    marker = reference_marker(workspace)
    recorded = marker.read_text().strip() if marker.is_file() else None
    if recorded is not None and recorded != reference_id:
        raise JointAnalysisSelectionError(
            f"Workspace {workspace} was created with reference {recorded}, "
            f"not {reference_id}"
        )
    if not workspace.exists():
        return False
    if not workspace.joinpath("callset.json").is_file():
        raise JointAnalysisSelectionError(
            f"Workspace {workspace} exists but has no callset.json"
        )
    if recorded is None and not allow_unmarked:
        raise JointAnalysisSelectionError(
            f"Workspace {workspace} has no reference marker {marker.name}"
        )
    return True


def write_reference_marker(workspace: Path, reference_id: str) -> None:
    marker = reference_marker(workspace)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(f"{reference_id}\n")


def genome_joint_entry(dataset: Any) -> JointDataset:
    """The downloaded Omics gVCF of a genome dataset, with its index.

    The sample name is ``<sample>_<dataset_uuid>``: the ``output_gvcf`` sent
    to Omics without suffix, i.e. the read-group ``SM`` inside the gVCF.
    """
    prefix = dataset.omics_output_prefix or ""
    if not prefix.endswith(f"_{dataset.uuid}{GVCF_SUFFIX}"):
        raise JointAnalysisSelectionError(
            f"Dataset {dataset.uuid} has no valid Omics gVCF name"
        )
    gvcfs = [
        artifact
        for artifact in dataset.omics_artifacts.all()
        if artifact.kind == "GVCF"
        and artifact.status in LOCAL_ARTIFACT_STATUSES
        and artifact.local_path
    ]
    if len(gvcfs) != 1:
        raise JointAnalysisSelectionError(
            f"Dataset {dataset.uuid} needs exactly one downloaded gVCF"
        )
    gvcf = Path(gvcfs[0].local_path)
    if gvcf.name != prefix or not gvcf.is_file():
        raise JointAnalysisSelectionError(
            f"Dataset {dataset.uuid}: gVCF {gvcf} is missing or misnamed"
        )
    if not Path(f"{gvcf}.tbi").is_file():
        raise JointAnalysisSelectionError(
            f"Dataset {dataset.uuid}: index {gvcf}.tbi is missing"
        )
    return JointDataset(
        uuid=dataset.uuid,
        sample=prefix[: -len(GVCF_SUFFIX)],
        gvcf=gvcf,
        study_type="genome",
    )


def write_joint_manifest(entries: List[JointDataset], path: Path) -> None:
    """Manifest read by ``Joint_samples.smk``: explicit gVCF path per sample."""
    rows = [[e.sample, e.uuid, str(e.gvcf)] for e in entries]
    DataFrame(rows, columns=["Sample", "Dataset", "Gvcf"]).to_csv(path, index=False)


def ordinary_joint_settings(workflows: Path, study_type: str) -> Dict[str, Any]:
    settings = load_joint_settings(workflows / JOINT_CONFIG_FILE, study_type)
    if settings["reference_id"] != P14_ID or settings["allow_unmarked_workspace"]:
        raise JointAnalysisSelectionError("Ordinary Joint requires a marked p14 workspace")
    if study_type == "exome":
        reference = load_exome_reference(P14_ID, workflows)
        settings.update(
            fasta=reference.config["GENOME"]["hg38"],
            intervals=reference.config["IFILES"]["inter"],
            manifest_sha256=reference.manifest_sha256,
        )
    for key in ("workspace", "genotype_dir", "filtered_dir"):
        path = Path(settings[key])
        if not path.is_absolute() or path.resolve() != path:
            raise JointAnalysisSelectionError(f"Invalid Joint {key} path")
    return settings


def published_joint_entry(dataset: Any, study_type: str, output_root: Path,
                          settings: Dict[str, Any]) -> JointDataset:
    if dataset.status != "COMPLETED":
        raise JointAnalysisSelectionError("Single-sample analysis is not completed")
    studies = dataset.parent_study.all()
    if len(studies) != 1 or studies[0].study_type != study_type:
        raise JointAnalysisSelectionError("Dataset has no unique study of the requested type")
    study = studies[0]
    owner = dataset.ownership.single()
    group = owner.belongs_to.single() if owner is not None else None
    if group is None:
        raise JointAnalysisSelectionError("Dataset has no owner group")
    directory = output_root.joinpath(group.uuid, study.uuid, dataset.uuid)
    if directory.resolve() != directory or output_root not in directory.parents:
        raise JointAnalysisSelectionError("Unsafe dataset output path")
    if study_type == "exome":
        if dataset.exome_reference_id != P14_ID or dataset.omics_task_id or dataset.omics_status:
            raise JointAnalysisSelectionError("Dataset has no ordinary p14 Exome provenance")
        report, paths = read_publication(directory / f"ref-{P14_ID}", dataset.uuid,
                                         P14_ID, settings["manifest_sha256"])
        entry = JointDataset(dataset.uuid, report["sample"], paths["gvcf"], study_type)
        sizes = report.get("artifact_size")
        checksums = report["artifact_sha256"]
    else:
        gvcf = select_result(dataset, study_type, directory, "g.vcf")
        entry = genome_joint_entry(dataset)
        if entry.gvcf != gvcf or not any(
            a.kind == "TBI" and a.local_path == f"{gvcf}.tbi"
            for a in dataset.omics_artifacts.all()
        ):
            raise JointAnalysisSelectionError("Omics publication does not match the Joint input")
        report_path = gvcf.with_name("arrival-check.json")
        if report_path.resolve() != report_path or not report_path.is_file():
            raise JointAnalysisSelectionError("Missing regular Omics arrival report")
        arrival = json.loads(report_path.read_text())
        if (not isinstance(arrival, dict) or arrival.get("report_type") != "nig_omics_arrival_check"
            or arrival.get("result") != "PASS" or arrival.get("reference_id") != P14_ID
            or arrival.get("gvcf") != str(gvcf) or arrival.get("expected_sample") != entry.sample):
            raise JointAnalysisSelectionError("Omics arrival report has incompatible provenance")
        sizes = None
        checksums = None
    for kind, path in (("gvcf", entry.gvcf), ("tbi", Path(f"{entry.gvcf}.tbi"))):
        if path.resolve() != path or not path.is_file() or not os.access(path, os.R_OK):
            raise JointAnalysisSelectionError(f"Missing or unreadable published {kind}")
        size = path.stat().st_size
        if size <= 0 or (sizes is not None and sizes.get(kind) != size):
            raise JointAnalysisSelectionError(f"Invalid published {kind} size")
        if checksums is not None:
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            if digest.hexdigest() != checksums[kind]:
                raise JointAnalysisSelectionError(f"Published {kind} checksum does not match")
    return entry


def plan_joint(datasets: Iterable[Any], study_type: str, output_root: Path,
               settings: Dict[str, Any]) -> Tuple[bool, List[JointDataset], Dict[str, str]]:
    workspace = Path(settings["workspace"])
    update = workspace_update_mode(workspace, settings["reference_id"])
    if not update and reference_marker(workspace).exists():
        raise JointAnalysisSelectionError("Joint reference marker exists without its workspace")
    callset = workspace / "callset.json"
    if update:
        payload = json.loads(callset.read_text())
        if not isinstance(payload, dict) or not isinstance(payload.get("callsets"), list) or not payload["callsets"]:
            raise JointAnalysisSelectionError("Existing workspace has no valid callset")
    previous = imported_samples(callset) if update else set()
    selected, skipped, seen = [], {}, set()
    for dataset in datasets:
        try:
            entry = published_joint_entry(dataset, study_type, output_root, settings)
        except (ValueError, OSError) as exc:
            skipped[dataset.uuid] = str(exc)
            continue
        if entry.sample in seen:
            raise JointAnalysisSelectionError(f"Ambiguous Joint sample: {entry.sample}")
        seen.add(entry.sample)
        if entry.sample in previous:
            skipped[dataset.uuid] = "Sample already acquired"
        else:
            selected.append(entry)
    return update, selected, skipped


def reservation_path(workspace: Path) -> Path:
    return workspace.with_name(f".{workspace.name}.joint-reservation")


def reserve_joint(workspace: Path, task_id: str) -> None:
    reservation = reservation_path(workspace)
    reservation.parent.mkdir(parents=True, exist_ok=True)
    # mkdir is exclusive across clients of the same NFS export. A crash or
    # ambiguous send leaves the reservation in place for checked recovery.
    reservation.mkdir()
    (reservation / "task_id").write_text(task_id)


def start_joint(workspace: Path, task_id: str) -> None:
    reservation = reservation_path(workspace)
    if (reservation / "task_id").read_text() != task_id:
        raise JointAnalysisSelectionError("Joint reservation does not match task")
    (reservation / "running").mkdir()


def release_joint(workspace: Path, task_id: str, *, running: bool = True) -> None:
    reservation = reservation_path(workspace)
    if (reservation / "task_id").read_text() != task_id:
        raise JointAnalysisSelectionError("Joint reservation does not match task")
    (reservation / "task_id").unlink()
    if running:
        (reservation / "running").rmdir()
    reservation.rmdir()


def write_joint_run_config(
    settings: Dict[str, Any], study_type: str, update: bool, path: Path
) -> None:
    """Resolved per-run Snakemake config, kept in the workdir for audit."""
    joint = dict(settings, study_type=study_type, update=update)
    with open(path, "w") as f:
        yaml.safe_dump({"JOINT": joint}, f, sort_keys=True)
