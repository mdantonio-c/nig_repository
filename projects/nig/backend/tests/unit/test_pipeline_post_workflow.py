import ast
from pathlib import Path
from typing import Callable, TypeVar
from unittest.mock import Mock, call
from urllib.parse import quote, unquote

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
    path = Path(__file__).resolve().parents[2] / "services" / "bolt.py"
    tree = ast.parse(path.read_text())
    helper, = [n for n in tree.body if isinstance(n, ast.FunctionDef)
               and n.name == "read_after_workflow"]
    password = "sample:@%2F#? /"
    db = Mock(url=f"bolt://nig:{quote(password)}@example.invalid:7687/neo4j")
    raw_url = f"bolt://nig:{password}@example.invalid:7687/neo4j"
    read = Mock(side_effect=outcomes)
    log = Mock()
    sequence = Mock()
    sequence.attach_mock(db, "db")
    sequence.attach_mock(read, "read")
    namespace = dict(db=db, log=log, ServiceUnavailable=ServiceUnavailable,
                     Callable=Callable, T=TypeVar("T"), unquote=unquote)
    exec(compile(ast.Module(body=[helper], type_ignores=[]), str(path), "exec"), namespace)
    if expected_error is None:
        assert namespace[helper.name](read) == "dataset"
    else:
        with pytest.raises(expected_error):
            namespace[helper.name](read)
    assert sequence.mock_calls == [
        call.db.driver.close(), call.db.set_connection(raw_url), call.read()
    ] * attempts
    assert log.warning.call_count == attempts - 1