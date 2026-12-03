"""Opt-in Snakemake/GATK smoke test (synthetic data, no Neo4j or Celery)."""

import gzip
import os
import random
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from nig.services.exome_reanalysis import (
    REPORT,
    artifacts,
    dataset_relative,
    reprocess,
    run_joint,
    sha256,
)
from nig.services.exome_reference import P14_ID, load_exome_reference

pytestmark = pytest.mark.skipif(
    os.getenv("NIG_EXOME_SMOKE") != "1", reason="requires the full NIG toolchain"
)
WORKFLOWS = Path(__file__).resolve().parents[2] / "snakemake"


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def synthetic_reference(root, sequence):
    bundle = root / "bundles" / P14_ID / "bundle"
    bundle.mkdir(parents=True)
    fasta = bundle / "synthetic.fasta"
    fasta.write_text(f">chr1\n{sequence}\n")
    run("bwa", "index", str(fasta))
    run("samtools", "faidx", str(fasta))
    dictionary = fasta.with_suffix(".dict")
    run("samtools", "dict", "-o", str(dictionary), str(fasta))
    Path(f"{fasta}.alt").write_text("@HD\tVN:1.6\n")
    (bundle / "synthetic.interval_list").write_text(
        dictionary.read_text() + f"chr1\t1\t{len(sequence)}\t+\tsynthetic\n"
    )
    for stem in (
        "dbsnp_157_synthetic",
        "Mills_and_1000G_gold_standard.indels.synthetic",
        "1000G_omni2.5.synthetic",
    ):
        plain, compressed = root / f"{stem}.vcf", bundle / f"{stem}.vcf.gz"
        ref = sequence[4010]
        alt = next(base for base in "ACGT" if base != ref)
        plain.write_text(
            "##fileformat=VCFv4.2\n"
            f"##contig=<ID=chr1,length={len(sequence)}>\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
            f"chr1\t4011\t.\t{ref}\t{alt}\t50\tPASS\t.\n"
        )
        with compressed.open("wb") as stream:
            run("bgzip", "-c", str(plain), stdout=stream)
        run("tabix", "-p", "vcf", str(compressed))
    (bundle.parent / "manifest.yaml").write_text(
        yaml.safe_dump(
            dict(
                bundle_id=P14_ID,
                manifest_version=3,
                files=[
                    dict(path=f"bundle/{p.name}", sha256=sha256(p))
                    for p in bundle.iterdir()
                ],
            )
        )
    )
    reference = load_exome_reference(P14_ID, WORKFLOWS, root / "bundles")
    for rule in ("brc", "absq", "hapl"):
        reference.config["JAVA"][rule] = '--java-options "-Xmx768m -Xms128m"'
    return reference


def write_fastqs(inputs, sample, paired, sequence):
    relative = dataset_relative(*(str(uuid4()) for _ in range(3)))
    directory = inputs / relative
    directory.mkdir(parents=True)
    for mate in (1, 2) if paired else (1,):
        with gzip.open(directory / f"{sample}_R{mate}.fastq.gz", "wt") as stream:
            for idx, pos in enumerate(range(200, 7200, 5)):
                if mate == 1:
                    read = sequence[pos : pos + 100]
                    variant = 4000 - pos
                    if 0 <= variant < len(read):
                        alt = next(base for base in "ACGT" if base != read[variant])
                        read = read[:variant] + alt + read[variant + 1 :]
                else:
                    read = sequence[pos + 150 : pos + 250]
                    read = read.translate(str.maketrans("ACGT", "TGCA"))[::-1]
                stream.write(f"@read{idx}/{mate}\n{read}\n+\n{'I' * len(read)}\n")
    return relative


def test_real_pipeline_qc_reanalysis_and_joint(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    sequence = "".join(random.Random(84).choices("ACGT", k=8000))
    reference = synthetic_reference(tmp_path, sequence)
    inputs, outputs = tmp_path / "input", tmp_path / "output"
    single = write_fastqs(inputs, "SyntheticSE", False, sequence)
    paired = write_fastqs(inputs, "SyntheticPE", True, sequence)
    legacy = outputs / "gatk_db"
    legacy.mkdir(parents=True)
    (legacy / "callset.json").write_text("preserve this legacy fixture")
    for relative in (single, paired):
        assert reprocess(reference, relative, inputs, outputs, WORKFLOWS, 2) == "COMPLETED"
        assert reprocess(reference, relative, inputs, outputs, WORKFLOWS, 2) == "ALREADY_COMPLETE"
    repeat_root = tmp_path / "repeat"
    assert reprocess(reference, single, inputs, repeat_root, WORKFLOWS, 2) == "COMPLETED"

    def records(root):
        gvcf = artifacts(reference.dataset_output(root / single), "SyntheticSE")["gvcf"]
        with gzip.open(gvcf, "rt") as stream:
            return [line for line in stream if not line.startswith("##")]

    assert records(outputs) == records(repeat_root)
    run_joint(reference, (single, paired), outputs, WORKFLOWS, 2)
    settings = reference.joint_settings(outputs, WORKFLOWS)
    workspace = Path(settings["workspace"])
    assert workspace.with_suffix(".reference_id").read_text().strip() == P14_ID
    assert '"qc": "PASS"' in (workspace.parent / REPORT).read_text()
    assert (legacy / "callset.json").read_text() == "preserve this legacy fixture"