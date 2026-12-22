import hashlib
import json
import os
from pathlib import Path

import pytest
from faker import Faker
from nig.endpoints import INPUT_ROOT, OUTPUT_ROOT
from nig.services import result_download
from nig.services.exome_publication import REPORT, artifacts
from nig.tests import test_env
from restapi.connectors import neo4j
from restapi.tests import API_URI, BaseTests, FlaskClient


class TestApp(BaseTests):
    @pytest.mark.skipif(os.getenv("NIG_CUTOVER_WORKER_FIXTURE") != "1", reason="isolated p14 worker fixture")
    @pytest.mark.filterwarnings("ignore:.*coroutine.*deprecated:DeprecationWarning")
    def test_manual_joint_via_private_broker(self, client, faker, test_env, tmp_path, monkeypatch, capsys):
        import shutil
        import subprocess
        import sys

        import yaml
        from celery.contrib.testing.worker import start_worker
        from nig.scripts import init_joint_analysis as command
        from nig.services.joint_analysis import reservation_path
        from nig.snakemake.joint_inputs import imported_samples
        from nig.tasks import launch_joint_analysis as worker
        from restapi.connectors.celery.worker import celery_app as queue

        _, _, _, _, group, _, owner, _, _, study_id, _ = test_env.setup(study=True)
        graph = neo4j.get_instance()
        workflows = tmp_path / "workflows"
        shutil.copytree("/snakemake", workflows)
        config_file = workflows / "joint.yaml"
        config = yaml.safe_load(config_file.read_text())
        root = tmp_path / "ordinary-joint"
        config["exome"].update(workspace=str(root / "db"), genotype_dir=str(root / "genotype"),
                               filtered_dir=str(root / "filtered"), java_heap="-Xmx2g -Xms256m")
        config_file.write_text(yaml.safe_dump(config))
        for module in (command, worker):
            monkeypatch.setattr(module, "SNAKEMAKE_DIR", workflows)
            monkeypatch.setattr(module, "joint_enabled", lambda kind: kind == "exome")
        uuids = []
        for sample in ("JointBrokerA", "JointBrokerB"):
            response = client.post(f"{API_URI}/study/{study_id}/datasets", headers=owner,
                                   json={"name": faker.pystr(), "description": faker.pystr()})
            assert response.status_code == 200
            uuid = self.get_content(response)
            relative = Path(group, study_id, uuid)
            fastq = INPUT_ROOT / relative / f"{sample}_R1.fastq.gz"
            fastq.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile("/tmp/cutover-synthetic.fastq.gz", fastq)
            dataset = graph.Dataset.nodes.get(uuid=uuid)
            dataset.status = "UPLOAD COMPLETED"
            dataset.save()
            uuids.append(uuid)

        with start_worker(queue, pool="solo", perform_ping_check=False, shutdown_timeout=120):
            for uuid in uuids:
                queue.send_task("launch_exome_p14", args=(uuid,)).get(timeout=110)
        args = ["--study-type", "exome", "--dataset", uuids[0], "--dataset", uuids[1]]
        assert "launch_joint_analysis" in queue.tasks
        assert command.main(args) == 0
        assert command.main([*args, "--submit"]) == 0
        receipt = json.loads(capsys.readouterr().out.splitlines()[-1])
        task_id = receipt["submitted_task_id"]
        worker_code = """
import sys
from pathlib import Path
from nig.tasks import launch_joint_analysis as joint
from restapi.connectors import celery as connector
from restapi.connectors.celery.worker import celery_app
joint.SNAKEMAKE_DIR = Path(sys.argv[1])
connector.TESTING = False
celery_app.worker_main(['worker', '--pool=prefork', '--concurrency=1', '-Q', 'celery', '--loglevel=INFO'])
"""
        worker_log = tmp_path / "worker.log"
        with worker_log.open("w") as output:
            process = subprocess.Popen([sys.executable, "-c", worker_code, str(workflows)], stdout=output,
                                       stderr=subprocess.STDOUT, env=dict(os.environ, JOINT_EXOME_ENABLE="1"))
            try:
                queue.AsyncResult(task_id).get(timeout=60)
            except Exception as exc:
                import_log = Path("/data/jobs/joint/exome") / task_id / "genomicsdb-import.log"
                details = import_log.read_text()[-6000:] if import_log.is_file() else worker_log.read_text()[-6000:]
                raise AssertionError(details) from exc
            finally:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        assert graph.JointAnalysisJob.nodes.get(uuid=task_id).status == "COMPLETED"
        assert imported_samples(root / "db" / "callset.json") == {"JointBrokerA", "JointBrokerB"}
        assert not reservation_path(root / "db").exists()
        assert command.main([*args, "--submit"]) == 0
        assert "submitted_task_id" not in capsys.readouterr().out

    @pytest.mark.skipif(os.getenv("NIG_CUTOVER_WORKER_FIXTURE") != "1", reason="isolated p14 worker fixture")
    def test_api_download_worker_p14(self, client, faker, test_env):
        import gzip

        from celery.contrib.testing.worker import start_worker
        from nig.endpoints import INPUT_ROOT
        from restapi.connectors.celery.worker import celery_app as queue

        _, _, _, _, group, _, owner, _, peer, study_id, _ = test_env.setup(study=True)
        r = client.post(
            f"{API_URI}/study/{study_id}/datasets", headers=owner,
            json={"name": faker.pystr(), "description": faker.pystr()},
        )
        assert r.status_code == 200
        uuid = self.get_content(r)
        graph = neo4j.get_instance()
        study = graph.Study.nodes.get(uuid=study_id)
        study.study_type = "exome"
        study.save()
        dataset = graph.Dataset.nodes.get(uuid=uuid)
        dataset.status = "UPLOAD COMPLETED"
        dataset.save()
        relative = Path(group, study_id, uuid)
        fastq = INPUT_ROOT / relative / "SyntheticSE_R1.fastq.gz"
        fastq.parent.mkdir(parents=True, exist_ok=True)
        fastq.write_bytes(Path("/tmp/cutover-synthetic.fastq.gz").read_bytes())
        assert "launch_exome_p14" in queue.tasks
        with start_worker(queue, pool="solo", perform_ping_check=False, shutdown_timeout=120):
            job = queue.send_task("launch_exome_p14", args=(uuid,))
            job.get(timeout=110)
            queue.send_task("launch_exome_p14", args=(uuid,)).get(timeout=15)

        dataset.refresh()
        assert dataset.status == "COMPLETED"
        assert dataset.exome_reference_id == result_download.P14_ID
        jobs = dataset.job.all()
        assert [j.uuid for j in jobs] == [job.id]
        assert dataset.job.relationship(jobs[0]).status == "COMPLETED"
        target = OUTPUT_ROOT / relative / f"ref-{result_download.P14_ID}"
        published = artifacts(target, "SyntheticSE")
        with gzip.open(published["gvcf"], "rt") as stream:
            assert stream.readline().startswith("##fileformat=VCF")
        for kind, requested in (("bam", "bam"), ("gvcf", "g.vcf")):
            response = client.get(f"{API_URI}/dataset/{uuid}/download?file={requested}", headers=peer)
            assert response.status_code == 200
            assert response.data == published[kind].read_bytes()

    def test_api_download_provenance(self, client, faker, test_env, tmp_path, monkeypatch):
        _, _, _, outsider, group, _, owner, _, peer, study_id, _ = test_env.setup(study=True)
        r = client.post(
            f"{API_URI}/study/{study_id}/datasets", headers=owner,
            json={"name": faker.pystr(), "description": faker.pystr()},
        )
        assert r.status_code == 200
        uuid = self.get_content(r)
        graph = neo4j.get_instance()
        dataset = graph.Dataset.nodes.get(uuid=uuid)
        dataset.status = "COMPLETED"
        dataset.save()
        directory = OUTPUT_ROOT / group / study_id / uuid
        legacy = directory / "bwa" / "historical.bam"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_bytes(b"historical")
        url = f"{API_URI}/dataset/{uuid}/download"

        def verify(kind, content):
            query = f"{url}?file={kind}"
            resp = client.get(query, headers=peer)
            assert resp.status_code == 200
            assert resp.data == content
            resp = client.get(f"{query}&get_total_size=true", headers=peer)
            assert resp.status_code == 200
            assert self.get_content(resp) == len(content)
            assert client.get(query, headers=outsider).status_code == 404
            assert client.get(query).status_code == 401

        verify("bam", b"historical")
        p14 = result_download.P14_ID
        monkeypatch.setattr(result_download, "BUNDLE_ROOT", tmp_path)
        manifest = tmp_path / p14 / "manifest.yaml"
        manifest.parent.mkdir()
        manifest.write_bytes(b"synthetic reference manifest")
        ref_dir = directory / f"ref-{p14}"
        paths = artifacts(ref_dir, "fixture")
        for kind, path in paths.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(kind.encode())
        (ref_dir / REPORT).write_text(json.dumps({
            "schema_version": 1, "qc": "PASS", "sample": "fixture", "dataset_id": uuid,
            "reference_id": p14, "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
            "artifact_sha256": {k: hashlib.sha256(p.read_bytes()).hexdigest() for k, p in paths.items()},
            "artifact_size": {k: p.stat().st_size for k, p in paths.items()},
        }))
        verify("bam", b"historical")
        dataset.exome_reference_id = p14
        dataset.save()
        verify("bam", b"bam")
        verify("g.vcf", b"gvcf")
        paths["bai"].unlink()
        assert client.get(f"{url}?file=bam", headers=peer).status_code == 404

        study = dataset.parent_study.single()
        study.study_type = "genome"
        study.save()
        dataset.exome_reference_id = None
        dataset.omics_task_id = faker.uuid4()
        dataset.omics_status = "COMPLETED"
        dataset.save()
        omics_dir = directory / "omics"
        omics_dir.mkdir()
        tracked = []
        try:
            for kind, suffix in result_download.OMICS_SUFFIXES.items():
                path = omics_dir / f"fixture{suffix}"
                path.write_bytes(kind.encode())
                artifact = graph.OmicsArtifact(
                    remote_file_id=faker.uuid4(), name=path.name, size=len(kind), kind=kind,
                    status="DELETED", local_path=str(path),
                ).save()
                tracked.append(artifact)
                artifact.dataset.connect(dataset)
            verify("bam", b"BAM")
            verify("g.vcf", b"GVCF")
            (omics_dir / "fixture.bai").unlink()
            assert client.get(f"{url}?file=bam", headers=peer).status_code == 404
        finally:
            for artifact in tracked:
                artifact.delete()

    def test_api_download(self, client: FlaskClient, faker: Faker, test_env) -> None:
        # setup the test env
        (
            admin_headers,
            uuid_group_A,
            user_A1_uuid,
            user_A1_headers,
            uuid_group_B,
            user_B1_uuid,
            user_B1_headers,
            user_B2_uuid,
            user_B2_headers,
            study1_uuid,
            study2_uuid,
        ) = test_env.setup(study=True)

        # create a new dataset
        dataset1 = {"name": faker.pystr(), "description": faker.pystr()}
        r = client.post(
            f"{API_URI}/study/{study1_uuid}/datasets",
            headers=user_B1_headers,
            json=dataset1,
        )
        assert r.status_code == 200
        dataset1_uuid = self.get_content(r)
        assert isinstance(dataset1_uuid, str)

        # test a download from a dataset of another group
        r = client.get(
            f"{API_URI}/dataset/{dataset1_uuid}/download?file=bam",
            headers=user_A1_headers,
        )
        assert r.status_code == 404
        not_authorized_message = self.get_content(r)

        # test a download as an admin
        r = client.get(
            f"{API_URI}/dataset/{dataset1_uuid}/download?file=bam",
            headers=admin_headers,
        )
        assert r.status_code == 404
        assert self.get_content(r) == not_authorized_message

        # test a download of a file with a random extension
        r = client.get(
            f"{API_URI}/dataset/{dataset1_uuid}/download?file={faker.pystr()}",
            headers=user_B1_headers,
        )
        assert r.status_code == 400

        # test a download from a dataset not analyzed
        r = client.get(
            f"{API_URI}/dataset/{dataset1_uuid}/download?file=bam",
            headers=user_B1_headers,
        )
        assert r.status_code == 404
        uncompleted_message = self.get_content(r)
        assert uncompleted_message != not_authorized_message

        # change dataset status
        graph = neo4j.get_instance()
        dataset = graph.Dataset.nodes.get_or_none(uuid=dataset1_uuid)
        dataset.status = "COMPLETED"
        dataset.save()

        # test a download if output dir does not exists
        r = client.get(
            f"{API_URI}/dataset/{dataset1_uuid}/download?file=bam",
            headers=user_B1_headers,
        )
        assert r.status_code == 404
        dir_not_found_message = self.get_content(r)
        assert dir_not_found_message != uncompleted_message

        # create the output dir
        bam_output_path = OUTPUT_ROOT.joinpath(
            uuid_group_B, study1_uuid, dataset1_uuid, "bwa"
        )
        bam_output_path.mkdir(parents=True)
        assert bam_output_path.is_dir()

        gvcf_output_path = OUTPUT_ROOT.joinpath(
            uuid_group_B, study1_uuid, dataset1_uuid, "gatk_gvcf"
        )
        gvcf_output_path.mkdir(parents=True)
        assert gvcf_output_path.is_dir()

        # create the file
        bam_content = "I am a .bam file"
        bam_filepath = Path(bam_output_path, faker.pystr()).with_suffix(".bam")
        with open(bam_filepath, "w") as f:
            f.write(bam_content)

        # test a download for a file that not exists
        r = client.get(
            f"{API_URI}/dataset/{dataset1_uuid}/download?file=g.vcf",
            headers=user_B1_headers,
        )
        assert r.status_code == 404
        file_not_found_message = self.get_content(r)
        assert file_not_found_message != dir_not_found_message

        # create a second file (to test later if the downloaded file is the requested one)
        gvcf_content = "I am a .g.vcf file"
        filepath = Path(gvcf_output_path, faker.pystr()).with_suffix(".g.vcf")
        with open(filepath, "w") as f:
            f.write(gvcf_content)

        # an other member of the group downloads a file
        r = client.get(
            f"{API_URI}/dataset/{dataset1_uuid}/download?file=bam",
            headers=user_B2_headers,
        )
        assert r.status_code == 200

        # check the downloaded file is the correct one
        download_content = r.data
        assert download_content.decode("utf-8") == bam_content  # test get size
        r = client.get(
            f"{API_URI}/dataset/{dataset1_uuid}/download?file=bam&get_total_size=true",
            headers=user_B2_headers,
        )
        assert r.status_code == 200
        total_file_size = self.get_content(r)
        assert bam_filepath.stat().st_size == total_file_size
