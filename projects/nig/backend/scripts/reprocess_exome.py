"""Run an explicit administrative exome reanalysis or create an exome p14 Joint."""

import argparse
from pathlib import Path
from typing import Any
from uuid import UUID

from nig.endpoints import INPUT_ROOT, OUTPUT_ROOT
from nig.services.exome_reanalysis import dataset_relative, reprocess, run_joint
from nig.services.exome_reference import LEGACY_ID, P14_ID, WORKFLOWS, load_exome_reference
from restapi.connectors import neo4j


def resolve_dataset(graph: Any, identifier: str) -> Path:
    dataset = graph.Dataset.nodes.get_or_none(uuid=str(UUID(identifier)))
    if dataset is None or dataset.status not in {"COMPLETED", "ERROR"}:
        raise ValueError("Expected an existing terminal dataset")
    study = dataset.parent_study.single()
    owner = dataset.ownership.single()
    group = owner.belongs_to.single() if owner else None
    if study is None or study.study_type != "exome" or group is None:
        raise ValueError("Expected an exome dataset with a study and group")
    return dataset_relative(group.uuid, study.uuid, dataset.uuid)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("sample", "joint"))
    parser.add_argument("--reference-id", required=True, choices=(LEGACY_ID, P14_ID))
    parser.add_argument("--dataset", action="append", required=True)
    parser.add_argument("--cores", type=int, default=2)
    parser.add_argument("--dry-run", action="store_true", help="Print the sample DAG without publishing")
    args = parser.parse_args()
    if args.cores < 1:
        parser.error("--cores must be positive")
    if args.action == "sample" and len(args.dataset) != 1:
        parser.error("sample requires exactly one dataset")
    if args.action == "joint" and (args.dry_run or len(args.dataset) < 2):
        parser.error("joint requires at least two datasets and does not support --dry-run")
    if args.reference_id == LEGACY_ID and not args.dry_run:
        parser.error("legacy is available here for sample dry-run only")
    reference = load_exome_reference(args.reference_id)
    graph = neo4j.get_instance()
    datasets = [resolve_dataset(graph, identifier) for identifier in args.dataset]
    if args.action == "sample":
        print(reprocess(reference, datasets[0], INPUT_ROOT, OUTPUT_ROOT, WORKFLOWS, args.cores, args.dry_run))
    else:
        run_joint(reference, datasets, OUTPUT_ROOT, WORKFLOWS, args.cores)
        print("COMPLETED")


if __name__ == "__main__":
    main()