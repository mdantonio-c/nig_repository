# Modificare NIG: dove intervenire e cosa verificare

## Prima di modificare

1. Identificare il contratto da cambiare: API, schema, permessi, UI o analisi.
2. Leggere il punto di ingresso e uno o due esempi vicini; seguire le
   [convenzioni](../architecture/patterns.md), senza refactor trasversali.
3. Riusare i [servizi esistenti](../../projects/nig/backend/services/) e gli helper
   di accesso/percorsi di [NIGEndpoint](../../projects/nig/backend/endpoints/__init__.py).
4. Limitare le modifiche applicative al codice NIG; non scrivere nei submodule.
   Neo4j resta la fonte di verità per entità e relazioni.

## Task → file di ingresso → verifiche

| Modifica | Da dove partire | Verifica minima pertinente |
| --- | --- | --- |
| Endpoint o campo di form | [study.py](../../projects/nig/backend/endpoints/study.py): schema, decoratori e accesso | [API studi](../../projects/nig/backend/tests/integration/test_api_study.py): input valido/non valido, output e permessi |
| Campo persistente | [modelli Neo4j](../../projects/nig/backend/models/neo4j.py), poi schema dell'endpoint | API, compatibilità dei dati esistenti ed eventuale migrazione esplicita |
| Componente o chiamata UI | [DataService](../../projects/nig/frontend/app/services/data.service.ts), [modulo](../../projects/nig/frontend/app/custom.module.ts), [componenti](../../projects/nig/frontend/app/components/) | Karma, build e flusso browser interessato; permessi e gestione errori |
| Nome FASTQ o upload | [validatore condiviso](../../projects/nig/backend/services/fastq.py), [files.py](../../projects/nig/backend/endpoints/files.py) | [API file](../../projects/nig/backend/tests/integration/test_api_file.py) e test dei dispatcher; nomi errati e coppie incoerenti |
| WES ordinario | [dispatcher](../../projects/nig/backend/scripts/init_pipeline.py), [task](../../projects/nig/backend/tasks/launch_pipeline.py), [config](../../projects/nig/backend/snakemake/config.yaml) | [selezione locale](../../projects/nig/backend/tests/unit/test_init_pipeline_dispatcher.py), dry-run con risorse esplicite, QC |
| WGS remoto | [dispatcher Omics](../../projects/nig/backend/scripts/init_omics_pipeline.py), [servizi Omics](../../projects/nig/backend/services/omics/) | Unitari di dispatch/stato/fetch; live solo con opt-in e ambiente autorizzato |
| Joint | [servizio](../../projects/nig/backend/services/joint_analysis.py), [task](../../projects/nig/backend/tasks/launch_joint_analysis.py), [config](../../projects/nig/backend/snakemake/joint.yaml) | [separazione coorti](../../projects/nig/backend/tests/unit/test_joint_analysis_separation.py), [task](../../projects/nig/backend/tests/unit/test_launch_joint_analysis.py), manifest e riferimenti |
| Root/Staff | [policy](../../projects/nig/backend/services/admin_policy.py), [override API](../../projects/nig/backend/endpoints/admin_users.py) | [unitari policy](../../projects/nig/backend/tests/unit/test_admin_policy.py), [API/OpenAPI](../../projects/nig/backend/tests/integration/test_api_admin_hierarchy.py), [script](../../projects/nig/backend/tests/unit/test_admin_hierarchy_scripts.py) |

## Vincoli da non riaprire implicitamente

- `study_type` è già implementato: creazione obbligatoria `exome`/`genome`, output
  esposto, PUT ordinario limitato a nome/descrizione. Per lo storico usare
  [migrate_study_type.py](../../projects/nig/backend/scripts/migrate_study_type.py).
- WES gira localmente; WGS va a Omics. Non aggiungere un workflow genome al
  dispatcher esoma. I default versionati `OMICS_ENABLE=0` e `JOINT_GENOME_ENABLE=0`
  non descrivono gli override effettivi di un ambiente dev o di produzione.
- Il Joint deve rifiutare coorti miste, tipi sconosciuti e riferimenti incompatibili.
  Un dry-run non dimostra che un'analisi reale sia conclusa correttamente.
- Un cambio di reference richiede verifica di compatibilità, output separati e
  validazione dei consumer; non basta sostituire il FASTA nella configurazione.
- Gli override Root/Staff e reset dipendono dal loader RAPyDo 2.4: preservare
  `catch_exceptions`, unicità delle rotte e contratto OpenAPI.

## Scegliere il livello di test

| Livello | Quando usarlo | Limite |
| --- | --- | --- |
| [Unit](../../projects/nig/backend/tests/unit/) | Policy, selezione input, stato e failure path con finti servizi | Non prova API o infrastruttura reale |
| [Integrazione](../../projects/nig/backend/tests/integration/) | Flask, autorizzazioni, serializzazione, Neo4j e filesystem | Richiede ambiente RAPyDo isolato e cleanup |
| [Live](../../projects/nig/backend/tests/live/) | Contratto con Omics reale | Opt-in, credenziali e risorse autorizzate |
| [Smoke](../../projects/nig/backend/tests/smoke/) | Tool genomici e output sintetici reali | Non sostituisce una validazione biologica completa |

Per preparazione seguire [avvio e build](run-and-build.md); per i comandi e
l'isolamento richiesto vedere [test](testing.md).
Test RAPyDo e caricamento HPO richiedono `PATH` system-first; il runtime genomico
mantiene invece Conda-first. Non eseguire cleanup distruttivo su ambienti condivisi.
Il [task di test](../../projects/nig/backend/tasks/test_task.py) serve al framework,
non alla pipeline: se versionato, non farlo ricreare dalla CI.

## Prima della consegna

- Verificare anche input errati, accesso negato, retry e assenza di effetti collaterali.
- Se cambia un task lungo, conservare il [contratto ACK](../../projects/nig/backend/tests/unit/test_long_task_ack.py).
- Dichiarare quali verifiche sono state davvero eseguite e quali restano da fare;
  non equiparare test locali, pipeline CI e validazione del deployment.
