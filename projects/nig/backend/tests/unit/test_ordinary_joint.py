import csv
import hashlib
import inspect
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
import yaml
from nig.scripts import init_joint_analysis as command
from nig.services import joint_analysis as service
from nig.services.exome_publication import REPORT, SCHEMA_VERSION, artifacts
from nig.services.exome_reference import P14_ID
from nig.tasks import launch_joint_analysis as worker


def relation(value):
    return NS(single=lambda: value, all=lambda: [value])


def publish(root, uuid, kind, sample=None):
    dataset = NS(
        uuid=uuid, status="COMPLETED", joint_analysis=False,
        exome_reference_id=None, omics_task_id=None, omics_status=None,
        ownership=relation(NS(belongs_to=relation(NS(uuid="group")))),
        parent_study=relation(NS(uuid="study", study_type=kind)),
        job=NS(connect=lambda job: None), save=lambda: None,
    )
    directory = root / "group" / "study" / uuid
    sample = sample or uuid
    if kind == "exome":
        dataset.exome_reference_id = P14_ID
        directory /= f"ref-{P14_ID}"
        files = artifacts(directory, sample)
    else:
        dataset.omics_task_id = "remote"
        dataset.omics_status = "COMPLETED"
        sample = f"{sample}_{uuid}"
        dataset.omics_output_prefix = f"{sample}.g.vcf.gz"
        directory /= "omics"
        files = {
            "gvcf": directory / dataset.omics_output_prefix,
            "tbi": directory / f"{dataset.omics_output_prefix}.tbi",
            "bam": directory / f"{sample}.bam",
            "bai": directory / f"{sample}.bam.bai",
        }
    for path in files.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"mock genomic artifact")
    if kind == "exome":
        (directory / REPORT).write_text(json.dumps({
            "schema_version": SCHEMA_VERSION, "sample": sample, "qc": "PASS",
            "dataset_id": uuid, "reference_id": P14_ID, "manifest_sha256": "fingerprint",
            "artifact_size": {k: v.stat().st_size for k, v in files.items()},
            "artifact_sha256": {k: hashlib.sha256(v.read_bytes()).hexdigest() for k, v in files.items()},
        }))
    else:
        dataset.omics_artifacts = NS(all=lambda: [
            NS(kind=k.upper(), status="DELETED", local_path=str(p), name=p.name, size=p.stat().st_size)
            for k, p in files.items()
        ])
        (directory / "arrival-check.json").write_text(json.dumps({
            "report_type": "nig_omics_arrival_check", "result": "PASS", "reference_id": P14_ID,
            "gvcf": str(files["gvcf"]), "expected_sample": sample,
        }))
    return dataset, files


class Harness:
    def __init__(self, path, monkeypatch):
        self.output = path / "output"
        self.workflows = path / "workflows"
        self.workflows.mkdir()
        (self.workflows / "config.yaml").touch()
        self.datasets, self.jobs, self.messages = {}, {}, []
        self.calls = []
        self.fail = False
        self.enabled = {"exome", "genome"}

        def job(**props):
            j = NS(**props)
            j.save = lambda: self.jobs.setdefault(j.uuid, j)
            return j

        job.nodes = NS(filter=lambda uuid: NS(all=lambda: [self.jobs[uuid]] if uuid in self.jobs else []))
        graph = NS(Dataset=NS(nodes=NS(get_or_none=lambda uuid: self.datasets.get(uuid),
                                     filter=lambda **kw: NS(all=lambda: list(self.datasets.values())))),
                   JointAnalysisJob=job)
        for module in (command, worker):
            monkeypatch.setattr(module, "neo4j", NS(get_instance=lambda: graph))
            monkeypatch.setattr(module, "ordinary_joint_settings", lambda workflows, kind: self.settings(kind))
            monkeypatch.setattr(module, "joint_enabled", lambda kind: kind in self.enabled)
            monkeypatch.setattr(module, "SNAKEMAKE_DIR", self.workflows)
            monkeypatch.setattr(module, "OUTPUT_ROOT", self.output)
        broker = NS(send_task=lambda name, **kwargs: self.messages.append((name, kwargs)))
        monkeypatch.setattr(command, "celery", NS(get_instance=lambda: NS(celery_app=broker)))
        monkeypatch.setattr(worker, "DATA_PATH", path)
        monkeypatch.setattr(worker, "snakemake", self.workflow)

    def settings(self, kind):
        root = self.output / "joint" / kind
        return dict(reference_id=P14_ID, manifest_sha256="fingerprint", workspace=str(root / "db"),
                    filtered_dir=str(root / "filtered"), reader_threads=2)

    def add(self, uuid, kind, sample=None):
        d, files = publish(self.output, uuid, kind, sample)
        self.datasets[uuid] = d
        return files

    def submit(self, kind, *uuids):
        return command.main(["--study-type", kind, "--submit",
                             *(arg for d in uuids for arg in ("--dataset", d))])

    def run(self, index=-1):
        name, message = self.messages[index]
        assert name == "launch_joint_analysis" and not message["retry"]
        task = NS(request=NS(id=message["task_id"]), name=name)
        return inspect.unwrap(worker.launch_joint_analysis.__wrapped__)(task, *message["args"], **message["kwargs"])

    def workflow(self, path, *, workdir, **kwargs):
        config = yaml.safe_load((workdir / "joint_run.yaml").read_text())["JOINT"]
        db = Path(config["workspace"])
        existing = service.imported_samples(db / "callset.json")
        with (workdir / "joint.csv").open() as stream:
            new = {row["Sample"] for row in csv.DictReader(stream)}
        assert new and not new & existing
        self.calls.append((config["update"], new))
        db.mkdir(exist_ok=True)
        samples = sorted(existing | new)
        (db / "callset.json").write_text(json.dumps({"callsets": [{"sample_name": s} for s in samples]}))
        if self.fail:
            return False
        filtered = Path(config["filtered_dir"])
        filtered.mkdir(exist_ok=True)
        (filtered / "multisample_filtered_vars.vcf").write_text("#CHROM\t1\t2\t3\t4\t5\t6\t7\t8\t" + "\t".join(samples))
        return True


@pytest.mark.parametrize("kind", ["exome", "genome"])
def test_preview_create_update_noop_and_ambiguous_retry(kind, tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch)
    for uuid in ("A", "B", "C"):
        h.add(uuid, kind)
    assert command.main(["--study-type", kind]) == 0
    assert not h.messages
    assert h.submit(kind, "A") == 2
    assert h.submit(kind, "A", "B") == 0
    assert h.submit(kind, "B", "C") == 2
    h.run()
    h.run()  # completed task redelivery
    assert h.submit(kind, "A", "B") == 0
    assert len(h.messages) == 1
    assert h.submit(kind, "A", "B", "C") == 0
    assert h.messages[-1][1]["args"] == (["C"],)
    h.fail = True
    with pytest.raises(RuntimeError):
        h.run()
    assert h.jobs[h.messages[-1][1]["task_id"]].status == "ERROR"
    assert h.datasets["C"].status == "COMPLETED" and not h.datasets["C"].joint_analysis
    assert h.submit(kind, "C") == 2
    with pytest.raises(RuntimeError, match="already exists"):
        h.run()

    # Operator-controlled recovery restores the known-good callset before releasing.
    workspace = Path(h.settings(kind)["workspace"])
    callset = workspace / "callset.json"
    data = json.loads(callset.read_text())
    data["callsets"] = [x for x in data["callsets"] if x["sample_name"] not in {"C", "C_C"}]
    callset.write_text(json.dumps(data))
    service.release_joint(workspace, h.messages[-1][1]["task_id"])
    h.fail = False
    assert h.submit(kind, "C") == 0
    h.run()
    assert h.datasets["C"].joint_analysis
    assert [update for update, _ in h.calls] == [False, True, True]


def test_legacy_missing_index_and_disabled_flow_never_submit(tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch)
    h.add("legacy", "exome")
    h.datasets["legacy"].exome_reference_id = None
    h.add("broken", "exome")["tbi"].unlink()
    h.add("valid", "exome")
    assert h.submit("exome", "legacy", "valid") == 2
    assert h.submit("exome", "broken", "valid") == 2
    h.enabled.remove("exome")
    assert h.submit("exome", "valid") == 2
    assert not h.messages


@pytest.mark.parametrize("kind", ["exome", "genome"])
def test_worker_rechecks_publication_and_retains_reservation(kind, tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch)
    h.add("A", kind)
    files = h.add("B", kind)
    assert h.submit(kind, "A", "B") == 0
    files["tbi"].unlink()
    with pytest.raises(service.JointAnalysisSelectionError, match="changed"):
        h.run()
    assert not h.jobs and not h.calls
    assert service.reservation_path(Path(h.settings(kind)["workspace"])).exists()


def test_reservations_are_exclusive_and_start_is_once(tmp_path):
    workspace = tmp_path / "db"

    def claim(token):
        try:
            service.reserve_joint(workspace, token)
        except FileExistsError:
            return None
        return token

    with ThreadPoolExecutor(4) as pool:
        winners = [v for v in pool.map(claim, "ABCD") if v]
    assert len(winners) == 1
    with pytest.raises(service.JointAnalysisSelectionError):
        service.start_joint(workspace, "other")
    service.start_joint(workspace, winners[0])
    with pytest.raises(FileExistsError):
        service.start_joint(workspace, winners[0])


def test_changed_plan_after_reservation_never_submits(tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch)
    h.add("A", "exome")
    files = h.add("B", "exome")

    def reserve(workspace, task_id):
        service.reserve_joint(workspace, task_id)
        files["tbi"].unlink()

    monkeypatch.setattr(command, "reserve_joint", reserve)
    with pytest.raises(ValueError, match="plan changed"):
        h.submit("exome", "A", "B")
    assert not h.messages
    assert not service.reservation_path(Path(h.settings("exome")["workspace"])).exists()


def test_workflow_connection_failure_is_not_retriable(tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch)
    h.add("A", "exome")
    h.add("B", "exome")
    assert h.submit("exome", "A", "B") == 0

    def disconnected(*args, **kwargs):
        raise ConnectionResetError("synthetic disconnect")

    monkeypatch.setattr(worker, "snakemake", disconnected)
    with pytest.raises(RuntimeError, match="requires manual recovery") as error:
        h.run()
    assert isinstance(error.value.__cause__, ConnectionResetError)
    assert h.jobs[h.messages[-1][1]["task_id"]].status == "ERROR"


def test_incompatible_workspace_is_not_touched(tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch)
    h.add("A", "exome")
    h.add("B", "exome")
    workspace = Path(h.settings("exome")["workspace"])
    workspace.mkdir(parents=True)
    service.write_reference_marker(workspace, "incompatible-reference")
    assert h.submit("exome", "A", "B") == 2
    assert not h.messages and not service.reservation_path(workspace).exists()


@pytest.mark.parametrize("status", [None, "RUNNING", "ERROR"])
def test_existing_job_blocks_execution(tmp_path, monkeypatch, status):
    h = Harness(tmp_path, monkeypatch)
    h.add("A", "exome")
    h.add("B", "exome")
    assert h.submit("exome", "A", "B") == 0
    task_id = h.messages[-1][1]["task_id"]
    h.jobs[task_id] = NS(status=status)
    with pytest.raises(RuntimeError, match="already exists"):
        h.run()
    reservation = service.reservation_path(Path(h.settings("exome")["workspace"]))
    assert not h.calls and not (reservation / "running").exists()


def test_error_save_does_not_replace_preparation_failure(tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch)
    h.add("A", "exome")
    h.add("B", "exome")
    assert h.submit("exome", "A", "B") == 0
    task_id = h.messages[-1][1]["task_id"]

    def graph_unavailable():
        raise ConnectionResetError("synthetic graph disconnect")

    def unwriteable_manifest(*args):
        h.jobs[task_id].save = graph_unavailable
        raise OSError("synthetic manifest failure")

    monkeypatch.setattr(worker, "write_joint_manifest", unwriteable_manifest)
    with pytest.raises(RuntimeError, match="requires manual recovery") as error:
        h.run()
    assert str(error.value.__cause__) == "synthetic manifest failure"
    reservation = service.reservation_path(Path(h.settings("exome")["workspace"]))
    assert not h.calls and (reservation / "running").is_dir()