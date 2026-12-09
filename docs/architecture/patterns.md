# Convenzioni da preservare

## API e form: partire dallo schema

- Estendere `NIGEndpoint`: RAPyDo scopre le classi automaticamente.
- Usare `auth.require`, `use_kwargs` e `marshal_with` per autenticazione,
  validazione e serializzazione; seguire [study.py](../../projects/nig/backend/endpoints/study.py).
- Autenticare non basta: riusare i controlli di accesso a studio/dataset di
  [NIGEndpoint](../../projects/nig/backend/endpoints/__init__.py).
- Cambiare prima gli schemi Marshmallow: `OneOf` genera scelte e i metadati
  autocomplete alimentano NgxFormly. Aggiungere logica Angular solo se necessaria.
- Tenere le chiamate applicative in [DataService](../../projects/nig/frontend/app/services/data.service.ts)
  usando `ApiService`; collegare le rotte nel [modulo](../../projects/nig/frontend/app/custom.module.ts).

## Dati, percorsi e helper

[Neo4j](../../projects/nig/backend/models/neo4j.py) è la fonte di verità delle entità
e relazioni: non aggiungere una persistenza parallela per il dominio.
Riusare `DATA_PATH`, `INPUT_ROOT`, `OUTPUT_ROOT` e gli helper di percorso esistenti.

- `study_type` è obbligatorio alla creazione e non esposto dal PUT ordinario;
  i dati storici si classificano con la [migrazione dedicata](../../projects/nig/backend/scripts/migrate_study_type.py).
- Upload e dispatch locale riusano [parse_fastq_filename](../../projects/nig/backend/services/fastq.py):
  un R1 oppure una coppia R1/R2 dello stesso campione, non regex aggiunte nei consumer.
- Il [Joint](../../projects/nig/backend/services/joint_analysis.py) richiede coorti omogenee,
  manifest gVCF espliciti e identità del riferimento; non dedurla dai file vicini.

## Celery: ACK e retry sono scelte esplicite

Quattro task lunghi dichiarano `idempotent=False`:
[launch_pipeline](../../projects/nig/backend/tasks/launch_pipeline.py),
[launch_joint_analysis](../../projects/nig/backend/tasks/launch_joint_analysis.py),
[omics_run_batch](../../projects/nig/backend/tasks/omics_run_batch.py) e
[omics_fetch_results](../../projects/nig/backend/tasks/omics_fetch_results.py).
In RAPyDo questo implica ACK anticipato (`acks_late=False`), evitando la riconsegna
Redis per scadenza della visibilità durante lavori lunghi.

Non garantisce esecuzione unica, lock distribuito o recupero dopo la morte del worker.
Non uniformare i decoratori: polling, cleanup e task di test mantengono ACK tardivo;
valutare separatamente retry, stato persistito e possibilità di riesecuzione.
Il [test ACK](../../projects/nig/backend/tests/unit/test_long_task_ack.py) protegge questa distinzione.

## Root/Staff e override del framework

La [policy amministrativa](../../projects/nig/backend/services/admin_policy.py) centralizza
permessi e invarianti: Root combina identità configurata e ruolo `admin_root`,
non il solo ruolo. L'API non ripara il grafo: serve la migrazione controllata.

[AdminUsers](../../projects/nig/backend/endpoints/admin_users.py) e
[reset password](../../projects/nig/backend/endpoints/reset_password.py) sostituiscono
metodi della classe core già caricata, con `catch_exceptions` esplicito.
È un'eccezione sensibile all'ordine di caricamento di RAPyDo 2.4:
**non registrare una seconda classe sullo stesso metodo/percorso**.
Proteggere con test di autorizzazione, unicità rotte e OpenAPI.

## Errori, verifiche e isolamento

Usare eccezioni `restapi.exceptions` e logging `restapi.utilities.logs.log`, come
negli endpoint vicini; non esporre segreti nei log o negli eventi di audit.
Separare [unitari](../../projects/nig/backend/tests/unit/) da
[integrazione](../../projects/nig/backend/tests/integration/), live remoti e smoke con tool reali.

Per scegliere i controlli prima di una modifica, vedere la [guida pratica](../development/modification-guide.md).
