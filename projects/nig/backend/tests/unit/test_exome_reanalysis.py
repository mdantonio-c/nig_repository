import gzip
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from nig.services import exome_reanalysis as runs
from nig.services.exome_reference import LEGACY_ID, P14_ID, load_exome_reference
from nig.services.joint_analysis import reference_marker

WORKFLOWS = Path(__file__).resolve().parents[2] / "snakemake"


@pytest.fixture
def install(tmp_path):
    root = tmp_path / "bundles"
    bundle = root / P14_ID / "bundle"
    bundle.mkdir(parents=True)
    vcf = ["dbsnp_157_test.vcf.gz", "Mills_and_1000G_gold_standard.indels.test.vcf.gz", "1000G_omni2.5.test.vcf.gz"]
    names = ["test.fasta", "test.dict", "test.interval_list"]
    names += [f"test.fasta.{suffix}" for suffix in "fai amb ann bwt pac sa alt".split()]
    names += vcf + [f"{name}.tbi" for name in vcf]
    for name in names:
        (bundle / name).write_text("@SQ\tSN:chr1\tLN:100\n")
    (bundle.parent / "manifest.yaml").write_text(yaml.safe_dump(dict(
        bundle_id=P14_ID,
        manifest_version=3,
        files=[{"path": f"bundle/{name}", "sha256": "0" * 64} for name in names],
    )))
    return root


@pytest.fixture
def layout(tmp_path):
    inputs = tmp_path / "input"
    outputs = tmp_path / "output"
    outputs.mkdir()
    datasets = []
    for sample in ("public1", "public2"):
        relative = runs.dataset_relative(*(str(uuid4()) for _ in range(3)))
        datasets.append(relative)
        source = inputs / relative
        source.mkdir(parents=True)
        (source / f"{sample}_R1.fastq.gz").write_bytes(gzip.compress(b"@r\nACGT\n+\nIIII\n"))
    return inputs, outputs, datasets


def test_default_config_is_identical_and_p14_is_isolated(install, tmp_path):
    legacy = load_exome_reference(workflows=WORKFLOWS, bundle_root=install)
    p14 = load_exome_reference(P14_ID, WORKFLOWS, install)
    assert legacy.reference_id == LEGACY_ID
    assert legacy.config == yaml.safe_load((WORKFLOWS / "config.yaml").read_text())
    assert legacy.dataset_output(tmp_path) == tmp_path
    assert p14.dataset_output(tmp_path) == tmp_path / f"ref-{P14_ID}"
    assert p14.config["IFILES"]["dbsnp"] == [path.name for path in p14.known_sites]
    assert all(path.parent == install / P14_ID / "bundle" for path in p14.known_sites)
    joint = p14.joint_settings(tmp_path, WORKFLOWS)
    assert joint["allow_unmarked_workspace"] is False
    assert Path(joint["workspace"]) == tmp_path / "joint" / "exome" / f"ref-{P14_ID}" / "gatk_db"
    assert joint["fasta"] == p14.config["GENOME"]["hg38"]


def test_bundle_rejects_missing_index_and_symlink(install, tmp_path):
    path = install / P14_ID / "bundle" / "dbsnp_157_test.vcf.gz.tbi"
    path.unlink()
    with pytest.raises(ValueError, match="Missing or unsafe"):
        load_exome_reference(P14_ID, WORKFLOWS, install)
    outside = tmp_path / "external"
    outside.write_text("different bundle")
    path.symlink_to(outside)
    with pytest.raises(ValueError, match="Missing or unsafe"):
        load_exome_reference(P14_ID, WORKFLOWS, install)


@pytest.mark.parametrize("reference_id", [LEGACY_ID, P14_ID])
def test_real_snakemake_sample_dag(reference_id, install, layout, monkeypatch, capfd, tmp_path):
    inputs, outputs, (relative, _) = layout
    reference = load_exome_reference(reference_id, WORKFLOWS, install)
    interval = tmp_path / "legacy.interval_list"
    if reference_id == LEGACY_ID:
        interval.touch()  # only required legacy on-disk input of this dry-run DAG
        reference.config["IFILES"]["inter"] = str(interval)
    monkeypatch.chdir(tmp_path)
    assert runs.reprocess(reference, relative, inputs, outputs, WORKFLOWS, 1, True) == "DRY_RUN"
    stdout, stderr = capfd.readouterr()
    command_log = stdout + stderr
    for path in [reference.config["GENOME"]["hg38"], *map(str, reference.known_sites)]:
        assert path in command_log
    assert not list(outputs.iterdir())


def fake_sample_workflow(_workflows, snakefile, stage, _configs, _cores, dry_run):
    assert snakefile == "Single_Sample.smk" and not dry_run
    sample, = [path.name.split("_R1")[0] for path in stage.glob("*_R1.fastq.gz")]
    for path in runs.artifacts(stage, sample).values():
        path.parent.mkdir(exist_ok=True)
        path.write_text("non-empty stub")
    gvcf = runs.artifacts(stage, sample)["gvcf"]
    with gzip.open(gvcf, "wt") as stream:
        stream.write('##contig=<ID=chr1,length=100>\n##ALT=<ID=NON_REF>\n##INFO=<ID=AS_test>\n')
        stream.write(f"#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\t{sample}\n")
        stream.write("chr1\t1\t.\tA\t<NON_REF>\t.\t.\t.\tGT\t0/0\n")
    runs.artifacts(stage, sample)["tbi"].touch()


def test_reprocess_publishes_once_and_detects_changed_artifacts(install, layout, monkeypatch):
    inputs, outputs, (relative, _) = layout
    reference = load_exome_reference(P14_ID, WORKFLOWS, install)
    legacy = outputs / relative / "legacy"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("keep")
    monkeypatch.setattr(runs, "run_workflow", fake_sample_workflow)
    monkeypatch.setattr(runs, "validate_p14", lambda *_: None)
    assert runs.reprocess(reference, relative, inputs, outputs, WORKFLOWS, 1) == "COMPLETED"
    assert runs.reprocess(reference, relative, inputs, outputs, WORKFLOWS, 1) == "ALREADY_COMPLETE"
    target = reference.dataset_output(outputs / relative)
    assert not list(target.glob("*_R1.fastq.gz"))
    assert legacy.read_text() == "keep"
    runs.artifacts(target, "public1")["bam"].write_text("changed")
    with pytest.raises(ValueError, match="differs from QC"):
        runs.reprocess(reference, relative, inputs, outputs, WORKFLOWS, 1)


def test_failed_rerun_does_not_publish_and_can_restart(install, layout, monkeypatch):
    inputs, outputs, (relative, _) = layout
    reference = load_exome_reference(P14_ID, WORKFLOWS, install)
    monkeypatch.setattr(runs, "snakemake", lambda *a, **kw: False)
    with pytest.raises(RuntimeError, match="Single_Sample.smk failed"):
        runs.reprocess(reference, relative, inputs, outputs, WORKFLOWS, 1)
    assert not reference.dataset_output(outputs / relative).exists()
    failure, = (outputs / relative).glob(f".ref-*.work-*/{runs.REPORT}")
    assert '"qc": "FAIL"' in failure.read_text()
    monkeypatch.setattr(runs, "run_workflow", fake_sample_workflow)
    monkeypatch.setattr(runs, "validate_p14", lambda *_: None)
    assert runs.reprocess(reference, relative, inputs, outputs, WORKFLOWS, 1) == "COMPLETED"


@pytest.mark.parametrize("marker", [None, LEGACY_ID, P14_ID])
def test_joint_never_updates_existing_workspace(install, layout, monkeypatch, marker):
    inputs, outputs, datasets = layout
    reference = load_exome_reference(P14_ID, WORKFLOWS, install)
    monkeypatch.setattr(runs, "run_workflow", fake_sample_workflow)
    monkeypatch.setattr(runs, "validate_p14", lambda *_: None)
    for relative in datasets:
        runs.reprocess(reference, relative, inputs, outputs, WORKFLOWS, 1)
    workspace = Path(reference.joint_settings(outputs, WORKFLOWS)["workspace"])
    workspace.mkdir(parents=True)
    callset = workspace / "callset.json"
    callset.write_text("{}")
    if marker:
        reference_marker(workspace).write_text(marker)
    with pytest.raises(ValueError, match="reference marker|created with reference|create-only"):
        runs.run_joint(reference, datasets, outputs, WORKFLOWS, 1)
    assert callset.read_text() == "{}"
    assert not (workspace.parent / "joint.csv").exists()


def test_qc_requires_exact_manifest_feature_path(tmp_path):
    good = tmp_path / "p14" / "sites.vcf.gz"
    fasta = str(good.with_suffix(".fasta"))
    log = tmp_path / "bqsr.log"
    log.write_text(f"gatk BaseRecalibrator --reference {fasta}\n"
                   f"FeatureManager - Using codec VCFCodec to read file file://{good}\n"
                   "org.example.BaseRecalibrator done. Elapsed time: 1 minute.\n")
    runs.require_gatk_log(log, "BaseRecalibrator", [good], fasta)
    with pytest.raises(RuntimeError, match="QC failed"):
        runs.require_gatk_log(log, "BaseRecalibrator", [tmp_path / "p12" / good.name], fasta)


def test_joint_rejects_relabelled_incompatible_input(install, layout, monkeypatch):
    inputs, outputs, datasets = layout
    reference = load_exome_reference(P14_ID, WORKFLOWS, install)
    monkeypatch.setattr(runs, "run_workflow", fake_sample_workflow)
    monkeypatch.setattr(runs, "validate_p14", lambda *_: None)
    for relative in datasets:
        runs.reprocess(reference, relative, inputs, outputs, WORKFLOWS, 1)
    # Even with matching report and checksums, a different dictionary must fail.
    reference.dictionary.write_text("@SQ\tSN:chr1\tLN:101\n")
    with pytest.raises(ValueError, match="admission QC"):
        runs.run_joint(reference, datasets, outputs, WORKFLOWS, 1)
    assert not (outputs / "joint").exists()