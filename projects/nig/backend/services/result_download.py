"""Select sample results from the source recorded on the dataset."""

import hashlib
from pathlib import Path
from typing import Any

from nig.services.exome_publication import read_publication
from nig.services.exome_reference import BUNDLE_ROOT, LEGACY_ID, P14_ID

RESOURCE_FOLDER = {"bam": "bwa", "g.vcf": "gatk_gvcf"}
OMICS_SUFFIXES = {"BAM": ".bam", "BAI": ".bai", "GVCF": ".g.vcf.gz", "TBI": ".tbi"}


class MissingLegacyDirectory(ValueError):
    pass


def _size(path: Path) -> int:
    if path.resolve() != path or not path.is_file():
        raise ValueError("Not a regular result file in its namespace")
    size = path.stat().st_size
    if size <= 0:
        raise ValueError("Empty result artifact")
    return size


def select_result(dataset: Any, study_type: str, directory: Path, file: str) -> Path:
    reference = dataset.exome_reference_id
    if dataset.omics_task_id or dataset.omics_status:
        if reference or study_type != "genome" or not dataset.omics_task_id:
            raise ValueError("Inconsistent Omics provenance")
        if dataset.omics_status != "COMPLETED":
            raise ValueError("Omics publication is incomplete")
        paths = {}
        for artifact in dataset.omics_artifacts.all():
            kind = artifact.kind
            if kind not in OMICS_SUFFIXES:
                continue
            path = Path(artifact.local_path or "")
            if (
                kind in paths or artifact.status not in {"DOWNLOADED", "DELETED"}
                or path.parent != directory / "omics" or path.name != artifact.name
                or not path.name.endswith(OMICS_SUFFIXES[kind])
                or _size(path) != artifact.size
            ):
                raise ValueError("Invalid Omics artifact")
            paths[kind] = path
        if set(paths) != set(OMICS_SUFFIXES):
            raise ValueError("Omics artifact set is incomplete")
        return paths["BAM" if file == "bam" else "GVCF"]

    if reference == P14_ID and study_type == "exome":
        manifest = BUNDLE_ROOT / P14_ID / "manifest.yaml"
        fingerprint = hashlib.sha256(manifest.read_bytes()).hexdigest()
        report, paths = read_publication(
            directory / f"ref-{P14_ID}", str(dataset.uuid), P14_ID, fingerprint
        )
        sizes = report.get("artifact_size")
        actual = {kind: _size(path) for kind, path in paths.items()}
        if sizes is not None and actual != sizes:
            raise ValueError("Published artifact sizes have changed")
        return paths["bam" if file == "bam" else "gvcf"]

    if reference not in (None, LEGACY_ID):
        raise ValueError("Unsupported result provenance")

    # Preserve the historical layout, even if an administrative p14 run has
    # published a side-by-side copy without switching the graph provenance.
    legacy = directory / RESOURCE_FOLDER[file]
    if not legacy.is_dir():
        raise MissingLegacyDirectory("Directory for dataset output not found")
    for path in legacy.iterdir():
        if path.is_file() and (path.suffix == f".{file}" or path.name.endswith(f".{file}.gz")):
            return path
    raise ValueError("Missing historical result")