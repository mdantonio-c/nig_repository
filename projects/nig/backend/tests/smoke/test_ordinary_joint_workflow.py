"""Run the manual Joint command/task against real GATK in an isolated runtime."""

import json
import os
import random
import shutil
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from snakemake import snakemake

from nig.services.exome_reanalysis import reprocess
from nig.services.exome_reference import P14_ID
from nig.services.joint_analysis import load_joint_settings, release_joint
from nig.tests.smoke.test_exome_p14_workflow import WORKFLOWS, synthetic_reference, write_fastqs
from nig.tests.unit.test_ordinary_joint import Harness, relation
from nig.snakemake.joint_inputs import imported_samples
from nig.scripts import init_joint_analysis as command
from nig.tasks import launch_joint_analysis as worker


def exercise(h, monkeypatch, tmp_path, kind, uuids, samples, config):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(command, "SNAKEMAKE_DIR", WORKFLOWS)
    monkeypatch.setattr(worker, "SNAKEMAKE_DIR", WORKFLOWS)
    settings = dict(config, java_heap="-Xmx2g -Xms256m", reader_threads=2,
                    workspace=str(tmp_path / "joint" / "db"),
                    genotype_dir=str(tmp_path / "joint" / "genotype"),
                    filtered_dir=str(tmp_path / "joint" / "filtered"))
    monkeypatch.setattr(h, "settings", lambda study_type: settings)
    stop_after_import = False

    def run_real(path, **kwargs):
        if stop_after_import:
            assert snakemake(path, until=["GenomicsDBImport"], **kwargs)
            assert imported_samples(Path(settings["workspace"]) / "callset.json") == set(samples)
            return False
        return snakemake(path, **kwargs)

    monkeypatch.setattr(worker, "snakemake", run_real)
    assert command.main(["--study-type", kind]) == 0
    assert not h.messages
    assert h.submit(kind, *uuids[:2]) == 0
    assert h.submit(kind, *uuids) == 2
    h.run()
    db = Path(settings["workspace"])
    assert imported_samples(db / "callset.json") == set(samples[:2])
    assert h.submit(kind, *uuids[:2]) == 0 and len(h.messages) == 1

    # Snapshot all persistent workflow state before the test-only interruption.
    backup = tmp_path / "checkpoint"
    shutil.copytree(db.parent, backup)
    assert h.submit(kind, *uuids) == 0
    stop_after_import = True
    with pytest.raises(RuntimeError, match="requires manual recovery"):
        h.run()
    assert h.submit(kind, uuids[-1]) == 2
    task_id = h.messages[-1][1]["task_id"]
    reservation = db.with_name(f".{db.name}.joint-reservation")
    for location in (db, Path(settings["genotype_dir"]), Path(settings["filtered_dir"])):
        shutil.rmtree(location)
        shutil.copytree(backup / location.name, location)
    assert imported_samples(db / "callset.json") == set(samples[:2])
    assert reservation.is_dir()
    release_joint(db, task_id)
    stop_after_import = False
    assert h.submit(kind, uuids[-1]) == 0
    h.run()
    assert imported_samples(db / "callset.json") == set(samples)
    assert h.submit(kind, *uuids) == 0 and len(h.messages) == 3


@pytest.mark.skipif(os.environ.get("NIG_EXOME_SMOKE") != "1", reason="requires the full NIG toolchain")
def test_exome_real_create_update_and_recovery(tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch)
    sequence = "".join(random.Random(84).choices("ACGT", k=8000))
    reference = synthetic_reference(tmp_path, sequence)
    samples = ["JointA", "JointB", "JointC"]
    uuids = []
    for index, sample in enumerate(samples):
        relative = write_fastqs(tmp_path / "inputs", sample, index != 0, sequence)
        assert reprocess(reference, relative, tmp_path / "inputs", h.output, WORKFLOWS, 2) == "COMPLETED"
        group, study, uuid = relative.parts
        dataset = NS(uuid=uuid, status="COMPLETED", joint_analysis=False,
                     exome_reference_id=P14_ID, omics_task_id=None, omics_status=None,
                     ownership=relation(NS(belongs_to=relation(NS(uuid=group)))),
                     parent_study=relation(NS(uuid=study, study_type="exome")),
                     job=NS(connect=lambda job: None), save=lambda: None)
        h.datasets[uuid] = dataset
        uuids.append(uuid)
    config = reference.joint_settings(h.output, WORKFLOWS)
    config["manifest_sha256"] = reference.manifest_sha256
    exercise(h, monkeypatch, tmp_path, "exome", uuids, samples, config)


@pytest.mark.skipif(os.environ.get("NIG_JOINT_DEV2_SMOKE") != "1", reason="requires curated dev2 fixtures mounted read-only")
def test_genome_real_dev2_create_update_and_recovery(tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch)
    output = Path("/data/output")
    assert os.statvfs(output).f_flag & os.ST_RDONLY
    for module in (command, worker):
        monkeypatch.setattr(module, "OUTPUT_ROOT", output)
    reports = [(path, json.loads(path.read_text())) for path in output.glob("*/*/*/omics/arrival-check.json")]
    uuids, samples = [], []
    for prefix in ("HG008-N", "HG008-T", "HG002-sub"):
        path, report = next((p, r) for p, r in sorted(reports) if r["expected_sample"].startswith(prefix + "_"))
        assert report["result"] == "PASS" and report["reference_id"] == P14_ID
        checks = {check["name"]: check["status"] for check in report["checks"]}
        assert all(checks[key] == "PASS" for key in ("gvcf_contigs_eq_dict", "gvcf_single_sample", "gvcf_as_annotations"))
        gvcf = Path(report["gvcf"])
        bam, = path.parent.glob("*.bam")
        bai, = path.parent.glob("*.bai")
        files = {"GVCF": gvcf, "TBI": Path(f"{gvcf}.tbi"), "BAM": bam, "BAI": bai}
        group, study, uuid = path.relative_to(output).parts[:3]
        h.datasets[uuid] = NS(
            uuid=uuid, status="COMPLETED", joint_analysis=False,
            exome_reference_id=None, omics_task_id="fixture", omics_status="COMPLETED",
            omics_output_prefix=gvcf.name,
            omics_artifacts=NS(all=lambda files=files: [NS(kind=k, status="DELETED",
                local_path=str(p), name=p.name, size=p.stat().st_size) for k, p in files.items()]),
            ownership=relation(NS(belongs_to=relation(NS(uuid=group)))),
            parent_study=relation(NS(uuid=study, study_type="genome")),
            job=NS(connect=lambda job: None), save=lambda: None,
        )
        uuids.append(uuid)
        samples.append(report["expected_sample"])
    config = load_joint_settings(WORKFLOWS / "joint.yaml", "genome")
    source_intervals = Path(config["intervals"]).read_text().splitlines()
    interval = tmp_path / "window.interval_list"
    headers = [line for line in source_intervals if line.startswith("@")]
    rows = [line.split("\t") for line in source_intervals if line.startswith("chr1\t")]
    windows = [(max(7_000_000, int(start)), min(7_200_000, int(end)))
               for _, start, end, *_ in rows if int(start) <= 7_200_000 and int(end) >= 7_000_000]
    assert windows
    interval.write_text("\n".join(headers + [f"chr1\t{start}\t{end}\t+\tsmoke" for start, end in windows]) + "\n")
    config["intervals"] = str(interval)
    exercise(h, monkeypatch, tmp_path, "genome", uuids, samples, config)