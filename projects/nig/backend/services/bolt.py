"""Refresh an idle Bolt connection after a long-running workflow."""

from typing import Callable, TypeVar

from neo4j.exceptions import ServiceUnavailable
from neomodel import db
from restapi.utilities.logs import log

T = TypeVar("T")


def read_after_workflow(read: Callable[[], T]) -> T:
    # Neomodel's set_connection creates a new driver but does not close the old one.
    url = db.url

    def reconnect() -> None:
        db.driver.close()
        db.set_connection(url)

    try:
        reconnect()
        return read()
    except ServiceUnavailable:
        log.warning("Retrying the post-workflow dataset read with a fresh Bolt driver")
        reconnect()
        return read()