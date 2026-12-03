"""Isolated exome runs: no Dataset writes, notifications or legacy publication."""

import csv
import hashlib
import json
import re
import shlex
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Tuple
from uuid import UUID

import yaml
from snakemake import snakemake

from nig.scripts.check_omics_arrival import (
    CONTIG_ERROR,
    check_bam,
    check_gvcf,
    check_logs,
    read_dict,
)
from nig.services.exome_reference import LEGACY_ID, P14_ID, ExomeReference
from nig.services.fastq import parse_fastq_filename
from nig.services.joint_analysis import (
    JointDataset,
    workspace_update_mode,
    write_joint_manifest,
    write_joint_run_config,
    write_reference_marker,
)

REPORT = "exome-run.json"
SCHEMA_VERSION = 1


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def dataset_relative(*ids: str) -> Path:
    return Path(*(str(UUID(identifier)) for identifier in ids))


def strict_path(root: Path, relative: Path) -> Path:
    path = root / relative
    if path.resolve() != root.resolve() / relative:
        raise ValueError("Paths through symlinks are not allowed for exome runs")
    return path


def read_fastqs(input_dir: Path) -> Tuple[str, Dict[str, Path]]:
    samples = set()
    files = {}
    for path in sorted(input_dir.iterdir()):
        parsed = parse_fastq_filename(path.name)
        if parsed is None:
            continue
        sample, fragment = parsed
        if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
            raise ValueError("Exome FASTQ must be a non-empty regular file")
        if fragment in files:
            raise ValueError("Duplicate FASTQ fragment")
        files[fragment] = path
        samples.add(sample)
    if len(samples) != 1 or "R1" not in files:
        raise ValueError("Expected one sample with R1 and optionally R2 FASTQ")
    return samples.pop(), files


@contextmanager
def exclusive(lock: Path) -> Iterator[None]:
    # A stale lock after abrupt process death requires operator inspection.
    lock.mkdir()
    try:
        yield
    finally:
        lock.rmdir()


def write_report(directory: Path, report: Dict) -> None:
    path = directory / REPORT
    with path.open("x") as stream:
        json.dump(report, stream, indent=2, sort_keys=True)
        stream.write("\n")
    path.chmod(0o600)


def artifacts(directory: Path, sample: str) -> Dict[str, Path]:
    stem = f"{sample}_sort_nodup"
    gvcf = directory / "gatk_gvcf" / f"{stem}.g.vcf.gz"
    return {
        "bam": directory / "bwa" / f"{stem}.bam",
        "bai": directory / "bwa" / f"{stem}.bai",
        "gvcf": gvcf,
        "tbi": Path(f"{gvcf}.tbi"),
    }


def require_gatk_log(log: Path, tool: str, features: Iterable[Path], fasta: str) -> None:
    text = log.read_text(errors="replace")
    opened = set(re.findall(r"FeatureManager - Using codec \S+ to read file file://(\S+)", text))
    if (
        not re.search(rf"\.{tool} done\. Elapsed time:", text)
        or CONTIG_ERROR.search(text)
        or opened != {str(path) for path in features}
        or set(re.findall(r"\s(?:--reference|-R)\s+(\S+)", text)) != {fasta}
    ):
        raise RuntimeError(f"{tool} QC failed: expected resources or completion missing")


def validate_p14(directory: Path, sample: str, reference: ExomeReference) -> None:
    from juan.qc.bwa import Bwa
    from juan.qc.fastqc import Fastqc

    for path in artifacts(directory, sample).values():
        if not path.is_file() or path.stat().st_size == 0:
            raise RuntimeError("Exome output artifact is missing or empty")
    table = directory / "fastq.csv"
    fastqc_dir = directory / "fastqc"
    with table.open() as stream:
        fragments = [row["Frag"] for row in csv.DictReader(stream)]
    totals = set()
    for fragment in fragments:
        prefix = f"{sample}_{fragment}_fastqc"
        if not (fastqc_dir / f"{prefix}.log").stat().st_size:
            raise RuntimeError("FastQC log is empty")
        data = (fastqc_dir / prefix / "fastqc_data.txt").read_text()
        sequences = re.search(r"^Total Sequences\t([1-9]\d*)$", data, re.MULTILINE)
        if not sequences or not (fastqc_dir / f"{prefix}.html").stat().st_size:
            raise RuntimeError("FastQC outputs are empty or malformed")
        totals.add(sequences.group(1))
    if len(totals) != 1:
        raise RuntimeError("FastQC fragment read counts differ")
    # juan expects 21–23 progress lines and always two mate folders;
    # neither assumption holds for valid short or single-end exomes.
    Fastqc(path=f"{fastqc_dir}/", sample=sample).check_log(check_lines=False, check_folder=False)
    fasta = reference.config["GENOME"]["hg38"]
    bwa_dir = directory / "bwa"
    bwa_log = (bwa_dir / f"{sample}.log").read_text()
    command = re.search(r"^\[main\] CMD: (.+)$", bwa_log, re.MULTILINE)
    if not command or fasta not in shlex.split(command.group(1)):
        raise RuntimeError("BWA did not use the selected FASTA")
    # The legacy BWA parser expects exactly 3171 ALT contigs; p14 uses a different ALT list.
    Bwa(path=f"{bwa_dir}/", sample=sample, table_path=table).check_log(
        check_start_statement=False, check_mem_pestat=False, check_mem_process_seqs=False
    )
    if not re.search(r"\[M::mem_process_seqs\] Processed [1-9]\d* reads", bwa_log):
        raise RuntimeError("BWA did not process any reads")
    # The current Samblaster emits a summary rather than juan's fixed-line table.
    samblaster = (bwa_dir / f"{sample}_samblaster.log").read_text()
    unmated = re.search(r"Found\s+(\d+) of\s+(\d+) .* are marked paired yet are unmated", samblaster)
    removed = re.search(r"Removed\s+(\d+) of\s+(\d+) .* as duplicates", samblaster)
    total = int(totals.pop())
    if (
        not unmated
        or not removed
        or int(unmated[1]) != 0
        or int(unmated[2]) != total
        or not 0 <= int(removed[1]) < int(removed[2]) == total
    ):
        raise RuntimeError("Samblaster read counts differ from FastQC or reads are unmated")
    stem = f"{sample}_sort_nodup"
    bqsr = directory / "gatk_bsr" / f"{stem}.recaldat.log"
    intervals = Path(reference.config["IFILES"]["inter"])
    require_gatk_log(bqsr, "BaseRecalibrator", (*reference.known_sites, intervals), fasta)
    require_gatk_log(directory / "gatk_bsr" / f"{stem}.bqsr.log", "ApplyBQSR", (intervals,), fasta)
    require_gatk_log(directory / "gatk_gvcf" / f"{stem}.g.vcf.log", "HaplotypeCaller", (intervals,), fasta)
    paths = artifacts(directory, sample)
    # GATK can finish writing the gVCF after creating its index. Rebuild the
    # index from the final BGZF data in staging, before hashing or publishing.
    subprocess.run(["tabix", "-f", "-p", "vcf", str(paths["gvcf"])], check=True)
    assert reference.dictionary is not None
    sequences = read_dict(reference.dictionary)
    checks = (
        check_logs([bqsr], [str(site) for site in reference.known_sites])
        + check_bam(paths["bam"], sequences, sample)
        + check_gvcf(paths["gvcf"], sequences, sample)
    )
    errors = [check.name for check in checks if check.status not in {"PASS", "INFO"}]
    if not sequences or errors:
        raise RuntimeError(f"Exome artifact QC failed: {', '.join(errors)}")
    subprocess.run(["samtools", "quickcheck", str(paths["bam"])], check=True)
    subprocess.run(
        ["samtools", "view", "-c", str(paths["bam"]), f"{sequences[0][0]}:1-1"],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    subprocess.run(["tabix", "-l", str(paths["gvcf"])], check=True, stdout=subprocess.DEVNULL)


def run_workflow(workflows: Path, snakefile: str, workdir: Path, configs: List[Path], cores: int, dry_run: bool) -> None:
    if not snakemake(
        workflows / snakefile,
        workdir=workdir,
        configfiles=configs,
        cores=cores,
        dryrun=dry_run,
        printshellcmds=dry_run,
    ):
        raise RuntimeError(f"{snakefile} failed")


def verify_published(directory: Path, reference: ExomeReference, dataset_id: str) -> Dict:
    report = json.loads((directory / REPORT).read_text())
    sample = report.get("sample", "")
    if (
        report.get("schema_version") != SCHEMA_VERSION
        or report.get("qc") != "PASS"
        or report.get("dataset_id") != dataset_id
        or report.get("reference_id") != reference.reference_id
        or report.get("manifest_sha256") != reference.manifest_sha256
        or not re.fullmatch(r"[a-zA-Z0-9_-]+", sample)
    ):
        raise ValueError("Exome output does not have matching QC provenance")
    expected = report.get("artifact_sha256")
    paths = artifacts(directory, sample)
    if not isinstance(expected, dict) or set(expected) != set(paths):
        raise ValueError("Exome output has no complete artifact provenance")
    for kind, path in paths.items():
        if path.resolve() != path or sha256(path) != expected[kind]:
            raise ValueError("Exome artifact differs from QC-verified output")
    return report


def reprocess(
    reference: ExomeReference,
    relative: Path,
    input_root: Path,
    output_root: Path,
    workflows: Path,
    cores: int,
    dry_run: bool = False,
) -> str:
    if reference.reference_id != P14_ID and not (reference.reference_id == LEGACY_ID and dry_run):
        raise ValueError("Administrative runs require explicit p14; legacy supports dry-run only")
    relative = dataset_relative(*relative.parts)
    if len(relative.parts) != 3:
        raise ValueError("Expected group/study/dataset path")
    sample, fastqs = read_fastqs(strict_path(input_root, relative))
    dataset_dir = strict_path(output_root, relative)
    target = reference.dataset_output(dataset_dir)
    if dry_run:
        with tempfile.TemporaryDirectory(prefix="nig-exome-dry-") as temp:
            _run_sample(reference, sample, fastqs, Path(temp), workflows, cores, True)
        return "DRY_RUN"
    dataset_dir.mkdir(parents=True, exist_ok=True)
    with exclusive(dataset_dir / f".{target.name}.lock"):
        strict_path(output_root, target.relative_to(output_root))
        input_hashes = {path.name: sha256(path) for path in fastqs.values()}
        if target.exists():
            report = verify_published(target, reference, relative.name)
            if report["sample"] != sample or report.get("input_sha256") != input_hashes:
                raise ValueError("Input has changed since the QC-verified run")
            return "ALREADY_COMPLETE"
        stage = Path(tempfile.mkdtemp(prefix=f".{target.name}.work-", dir=dataset_dir))
        report = dict(
            schema_version=SCHEMA_VERSION,
            dataset_id=relative.name,
            reference_id=reference.reference_id,
            manifest_sha256=reference.manifest_sha256,
            sample=sample,
            input_sha256=input_hashes,
        )
        try:
            _run_sample(reference, sample, fastqs, stage, workflows, cores, False)
            validate_p14(stage, sample, reference)
            if read_fastqs(strict_path(input_root, relative)) != (sample, fastqs) or {
                path.name: sha256(path) for path in fastqs.values()
            } != input_hashes:
                raise ValueError("Input changed during the run")
            report["artifact_sha256"] = {
                kind: sha256(path) for kind, path in artifacts(stage, sample).items()
            }
        except Exception as error:
            write_report(stage, dict(report, qc="FAIL", error_type=type(error).__name__))
            raise
        for path in fastqs.values():
            (stage / path.name).unlink()
        write_report(stage, dict(report, qc="PASS"))
        if target.exists() or target.is_symlink():
            raise FileExistsError("Exome output already exists; refusing publication")
        stage.rename(target)
    return "COMPLETED"


def _run_sample(reference, sample, fastqs, stage, workflows, cores, dry_run):
    with (stage / "fastq.csv").open("x", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Sample", "Frag", "InputPath", "OutputPath", "Reverse"])
        for fragment, path in fastqs.items():
            (stage / path.name).symlink_to(path)
            writer.writerow([sample, fragment, path.parent, stage, "Yes" if fragment == "R2" else "No"])
    config = stage / "exome_run.yaml"
    config.write_text(yaml.safe_dump(reference.config))
    run_workflow(workflows, "Single_Sample.smk", stage, [config], cores, dry_run)


def run_joint(
    reference: ExomeReference,
    datasets: Iterable[Path],
    output_root: Path,
    workflows: Path,
    cores: int,
) -> None:
    """Build the p14 aggregate once. Never modify a partially built workspace."""
    if reference.reference_id != P14_ID:
        raise ValueError("Administrative Joint requires explicit p14")
    assert reference.dictionary is not None
    sequences = read_dict(reference.dictionary)
    if not sequences:
        raise ValueError("Empty p14 dictionary")
    settings = reference.joint_settings(output_root, workflows)
    workspace = Path(settings["workspace"])
    root = strict_path(output_root, workspace.parent.relative_to(output_root))
    entries = []
    for relative in datasets:
        relative = dataset_relative(*relative.parts)
        if len(relative.parts) != 3:
            raise ValueError("Expected group/study/dataset path")
        target = reference.dataset_output(strict_path(output_root, relative))
        strict_path(output_root, target.relative_to(output_root))
        report = verify_published(target, reference, relative.name)
        sample = report["sample"]
        gvcf = artifacts(target, sample)["gvcf"]
        checks = check_gvcf(gvcf, sequences, sample, max_records=1)
        if any(check.status not in {"PASS", "INFO"} for check in checks):
            raise ValueError("Joint gVCF failed p14 admission QC")
        entries.append(JointDataset(relative.name, sample, gvcf, "exome"))
    if len(entries) < 2 or len({entry.sample for entry in entries}) != len(entries):
        raise ValueError("Joint requires at least two distinct sample names")

    root.parent.mkdir(parents=True, exist_ok=True)
    with exclusive(root.with_name(f".{root.name}.lock")):
        if workspace_update_mode(workspace, reference.reference_id, allow_unmarked=False):
            raise ValueError("Administrative Joint is create-only; existing workspace preserved")
        # mkdir also refuses orphan markers, output directories and incomplete runs.
        root.mkdir(mode=0o700)
        write_joint_manifest(entries, root / "joint.csv")
        config = root / "joint_run.yaml"
        write_joint_run_config(settings, "exome", False, config)
        report = dict(reference_id=P14_ID, manifest_sha256=reference.manifest_sha256, samples=len(entries))
        try:
            run_workflow(workflows, "Joint_samples.smk", root, [workflows / "config.yaml", config], cores, False)
            if not (workspace / "callset.json").is_file():
                raise RuntimeError("Joint workflow did not produce callset.json")
            aggregate = Path(settings["filtered_dir"]) / "multisample_filtered_vars.vcf"
            if not aggregate.is_file() or not aggregate.stat().st_size:
                raise RuntimeError("Joint workflow did not produce a filtered VCF")
            with aggregate.open() as stream:
                header = next((line for line in stream if line.startswith("#CHROM\t")), "")
            samples = header.rstrip("\n").split("\t")[9:]
            if sorted(samples) != sorted(entry.sample for entry in entries):
                raise RuntimeError("Joint VCF samples differ from the requested cohort")
            write_reference_marker(workspace, P14_ID)
        except Exception as error:
            write_report(root, dict(report, qc="FAIL", error_type=type(error).__name__))
            raise
        write_report(root, dict(report, qc="PASS", filtered_sha256=sha256(aggregate)))