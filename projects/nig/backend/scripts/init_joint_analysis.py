#!/usr/bin/python3
"""Preview or explicitly submit one ordinary Joint cohort. Never run from cron."""

import argparse
import json
from pathlib import Path
from typing import Optional, Sequence
from uuid import uuid4

from nig.endpoints import OUTPUT_ROOT
from nig.services.joint_analysis import (
    joint_enabled,
    ordinary_joint_settings,
    plan_joint,
    release_joint,
    reservation_path,
    reserve_joint,
)
from restapi.connectors import celery, neo4j
from restapi.utilities.logs import log

SNAKEMAKE_DIR = Path("/snakemake")

def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-type", required=True, choices=("exome", "genome"))
    parser.add_argument("--dataset", action="append", default=[], help="Reviewed dataset UUID (repeatable)")
    parser.add_argument("--submit", action="store_true", help="Send only the explicitly reviewed datasets")
    args = parser.parse_args(argv)
    if len(args.dataset) != len(set(args.dataset)):
        parser.error("Duplicate --dataset UUID")
    if args.submit and not args.dataset:
        parser.error("--submit requires explicit --dataset UUIDs from the preview")

    settings = ordinary_joint_settings(SNAKEMAKE_DIR, args.study_type)
    workspace = Path(settings["workspace"])
    graph = neo4j.get_instance()
    unknown = {}
    if args.dataset:
        datasets = []
        for uuid in args.dataset:
            dataset = graph.Dataset.nodes.get_or_none(uuid=uuid)
            if dataset is None:
                unknown[uuid] = "Dataset not found"
            else:
                datasets.append(dataset)
    else:
        datasets = [d for d in graph.Dataset.nodes.filter(status="COMPLETED").all()
                    if any(s.study_type == args.study_type for s in d.parent_study.all())]
    try:
        update, entries, skipped = plan_joint(datasets, args.study_type, OUTPUT_ROOT, settings)
    except (ValueError, OSError) as exc:
        log.error("Joint plan refused: {}", exc)
        return 2
    skipped.update(unknown)
    busy = reservation_path(workspace).exists()
    enabled = joint_enabled(args.study_type)
    print(json.dumps({"study_type": args.study_type, "reference_id": settings["reference_id"],
                      "workspace": str(workspace), "update": update, "busy": busy,
                      "enabled": enabled, "datasets": [e.uuid for e in entries],
                      "excluded": skipped}, sort_keys=True), flush=True)
    if not args.submit:
        return 0
    if busy or not enabled:
        log.error("Joint submission blocked: workspace reserved or flow disabled")
        return 2
    rejected = {key: reason for key, reason in skipped.items() if reason != "Sample already acquired"}
    if rejected:
        log.error("Joint submission blocked: reviewed cohort includes rejected datasets")
        return 2
    if not entries:
        return 0
    if not update and len(entries) < 2:
        log.error("Joint creation requires at least two distinct samples")
        return 2
    app = celery.get_instance().celery_app
    task_id = str(uuid4())
    try:
        reserve_joint(workspace, task_id)
    except FileExistsError:
        log.error("Joint workspace already reserved")
        return 2
    try:
        # A previous task may have completed between preview and mkdir.
        current = [graph.Dataset.nodes.get_or_none(uuid=uuid) for uuid in args.dataset]
        if any(dataset is None for dataset in current):
            raise ValueError("Reviewed dataset was removed")
        new_update, new_entries, new_skipped = plan_joint(
            current, args.study_type, OUTPUT_ROOT, settings
        )
        if (new_update, new_entries, new_skipped) != (update, entries, skipped):
            raise ValueError("Reviewed Joint plan changed; preview again")
    except Exception:
        # Nothing has been submitted, so only this new reservation is removed.
        release_joint(workspace, task_id, running=False)
        raise
    log.info("Reserved Joint workspace {} for task {}", workspace, task_id)
    # Do not retry or remove the reservation if delivery is ambiguous.
    app.send_task("launch_joint_analysis", args=([e.uuid for e in entries],),
                  kwargs={"study_type": args.study_type}, task_id=task_id, retry=False)
    print(json.dumps({"submitted_task_id": task_id}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
