import ast
from pathlib import Path
from typing import Callable, TypeVar
from unittest.mock import Mock, call

import pytest


class ServiceUnavailable(Exception):
    pass


@pytest.mark.parametrize(
    "outcomes,expected_error,attempts",
    [
        (["dataset"], None, 1),
        ([ServiceUnavailable(), "dataset"], None, 2),
        ([ServiceUnavailable(), ServiceUnavailable()], ServiceUnavailable, 2),
        ([ValueError()], ValueError, 1),
    ],
)
def test_post_workflow_read(outcomes, expected_error, attempts):
    path = Path(__file__).resolve().parents[2] / "tasks" / "launch_pipeline.py"
    tree = ast.parse(path.read_text())
    helper, = [n for n in tree.body if isinstance(n, ast.FunctionDef)
               and n.name == "_read_after_workflow"]
    db = Mock(url="bolt://example.invalid:7687")
    read = Mock(side_effect=outcomes)
    log = Mock()
    sequence = Mock()
    sequence.attach_mock(db, "db")
    sequence.attach_mock(read, "read")
    namespace = dict(db=db, log=log, ServiceUnavailable=ServiceUnavailable,
                     Callable=Callable, T=TypeVar("T"))
    exec(compile(ast.Module(body=[helper], type_ignores=[]), str(path), "exec"), namespace)
    if expected_error is None:
        assert namespace[helper.name](read) == "dataset"
    else:
        with pytest.raises(expected_error):
            namespace[helper.name](read)
    assert sequence.mock_calls == [
        call.db.driver.close(), call.db.set_connection(db.url), call.read()
    ] * attempts
    assert log.warning.call_count == attempts - 1