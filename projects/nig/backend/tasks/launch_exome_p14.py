"""Run one explicitly p14 exome with the qualified Conda runtime."""

import os
import subprocess
from datetime import datetime, timezone
from uuid import UUID

from nig.endpoints import INPUT_ROOT, OUTPUT_ROOT
from nig.services.bolt import read_after_workflow
from nig.services.exome_reference import P14_ID
from restapi.connectors import neo4j
from restapi.connectors.celery import CeleryExt, Task
from restapi.env import Env

# Lock the dataset before reading its status. A duplicate broker delivery
# cannot start another run or overwrite an existing job.
CLAIM = """
MATCH (d:Dataset {uuid: $uuid})
SET d._p14_claim_lock = $job
REMOVE d._p14_claim_lock
WITH d
WHERE d.status = 'UPLOAD COMPLETED' AND d.omics_task_id IS NULL
MATCH (s:Study)-[:CONTAINS]->(d)
WITH d, collect(s) AS studies
WHERE size(studies) = 1 AND studies[0].study_type = 'exome'
CREATE (j:Job {uuid: $job, created: $now, modified: $now})
CREATE (d)-[:ANALYZED_BY {status: 'RUNNING'}]->(j)
SET d.status = 'RUNNING', d.status_update = $now, d.modified = $now
RETURN d.uuid
"""

FINISH = """
MATCH (d:Dataset {uuid: $uuid})-[r:ANALYZED_BY]->(:Job {uuid: $job})
WHERE d.status = 'RUNNING' AND r.status = 'RUNNING'
SET d.status = $status, d.status_update = $now, d.modified = $now,
    d.error_message = $error, r.status = $status, r.error_message = $error
FOREACH (_ IN CASE WHEN $error IS NULL THEN [1] ELSE [] END |
    SET d.exome_reference_id = $reference_id)
RETURN d.uuid
"""

RUNNER = """
import sys
from pathlib import Path
from nig.services.exome_reanalysis import dataset_relative, reprocess
from nig.services.exome_reference import P14_ID, WORKFLOWS, load_exome_reference

relative = dataset_relative(*sys.argv[1:4])
reference = load_exome_reference(P14_ID)
result = reprocess(reference, relative, Path(sys.argv[4]), Path(sys.argv[5]),
                   WORKFLOWS, int(sys.argv[6]))
if result not in ('COMPLETED', 'ALREADY_COMPLETE'):
    raise RuntimeError('Unexpected p14 outcome')
"""


@CeleryExt.task(idempotent=False)
def launch_exome_p14(self: Task[[str], None], dataset_uuid: str) -> None:
    if not Env.get_bool("EXOME_P14_ENABLE", False):
        return
    uuid = str(UUID(dataset_uuid))
    graph = neo4j.get_instance()
    job = self.request.id
    if not graph.cypher(CLAIM, uuid=uuid, job=job, now=datetime.now(timezone.utc).timestamp()):
        return

    def finish(error: bool) -> None:
        # Refresh the idle Bolt connection, but do not replay a write whose
        # outcome is uncertain. Retry only the connectivity read.
        read_after_workflow(lambda: graph.Dataset.nodes.get_or_none(uuid=uuid))
        rows = graph.cypher(
            FINISH, uuid=uuid, job=job, now=datetime.now(timezone.utc).timestamp(),
            status="ERROR" if error else "COMPLETED",
            error="p14 analysis failed" if error else None, reference_id=P14_ID,
        )
        if not rows:
            raise RuntimeError("p14 job no longer owns the dataset")

    try:
        dataset = graph.Dataset.nodes.get_or_none(uuid=uuid)
        study = dataset.parent_study.single()
        owner = dataset.ownership.single()
        group = owner.belongs_to.single() if owner else None
        if study is None or study.study_type != "exome" or group is None:
            raise ValueError("p14 requires an owned exome dataset")
        env = dict(os.environ)
        env["PATH"] = "/opt/miniconda3/bin:" + env.get("PATH", "")
        env["PYTHONPATH"] = (
            "/code:/usr/local/lib/python3.9/dist-packages:"
            "/usr/local/lib/python3.9/site-packages"
        )
        subprocess.run(
            ["/opt/miniconda3/bin/python", "-c", RUNNER, str(group.uuid),
             str(study.uuid), uuid, str(INPUT_ROOT), str(OUTPUT_ROOT), "2"],
            env=env, check=True,
        )
    except Exception:
        finish(error=True)
        raise
    finish(error=False)