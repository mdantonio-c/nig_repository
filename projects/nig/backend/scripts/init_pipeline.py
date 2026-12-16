#!/usr/bin/python3
"""Dispatch datasets ready for analysis to the local Snakemake pipeline.

Note: ``genome`` studies must never be picked up by this
local dispatcher. They are delegated to Omics/Parabricks, dispatched instead by
``init_omics_pipeline.py``. Only datasets belonging to an ``exome`` study are
selected here; datasets with a missing/unexpected ``study_type`` are skipped
(and logged) rather than run locally, since running the wrong pipeline is a
security/data-integrity concern, not just an efficiency one.
"""

from typing import Any, List

from restapi.connectors import celery, neo4j
from restapi.env import Env
from restapi.utilities.logs import log

# The only study_type allowed to run on the local Snakemake pipeline.
LOCAL_STUDY_TYPE = "exome"


def select_local_datasets(datasets: List[Any]) -> List[Any]:
    """Filter datasets down to those belonging to a local (exome) study.

    A dataset is excluded (and never queued locally) if it has no parent
    study, or if the parent study's ``study_type`` is not ``"exome"``
    (e.g. ``"genome"``, delegated to Omics).
    """
    selected = []
    for dataset in datasets:
        study = dataset.parent_study.single()
        if study is None:
            log.warning(
                "Dataset {} has no parent study, skipping local dispatch",
                dataset.uuid,
            )
            continue
        if study.study_type != LOCAL_STUDY_TYPE:
            log.info(
                "Dataset {} belongs to a '{}' study, skipping local dispatch",
                dataset.uuid,
                study.study_type,
            )
            continue
        selected.append(dataset)
    return selected


def main() -> None:
    if not Env.get_bool("EXOME_P14_ENABLE", False):
        return
    log.info("Starting init pipeline cron")
    # get the list of datasets ready to be analysed
    graph = neo4j.get_instance()

    datasets_to_analise = graph.Dataset.nodes.filter(status="UPLOAD COMPLETED").all()

    # only exome datasets are dispatched locally; genome studies go to Omics
    local_datasets = select_local_datasets(datasets_to_analise)

    # get all the dataset uuid
    datasets_uuid = [x.uuid for x in local_datasets]

    if datasets_uuid:
        app = celery.get_instance().celery_app
        # The worker claims each dataset atomically, before any processing.
        for uuid in datasets_uuid:
            app.send_task("launch_exome_p14", args=(uuid,), retry=False)

    log.info("Init pipeline cron completed\n")


if __name__ == "__main__":
    main()
