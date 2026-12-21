"""Resolve exome references without modifying the installed Snakemake configs."""

import hashlib
import re
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import yaml

LEGACY_ID = "nig-legacy-grch38p12-dbsnp154-v0"
P14_ID = "nig-grch38p14-dbsnp157-chr-v1"
BUNDLE_ROOT = Path("/resources/reference-bundles")
WORKFLOWS = Path("/snakemake")


@dataclass(frozen=True)
class ExomeReference:
    reference_id: str
    config: Dict[str, Any]
    manifest_sha256: Optional[str] = None
    dictionary: Optional[Path] = None
    known_sites: Tuple[Path, ...] = ()

    def dataset_output(self, dataset_dir: Path) -> Path:
        if self.reference_id == LEGACY_ID:
            return dataset_dir
        return dataset_dir / f"ref-{self.reference_id}"

    def joint_settings(self, output_root: Path, workflows: Path) -> Dict[str, Any]:
        from .joint_analysis import load_joint_settings

        key = "legacy_exome" if self.reference_id == LEGACY_ID else "exome"
        settings = load_joint_settings(workflows / "joint.yaml", key)
        if self.reference_id == LEGACY_ID:
            return settings
        root = output_root / "joint" / "exome" / f"ref-{self.reference_id}"
        return dict(
            settings,
            reference_id=self.reference_id,
            fasta=self.config["GENOME"]["hg38"],
            intervals=self.config["IFILES"]["inter"],
            workspace=str(root / "gatk_db"),
            genotype_dir=str(root / "gatk_genotype_gvcf"),
            filtered_dir=str(root / "gatk_filtered_multisamples"),
            allow_unmarked_workspace=False,
            java_heap="-Xmx8g -Xms512m",
            reader_threads=2,
        )


def load_exome_reference(
    reference_id: str = LEGACY_ID,
    workflows: Path = WORKFLOWS,
    bundle_root: Path = BUNDLE_ROOT,
) -> ExomeReference:
    if reference_id not in {LEGACY_ID, P14_ID}:
        raise ValueError("Unsupported exome reference ID")
    config = yaml.safe_load((workflows / "config.yaml").read_text())
    if reference_id == LEGACY_ID:
        return ExomeReference(reference_id, config)

    install = bundle_root / reference_id
    bundle = install / "bundle"
    if install.is_symlink() or bundle.is_symlink() or (install / "manifest.yaml").is_symlink():
        raise ValueError("Exome bundle installation must not use symlinks")
    manifest_bytes = (install / "manifest.yaml").read_bytes()
    manifest = yaml.safe_load(manifest_bytes)
    if (
        not isinstance(manifest, dict)
        or manifest.get("bundle_id") != reference_id
        or manifest.get("manifest_version") != 3
    ):
        raise ValueError("Unexpected exome bundle manifest ID or version")
    if not isinstance(manifest.get("files"), list):
        raise ValueError("Exome bundle manifest has no file list")
    entries = {}
    for entry in manifest["files"]:
        rel = Path(entry["path"])
        if (
            rel.parts != ("bundle", rel.name)
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", rel.name)
            or rel.name in entries
            or not re.fullmatch(r"[a-f0-9]{64}", entry["sha256"])
        ):
            raise ValueError("Invalid exome bundle manifest entry")
        entries[rel.name] = entry

    def require(name: str) -> Path:
        path = bundle / name
        if (
            name not in entries
            or path.resolve() != bundle.resolve() / name
            or not path.is_file()
            or path.stat().st_size == 0
        ):
            raise ValueError(f"Missing or unsafe exome bundle artifact: {name}")
        return path

    def one(pattern: str) -> Path:
        matches = [name for name in entries if re.fullmatch(pattern, name)]
        if len(matches) != 1:
            raise ValueError(f"Expected exactly one exome bundle artifact matching {pattern}")
        return require(matches[0])

    fasta = one(r".+\.fasta")
    dictionary = require(fasta.with_suffix(".dict").name)
    for suffix in ("fai", "amb", "ann", "bwt", "pac", "sa", "alt"):
        require(f"{fasta.name}.{suffix}")
    intervals = one(r".+\.interval_list")
    known_sites = tuple(
        one(pattern)
        for pattern in (
            r"dbsnp_157_.+\.vcf\.gz",
            r"Mills_and_1000G_gold_standard\.indels\..+\.vcf\.gz",
            r"1000G_omni2\.5\..+\.vcf\.gz",
        )
    )
    for vcf in known_sites:
        require(f"{vcf.name}.tbi")

    config = deepcopy(config)
    config["GENOME"]["hg38"] = str(fasta)
    config["IFOLDER"]["gatk"] = f"{bundle}/"
    config["IFILES"].update(dbsnp=[p.name for p in known_sites], inter=str(intervals))
    return ExomeReference(
        reference_id, config, hashlib.sha256(manifest_bytes).hexdigest(), dictionary, known_sites
    )