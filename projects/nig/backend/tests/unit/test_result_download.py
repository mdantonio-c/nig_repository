import hashlib
import json
from types import SimpleNamespace

import pytest

from nig.services import result_download as results
from nig.services.exome_publication import REPORT, artifacts


@pytest.fixture
def layout(tmp_path, monkeypatch):
    dataset = SimpleNamespace(
        uuid="dataset", exome_reference_id=None, omics_task_id=None, omics_status=None
    )
    directory = tmp_path / dataset.uuid
    legacy = directory / "bwa" / "legacy.bam"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"legacy")
    monkeypatch.setattr(results, "BUNDLE_ROOT", tmp_path)
    bundle = tmp_path / results.P14_ID
    bundle.mkdir()
    manifest = b"test manifest"
    (bundle / "manifest.yaml").write_bytes(manifest)
    target = directory / f"ref-{results.P14_ID}"
    paths = artifacts(target, "sample")
    for path in paths.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"new")
    report = dict(
        schema_version=1, qc="PASS", dataset_id=dataset.uuid,
        reference_id=results.P14_ID, manifest_sha256=hashlib.sha256(manifest).hexdigest(),
        sample="sample", artifact_sha256={k: hashlib.sha256(b"new").hexdigest() for k in paths},
        artifact_size={k: 3 for k in paths},
    )
    (target / REPORT).write_text(json.dumps(report))
    return dataset, directory, legacy, paths


def test_admin_copy_does_not_switch_historical_result(layout):
    dataset, directory, legacy, _ = layout
    assert results.select_result(dataset, "exome", directory, "bam") == legacy


def test_p14_selects_published_bam_and_gvcf(layout):
    dataset, directory, _, paths = layout
    dataset.exome_reference_id = results.P14_ID
    assert results.select_result(dataset, "exome", directory, "bam") == paths["bam"]
    assert results.select_result(dataset, "exome", directory, "g.vcf") == paths["gvcf"]


def test_p14_truncated_index_does_not_fall_back(layout):
    dataset, directory, _, paths = layout
    dataset.exome_reference_id = results.P14_ID
    paths["bai"].write_bytes(b"x")
    with pytest.raises(ValueError):
        results.select_result(dataset, "exome", directory, "bam")


def test_unknown_reference_does_not_fall_back(layout):
    dataset, directory, _, _ = layout
    dataset.exome_reference_id = "unknown"
    with pytest.raises(ValueError):
        results.select_result(dataset, "exome", directory, "bam")


def test_omics_selects_tracked_artifact_and_rejects_symlink(layout):
    dataset, directory, legacy, _ = layout
    dataset.omics_task_id = "task"
    dataset.omics_status = "COMPLETED"
    target = directory / "omics"
    target.mkdir()
    tracked = []
    for kind, suffix in results.OMICS_SUFFIXES.items():
        path = target / f"sample{suffix}"
        path.write_bytes(b"new")
        tracked.append(SimpleNamespace(
            kind=kind, status="DELETED", local_path=str(path), name=path.name, size=3
        ))
    dataset.omics_artifacts = SimpleNamespace(all=lambda: tracked)
    bam = target / "sample.bam"
    assert results.select_result(dataset, "genome", directory, "bam") == bam
    bam.unlink()
    bam.symlink_to(legacy)
    with pytest.raises(ValueError):
        results.select_result(dataset, "genome", directory, "bam")