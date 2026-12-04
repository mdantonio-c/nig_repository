# Mappa essenziale del repository

Il codice NIG vive in [projects/nig](../../projects/nig/).
Per una modifica partire dalla responsabilità, non da una ricerca in tutto il framework.

## API, dati e interfaccia

| Devo capire o modificare… | Punto di ingresso |
| --- | --- |
| Accesso a studi/dataset e percorsi file | [NIGEndpoint](../../projects/nig/backend/endpoints/__init__.py) |
| Studi, schemi e `study_type` | [study.py](../../projects/nig/backend/endpoints/study.py) |
| Dataset e stato di caricamento | [dataset.py](../../projects/nig/backend/endpoints/dataset.py) |
| Upload / download | [files.py](../../projects/nig/backend/endpoints/files.py) / [download.py](../../projects/nig/backend/endpoints/download.py) |
| Entità e relazioni persistenti | [modelli Neo4j](../../projects/nig/backend/models/neo4j.py) |
| Logica riutilizzabile | [services](../../projects/nig/backend/services/) |
| Chiamate HTTP della UI | [DataService](../../projects/nig/frontend/app/services/data.service.ts) |
| Rotte e componenti Angular | [modulo](../../projects/nig/frontend/app/custom.module.ts) / [componenti](../../projects/nig/frontend/app/components/) |

Gli endpoint sono scoperti da RAPyDo; non esiste un registro NIG da aggiornare.
Per i form, leggere prima lo schema Marshmallow dell'endpoint: NgxFormly lo usa
per costruire i controlli dell'interfaccia.

## Elaborazioni: scegliere il percorso giusto

| Percorso | Ingresso e logica |
| --- | --- |
| WES ordinario locale | [dispatcher](../../projects/nig/backend/scripts/init_pipeline.py) → [task](../../projects/nig/backend/tasks/launch_pipeline.py) → [workflow](../../projects/nig/backend/snakemake/Single_Sample.smk) |
| WGS remoto Omics | [dispatcher](../../projects/nig/backend/scripts/init_omics_pipeline.py), [servizi](../../projects/nig/backend/services/omics/) e [task](../../projects/nig/backend/tasks/) |
| Joint ordinario | [servizio](../../projects/nig/backend/services/joint_analysis.py), [task](../../projects/nig/backend/tasks/launch_joint_analysis.py), [configurazione](../../projects/nig/backend/snakemake/joint.yaml) |
| Pianificazione periodica | [cron](../../projects/nig/backend/cron/) |

I nomi FASTQ condivisi sono definiti nel [validatore](../../projects/nig/backend/services/fastq.py).

## Sicurezza e amministrazione

La policy Root/Staff è in [admin_policy.py](../../projects/nig/backend/services/admin_policy.py);
l'integrazione con l'API ereditata è in [admin_users.py](../../projects/nig/backend/endpoints/admin_users.py).
Per modificare ruoli già persistiti usare il flusso controllato di
[precheck](../../projects/nig/backend/scripts/precheck_admin_hierarchy.py) e
[migrazione](../../projects/nig/backend/scripts/migrate_admin_hierarchy.py), non gli handler HTTP.

## Configurazione, file e test

- [Configurazione di progetto](../../projects/nig/project_configuration.yaml): default, ruoli e servizi.
- [Overlay](../../projects/nig/confs/) e [Dockerfile](../../projects/nig/builds/backend/Dockerfile): integrazione runtime e tool genomici.
- [Compose alla radice](../../docker-compose.yml): snapshot generato, qui solo proxy;
  non descrive da solo l'intero ambiente. RAPyDo combina progetto, overlay e default.
- [Volumi host](../../data/): input, output, workspace, grafo e log;
  i mount traducono i percorsi container `/data`, `/resources`, `/snakemake`.
- [Test backend](../../projects/nig/backend/tests/): unitari, integrazione, live e smoke.
  [Test frontend](../../projects/nig/frontend/e2e/): scenari browser.

## Confine da rispettare

[submodules](../../submodules/) contiene framework API, base Angular, CLI, template
e libreria QC: consultarlo per capire i contratti, non modificarlo per una feature NIG.
La [guida alle modifiche](../development/modification-guide.md) collega i task ai test;
le [convenzioni](patterns.md) descrivono i vincoli da preservare.
