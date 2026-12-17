"""J1/J5/J7: launch_joint_analysis runs one homogeneous, typed cohort."""

import inspect
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import nig
import pytest
import yaml
from celery.exceptions import Ignore
from nig.services.joint_analysis import JointAnalysisSelectionError
from nig.tasks import launch_joint_analysis as task
from restapi.connectors import celery as celery_connector

JOINT_YAML = Path(nig.__file__).parent / "snakemake" / "joint.yaml"


class Manager:
    def __init__(self, value: Any) -> None:
        self.value = value

    def single(self) -> Any:
        return self.value

    def all(self) -> List[Any]:
        return list(self.value)


class JobManager:
    def __init__(self) -> None:
        self.connected: List[Any] = []

    def connect(self, job: Any) -> None:
        self.connected.append(job)


class Dataset:
    def __init__(self, uuid: str, study_type: str) -> None:
        self.uuid = uuid
        self.parent_study = Manager(SimpleNamespace(uuid="s1", study_type=study_type))
        group = SimpleNamespace(uuid="g1")
        self.ownership = Manager(SimpleNamespace(belongs_to=Manager(group)))
        self.job = JobManager()
        self.status = "COMPLETED"
        self.joint_analysis: Optional[bool] = None
        self.saved = False
        self.omics_output_prefix: Optional[str] = None
        self.omics_artifacts = Manager([])

    def save(self) -> "Dataset":
        self.saved = True
        return self


class Graph:
    def __init__(self, datasets: List[Dataset]) -> None:
        by_uuid = {d.uuid: d for d in datasets}
        self.jobs: List[Any] = []
        self.Dataset = SimpleNamespace(
            nodes=SimpleNamespace(get_or_none=lambda uuid: by_uuid.get(uuid))
        )

        def joint_job(**props: Any) -> Any:
            job = SimpleNamespace(save=lambda: job, **props)
            self.jobs.append(job)
            return job

        joint_job.nodes = SimpleNamespace(
            filter=lambda uuid: SimpleNamespace(all=lambda: [j for j in self.jobs if j.uuid == uuid])
        )
        self.JointAnalysisJob = joint_job


class Env:
    def __init__(
        self, tmp_path: Path, monkeypatch: Any, datasets: List[Dataset], genome: bool
    ) -> None:
        self.root = tmp_path
        self.data = tmp_path / "data"
        self.graph = Graph(datasets)
        self.calls: List[Dict[str, Any]] = []
        snakemake_dir = tmp_path / "snakemake"
        snakemake_dir.mkdir()
        (snakemake_dir / "config.yaml").write_text("PARAMS: {}\n")
        (snakemake_dir / "Joint_samples.smk").write_text("# workflow\n")
        # real settings, with outputs moved under the test directory
        settings = yaml.safe_load(JOINT_YAML.read_text())
        for section in settings.values():
            for key in ("workspace", "genotype_dir", "filtered_dir"):
                section[key] = str(self.data) + section[key][len("/data") :]
        (snakemake_dir / "joint.yaml").write_text(yaml.safe_dump(settings))
        self.settings = settings
        self.result = True

        def run_snakemake(path: Path, **kwargs: Any) -> bool:
            self.calls.append(dict(kwargs, path=path))
            return self.result

        monkeypatch.setattr(task, "neo4j", SimpleNamespace(get_instance=lambda: self.graph))
        monkeypatch.setattr(task, "DATA_PATH", self.data)
        monkeypatch.setattr(task, "INPUT_ROOT", self.data / "input")
        monkeypatch.setattr(task, "OUTPUT_ROOT", self.data / "output")
        monkeypatch.setattr(task, "SNAKEMAKE_DIR", snakemake_dir)
        monkeypatch.setattr(task, "genome_joint_enabled", lambda: genome)
        monkeypatch.setattr(
            task, "snakemake", run_snakemake
        )

    def run(self, uuids: List[str], study_type: Optional[str]) -> None:
        fake_task = SimpleNamespace(request=SimpleNamespace(id="task-1"), name="joint")
        inspect.unwrap(task.launch_joint_analysis.__wrapped__)(
            fake_task, uuids, "Joint_samples.smk", True, study_type
        )

    def nothing_created(self) -> bool:
        return not self.graph.jobs and not self.calls and not self.data.exists()


def exome_dataset(env_root: Path, uuid: str, samples: List[str]) -> Dataset:
    dataset = Dataset(uuid, "exome")
    input_dir = env_root / "data" / "input" / "g1" / "s1" / uuid
    input_dir.mkdir(parents=True)
    for sample in samples:
        (input_dir / f"{sample}_R1.fastq.gz").touch()
        (input_dir / f"{sample}_R2.fastq.gz").touch()
    return dataset


def genome_dataset(env_root: Path, uuid: str, tbi: bool = True) -> Dataset:
    dataset = Dataset(uuid, "genome")
    dataset.omics_output_prefix = f"WGS1_{uuid}.g.vcf.gz"
    gvcf = env_root / "omics" / uuid / dataset.omics_output_prefix
    gvcf.parent.mkdir(parents=True)
    gvcf.touch()
    if tbi:
        Path(f"{gvcf}.tbi").touch()
    dataset.omics_artifacts = Manager(
        [SimpleNamespace(kind="GVCF", status="DOWNLOADED", local_path=str(gvcf))]
    )
    return dataset


def run_config(workdir: Path) -> Dict[str, Any]:
    return yaml.safe_load((workdir / "joint_run.yaml").read_text())["JOINT"]


def test_mixed_cohort_is_refused_before_creating_anything(
    tmp_path: Path, monkeypatch: Any
) -> None:
    datasets = [Dataset("e1", "exome"), Dataset("g1", "genome")]
    env = Env(tmp_path, monkeypatch, datasets, genome=True)

    for study_type in ("exome", "genome", None):
        with pytest.raises(JointAnalysisSelectionError):
            env.run(["e1", "g1"], study_type)

    assert env.nothing_created()


def test_missing_dataset_is_refused(tmp_path: Path, monkeypatch: Any) -> None:
    env = Env(tmp_path, monkeypatch, [Dataset("e1", "exome")], genome=False)

    with pytest.raises(JointAnalysisSelectionError):
        env.run(["e1", "unknown"], "exome")
    assert env.nothing_created()


def test_genome_is_refused_while_the_flag_is_off(tmp_path: Path, monkeypatch: Any) -> None:
    datasets = [genome_dataset(tmp_path, "g1")]
    env = Env(tmp_path, monkeypatch, datasets, genome=False)

    with pytest.raises(JointAnalysisSelectionError, match="JOINT_GENOME_ENABLE"):
        env.run(["g1"], "genome")
    assert env.nothing_created()


def test_exome_joint_keeps_its_layout(tmp_path: Path, monkeypatch: Any) -> None:
    d1 = exome_dataset(tmp_path, "d1", ["S1"])
    d2 = exome_dataset(tmp_path, "d2", ["S10"])
    missing = Dataset("d3", "exome")  # no input folder: skipped as before
    env = Env(tmp_path, monkeypatch, [d1, d2, missing], genome=False)

    env.run(["d1", "d2", "d3"], "exome")

    workdir = env.data / "jobs" / "task-1"
    (job,) = env.graph.jobs
    assert (job.uuid, job.study_type, job.reference_id) == (
        "task-1",
        "exome",
        "nig-legacy-grch38p12-dbsnp154-v0",
    )
    out = env.data / "output" / "g1" / "s1"
    assert (workdir / "joint.csv").read_text().splitlines() == [
        "Sample,Dataset,Gvcf",
        f"S1,d1,{out}/d1/gatk_gvcf/S1_sort_nodup.g.vcf.gz",
        f"S10,d2,{out}/d2/gatk_gvcf/S10_sort_nodup.g.vcf.gz",
    ]
    assert not (workdir / "fastq.csv").exists()
    assert run_config(workdir) == dict(
        env.settings["exome"], study_type="exome", update=False
    )
    assert (workdir / "Joint_samples.smk").is_file() and (workdir / "tmp").is_dir()
    assert d1.joint_analysis and d2.joint_analysis and d1.job.connected == [job]
    assert missing.joint_analysis is None and not missing.job.connected
    (call,) = env.calls
    assert call["path"] == workdir / "Joint_samples.smk"
    assert call["workdir"] == workdir
    assert call["configfiles"] == [workdir / "config.yaml", workdir / "joint_run.yaml"]
    assert call["forceall"] is True


def test_existing_unmarked_exome_workspace_is_updated_untouched(
    tmp_path: Path, monkeypatch: Any
) -> None:
    d1 = exome_dataset(tmp_path, "d1", ["S1"])
    env = Env(tmp_path, monkeypatch, [d1], genome=False)
    workspace = Path(env.settings["exome"]["workspace"])
    workspace.mkdir(parents=True)
    (workspace / "callset.json").write_text('{"callsets": []}')

    env.run(["d1"], "exome")

    assert run_config(env.data / "jobs" / "task-1")["update"] is True
    assert [p.name for p in workspace.iterdir()] == ["callset.json"]
    assert not workspace.with_name("gatk_db.reference_id").exists()


def test_genome_joint_uses_bundle_namespace_and_artifacts(
    tmp_path: Path, monkeypatch: Any
) -> None:
    g1 = genome_dataset(tmp_path, "g1")
    env = Env(tmp_path, monkeypatch, [g1], genome=True)

    env.run(["g1"], "genome")

    workdir = env.data / "jobs" / "joint" / "genome" / "task-1"
    (job,) = env.graph.jobs
    assert (job.study_type, job.reference_id) == (
        "genome",
        "nig-grch38p14-dbsnp157-chr-v1",
    )
    gvcf = tmp_path / "omics" / "g1" / "WGS1_g1.g.vcf.gz"
    assert (workdir / "joint.csv").read_text().splitlines() == [
        "Sample,Dataset,Gvcf",
        f"WGS1_g1,g1,{gvcf}",
    ]
    config = run_config(workdir)
    assert config["update"] is False
    assert config["workspace"] == str(env.data / "output/joint/genome/gatk_db")
    marker = env.data / "output/joint/genome/gatk_db.reference_id"
    assert marker.read_text() == "nig-grch38p14-dbsnp157-chr-v1\n"
    assert g1.joint_analysis and g1.job.connected == [job]
    assert env.calls[0]["configfiles"][-1] == workdir / "joint_run.yaml"


def test_genome_without_index_fails_closed(tmp_path: Path, monkeypatch: Any) -> None:
    g1 = genome_dataset(tmp_path, "g1", tbi=False)
    env = Env(tmp_path, monkeypatch, [g1], genome=True)

    with pytest.raises(JointAnalysisSelectionError, match="tbi"):
        env.run(["g1"], "genome")
    assert env.nothing_created()


def test_workspace_of_another_reference_is_refused(
    tmp_path: Path, monkeypatch: Any
) -> None:
    g1 = genome_dataset(tmp_path, "g1")
    env = Env(tmp_path, monkeypatch, [g1], genome=True)
    workspace = Path(env.settings["genome"]["workspace"])
    workspace.mkdir(parents=True)
    (workspace / "callset.json").write_text('{"callsets": []}')
    workspace.with_name("gatk_db.reference_id").write_text("other-bundle\n")

    with pytest.raises(JointAnalysisSelectionError, match="other-bundle"):
        env.run(["g1"], "genome")
    assert not env.graph.jobs and not env.calls
    assert not (env.data / "jobs").exists()


@pytest.mark.parametrize("existing_count", [1, 2])
def test_existing_job_blocks_redelivery_before_any_side_effect(
    tmp_path: Path, monkeypatch: Any, existing_count: int
) -> None:
    env = Env(tmp_path, monkeypatch, [], genome=True)
    for _ in range(existing_count):
        env.graph.JointAnalysisJob(uuid="task-1").save()
    monkeypatch.setattr(task, "load_joint_settings", lambda *a: pytest.fail("settings read on redelivery"))

    # Missing dataset: the duplicate guard must run before even cohort lookup.
    with pytest.raises(RuntimeError, match="already exists"):
        env.run(["missing"], "genome")

    assert len(env.graph.jobs) == existing_count
    assert not env.calls and not env.data.exists()


def test_second_delivery_does_not_rerun_a_successful_joint(
    tmp_path: Path, monkeypatch: Any
) -> None:
    g1 = genome_dataset(tmp_path, "g1")
    env = Env(tmp_path, monkeypatch, [g1], genome=True)
    env.run(["g1"], "genome")
    manifest = env.data / "jobs/joint/genome/task-1/joint.csv"
    before = manifest.read_bytes()

    env.run(["g1"], "genome")

    assert len(env.graph.jobs) == len(env.calls) == len(g1.job.connected) == 1
    assert manifest.read_bytes() == before


@pytest.mark.parametrize("study_type", ["exome", "genome"])
def test_joint_records_success_without_changing_dataset_status(
    tmp_path: Path, monkeypatch: Any, study_type: str
) -> None:
    dataset = (
        exome_dataset(tmp_path, "d1", ["S1"])
        if study_type == "exome"
        else genome_dataset(tmp_path, "d1")
    )
    env = Env(tmp_path, monkeypatch, [dataset], genome=True)

    env.run(["d1"], study_type)

    (job,) = env.graph.jobs
    assert job.status == "COMPLETED"
    assert job.error_message is None
    assert dataset.status == "COMPLETED"


@pytest.mark.parametrize("study_type", ["exome", "genome"])
def test_false_result_records_failure_and_blocks_a_second_execution(
    tmp_path: Path, monkeypatch: Any, study_type: str
) -> None:
    dataset = (
        exome_dataset(tmp_path, "d1", ["S1"])
        if study_type == "exome"
        else genome_dataset(tmp_path, "d1")
    )
    env = Env(tmp_path, monkeypatch, [dataset], genome=True)
    env.result = False

    with pytest.raises(RuntimeError, match="requires manual recovery"):
        env.run(["d1"], study_type)

    (job,) = env.graph.jobs
    assert job.status == "ERROR"
    assert "Snakemake" in job.error_message
    assert dataset.status == "COMPLETED"
    assert dataset.joint_analysis is True  # historical launch flag, not success
    before = {p: p.read_bytes() for p in env.data.rglob("*") if p.is_file()}

    with pytest.raises(RuntimeError, match="already exists"):
        env.run(["d1"], study_type)

    assert len(env.graph.jobs) == len(env.calls) == len(dataset.job.connected) == 1
    assert {p: p.read_bytes() for p in before} == before


@pytest.mark.parametrize("error_type", [ValueError, ConnectionResetError])
def test_workflow_exception_is_preserved_but_not_automatically_retried(
    tmp_path: Path, monkeypatch: Any, error_type: Any
) -> None:
    dataset = genome_dataset(tmp_path, "d1")
    env = Env(tmp_path, monkeypatch, [dataset], genome=True)
    original = error_type("workflow failed")

    def fail(*args: Any, **kwargs: Any) -> None:
        assert env.graph.jobs[0].status == "RUNNING"
        raise original

    monkeypatch.setattr(task, "snakemake", fail)
    with pytest.raises(RuntimeError, match="requires manual recovery") as failure:
        env.run(["d1"], "genome")

    assert failure.value.__cause__ is original
    assert not isinstance(failure.value, ConnectionResetError)
    assert env.graph.jobs[0].status == "ERROR"
    assert error_type.__name__ in env.graph.jobs[0].error_message
    assert dataset.status == "COMPLETED"


def test_preparation_failure_after_job_creation_is_recorded(
    tmp_path: Path, monkeypatch: Any
) -> None:
    dataset = genome_dataset(tmp_path, "d1")
    env = Env(tmp_path, monkeypatch, [dataset], genome=True)

    def fail(*args: Any, **kwargs: Any) -> None:
        raise OSError("cannot write manifest")

    monkeypatch.setattr(task, "write_joint_manifest", fail)
    with pytest.raises(RuntimeError, match="requires manual recovery"):
        env.run(["d1"], "genome")

    assert env.graph.jobs[0].status == "ERROR"
    assert not env.calls
    assert dataset.status == "COMPLETED"


def test_failure_to_save_error_preserves_the_workflow_cause(
    tmp_path: Path, monkeypatch: Any
) -> None:
    dataset = genome_dataset(tmp_path, "d1")
    env = Env(tmp_path, monkeypatch, [dataset], genome=True)
    original = ValueError("workflow failed")

    def database_down() -> None:
        raise ConnectionResetError("graph unavailable")

    def fail(*args: Any, **kwargs: Any) -> None:
        env.graph.jobs[0].save = database_down
        raise original

    monkeypatch.setattr(task, "snakemake", fail)
    with pytest.raises(RuntimeError, match="requires manual recovery") as failure:
        env.run(["d1"], "genome")

    assert failure.value.__cause__ is original


def test_connection_error_before_job_creation_is_left_retriable(
    tmp_path: Path, monkeypatch: Any
) -> None:
    env = Env(tmp_path, monkeypatch, [], genome=True)
    original = ConnectionResetError("graph unavailable")

    def fail() -> None:
        raise original

    monkeypatch.setattr(task, "neo4j", SimpleNamespace(get_instance=fail))
    with pytest.raises(ConnectionResetError) as failure:
        env.run(["d1"], "genome")

    assert failure.value is original
    assert env.nothing_created()


@pytest.mark.parametrize("mode", ["false", "connection_error", "existing_job"])
def test_celery_wrapper_marks_failure_without_retry(
    tmp_path: Path, monkeypatch: Any, mode: str
) -> None:
    dataset = genome_dataset(tmp_path, "d1")
    env = Env(tmp_path, monkeypatch, [dataset], genome=True)
    env.result = False
    if mode == "connection_error":

        def fail(*args: Any, **kwargs: Any) -> None:
            raise ConnectionResetError("workflow disconnected")

        monkeypatch.setattr(task, "snakemake", fail)
    elif mode == "existing_job":
        env.graph.JointAnalysisJob(uuid="task-1", status="ERROR").save()

    monkeypatch.setattr(
        celery_connector.CeleryExt,
        "app",
        SimpleNamespace(app_context=nullcontext),
    )
    monkeypatch.setattr(celery_connector, "TESTING", False)
    monkeypatch.setattr(
        celery_connector.Connector, "check_availability", lambda name: False
    )
    updates: List[Dict[str, Any]] = []
    events: List[str] = []
    celery_task = task.launch_joint_analysis
    monkeypatch.setattr(celery_task, "update_state", lambda **kw: updates.append(kw))
    monkeypatch.setattr(
        celery_task, "send_event", lambda event, **kw: events.append(event)
    )
    monkeypatch.setattr(
        celery_task, "retry", lambda **kw: pytest.fail("unsafe automatic retry")
    )
    celery_task.push_request(id="task-1", task="launch_joint_analysis", args=[])
    try:
        # Execute both the RAPyDo failure handler and Celery autoretry wrapper,
        # without broker, result backend or SMTP connections.
        with pytest.raises(Ignore):
            celery_task.run(["d1"], "Joint_samples.smk", True, "genome")
    finally:
        celery_task.pop_request()

    assert updates[0]["state"] == "FAILURE"
    assert updates[0]["meta"]["exc_type"] == "RuntimeError"
    assert events == ["task-failed"]
    assert len(env.graph.jobs) == 1
    assert env.graph.jobs[0].status == "ERROR"
