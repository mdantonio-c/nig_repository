import importlib.util
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from restapi.connectors.celery import CeleryExt


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setattr(CeleryExt, "task", staticmethod(lambda **_: lambda f: f))
    path = Path(__file__).resolve().parents[2] / "tasks" / "launch_exome_p14.py"
    spec = importlib.util.spec_from_file_location("p14_task_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.Env, "get_bool", lambda *_: True)
    graph, runner = Mock(), Mock()
    monkeypatch.setattr(module, "neo4j", SimpleNamespace(get_instance=lambda: graph))
    monkeypatch.setattr(module, "subprocess", SimpleNamespace(run=runner))
    monkeypatch.setattr(module, "read_after_workflow", lambda read: read())
    dataset = graph.Dataset.nodes.get_or_none.return_value
    dataset.parent_study.single.return_value = SimpleNamespace(study_type="exome", uuid=uuid4())
    return module, graph, runner


def test_unclaimed_delivery_cannot_start_runner(worker):
    module, graph, runner = worker
    graph.cypher.return_value = []
    module.launch_exome_p14(SimpleNamespace(request=SimpleNamespace(id="job")), str(uuid4()))
    runner.assert_not_called()
    assert graph.cypher.call_count == 1


@pytest.mark.parametrize("succeeds", [True, False])
def test_finalize_uses_same_job_and_runner_outcome(worker, succeeds):
    module, graph, runner = worker
    graph.cypher.return_value = [["dataset"]]
    uuid = str(uuid4())
    task = SimpleNamespace(request=SimpleNamespace(id="job"))

    def run(*args, **kwargs):
        assert graph.cypher.call_count == 1
        assert args[0][0] == "/opt/miniconda3/bin/python"
        assert kwargs["check"] is True
        if not succeeds:
            raise subprocess.CalledProcessError(1, args[0])

    runner.side_effect = run
    if succeeds:
        module.launch_exome_p14(task, uuid)
    else:
        with pytest.raises(subprocess.CalledProcessError):
            module.launch_exome_p14(task, uuid)
    claim, finalize = graph.cypher.call_args_list
    assert (claim.args[0], finalize.args[0]) == (module.CLAIM, module.FINISH)
    assert claim.kwargs["job"] == finalize.kwargs["job"] == "job"
    assert finalize.kwargs["uuid"] == uuid
    assert finalize.kwargs["status"] == ("COMPLETED" if succeeds else "ERROR")
    assert (finalize.kwargs["error"] is None) is succeeds