"""Refresh an idle Bolt connection after a long-running workflow."""

from typing import Callable, TypeVar
from urllib.parse import unquote

from neo4j.exceptions import ServiceUnavailable
from neomodel import db
from restapi.utilities.logs import log

T = TypeVar("T")


def read_after_workflow(read: Callable[[], T]) -> T:
    # This neomodel version stores an escaped password in db.url but expects
    # a raw password on set_connection(). Decode only that component, once.
    credentials, address = db.url.rsplit("@", 1)
    scheme, userinfo = credentials.split("://", 1)
    user, password = userinfo.split(":", 1)
    url = f"{scheme}://{user}:{unquote(password)}@{address}"

    def reconnect() -> None:
        # set_connection creates a new driver without closing the old one.
        db.driver.close()
        db.set_connection(url)

    try:
        reconnect()
        return read()
    except ServiceUnavailable:
        log.warning("Retrying the post-workflow dataset read with a fresh Bolt driver")
        reconnect()
        return read()