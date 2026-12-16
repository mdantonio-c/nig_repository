"""Read the p14 publication contract without importing pipeline dependencies."""

import json
import re
from pathlib import Path
from typing import Dict

REPORT = "exome-run.json"
SCHEMA_VERSION = 1


def artifacts(directory: Path, sample: str) -> Dict[str, Path]:
    stem = f"{sample}_sort_nodup"
    gvcf = directory / "gatk_gvcf" / f"{stem}.g.vcf.gz"
    return {
        "bam": directory / "bwa" / f"{stem}.bam",
        "bai": directory / "bwa" / f"{stem}.bai",
        "gvcf": gvcf,
        "tbi": Path(f"{gvcf}.tbi"),
    }


def read_publication(directory, dataset_id, reference_id, manifest_sha256):
    path = directory / REPORT
    if path.resolve() != path or not path.is_file():
        raise ValueError("Missing regular exome publication report")
    report = json.loads(path.read_text())
    if not isinstance(report, dict):
        raise ValueError("Invalid exome publication report")
    sample = report.get("sample")
    if (
        report.get("schema_version") != SCHEMA_VERSION
        or report.get("qc") != "PASS"
        or report.get("dataset_id") != dataset_id
        or report.get("reference_id") != reference_id
        or report.get("manifest_sha256") != manifest_sha256
        or not isinstance(sample, str)
        or not re.fullmatch(r"[a-zA-Z0-9_-]+", sample)
    ):
        raise ValueError("Exome output does not have matching QC provenance")
    paths = artifacts(directory, sample)
    expected = report.get("artifact_sha256")
    if (
        not isinstance(expected, dict) or set(expected) != set(paths)
        or any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
               for value in expected.values())
    ):
        raise ValueError("Exome output has no complete artifact provenance")
    return report, paths