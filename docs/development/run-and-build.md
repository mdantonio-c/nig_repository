# Avvio e gestione dell'ambiente

## 1. Primo avvio locale

Servono Git, Docker con Compose v2 e il controller RAPyDo **2.4**.
Il workflow CI usa Python 3.10 per il controller; il backend nel container usa
Python 3.9. Non installare le dipendenze backend nel Python host per avviare NIG.

Da un clone pulito, sul branch che si intende verificare:

```bash
pip install 'git+https://github.com/rapydo/do.git@2.4'
rapydo install
rapydo init
rapydo pull
rapydo build
rapydo start
```

`rapydo install` prepara anche i componenti condivisi. Non cambiare branch o
aggiornare submodule in un checkout condiviso senza coordinamento.
Proteggere la configurazione locale e le credenziali; non copiarle in ticket.

In modalità development avviare anche l'API:

```bash
rapydo shell backend "restapi launch"
```

Aprire l'URL configurato; il profilo locale standard usa `http://localhost`.
Il nome di una VM “dev” non prova che `APP_MODE` sia development.
Lo schema API è esposto in `/api/specs`, non è una Swagger UI.

## 2. Configurazione e dati

I default sono in [project_configuration.yaml](../../projects/nig/project_configuration.yaml).
Le personalizzazioni host vanno nella configurazione protetta prevista da RAPyDo,
non nella configurazione generata da correggere a mano. Non pubblicare un dump
completo dell'ambiente: può contenere segreti.

| Container | Host, relativo alla root |
|---|---|
| `/code/nig` | `projects/nig/backend` |
| `/snakemake` | `projects/nig/backend/snakemake` |
| `/data/input`, `/data/output`, `/data/jobs` | `data/data/input`, `data/data/output`, `data/data/jobs` |
| `/resources` | `data/resources` |
| `/logs` | `data/logs` |

Il primo avvio carica GeoData da `/data/resources_for_db_setup/geodata.tsv`.
HPO richiede un caricamento separato: lo script è
[init_hpo.sh](../../projects/nig/backend/scripts/init_hpo.sh).
I reference genomici **non** sono inclusi nel repository o scaricati all'avvio.

## 3. Comandi quotidiani

```bash
rapydo status
rapydo logs
rapydo shell backend
rapydo shell celery
```

Usare l'utente applicativo per le verifiche nel container: processi eseguiti come
root possono creare log non scrivibili dall'applicazione.
Con i mount sorgenti attivi, una modifica Python non richiede necessariamente
una nuova immagine, ma il worker deve ricaricare il codice. Modifiche al
Dockerfile o alle dipendenze richiedono build. Su un ambiente condiviso prima
di ricreare servizi occorre sospendere i producer e verificare task/coda drenati;
non interrompere una pipeline in corso.

## 4. Test, CI e rilascio

- [Guida test](testing.md): unitari offline, smoke genomico e suite con servizi.
- Le definizioni CI sono in [.github/workflows](../../.github/workflows):
  backend, frontend e Cypress. Non costituiscono CD o prova di un run riuscito.
- Il remoto canonico è GitLab. Le definizioni GitHub derivano dal mirror CI;
  [.gitlab-ci.yml](../../.gitlab-ci.yml) contiene solo il deploy **dev**
  (Docker Compose, runner con tag `nig-dev`, branch `dev` e `CI_CD_branch`); main/prod (Swarm)
  non è ancora automatizzato. Verificare i risultati effettivi prima di usarli
  come criterio di rilascio.
- Il job dev, alla prima esecuzione, installa RAPyDo (`RAPYDO_VERSION`, versione
  del controller, non un branch di nig) in un venv dell'utente del runner, clona
  il branch della pipeline nel checkout persistente ed esegue `rapydo init`
  una sola volta (marker `.git/nig-init-done`): `init` genera `.projectrc` con
  credenziali casuali, a meno che la variabile CI/CD di tipo file
  `NIG_PROJECTRC` ne fornisca uno; `NIG_HOSTNAME` imposta l'hostname. Non va
  ripetuto: rigenererebbe password già usate dai database. HPO
  (e in modalità development `restapi launch`, che il job riavvia in modo
  detached solo se non è in esecuzione) va caricato a parte. Nelle esecuzioni
  successive il job aggiorna il checkout in
  fast-forward ed esegue `rapydo start`; non usa `init --force`,
  `--destroy` né `docker compose down`. L'immagine `nig/backend` non viene
  scaricata né costruita: se manca in Docker, il job la carica con
  `docker load` da `NIG_IMAGE_DIR/NIG_IMAGE_TAR` sulla VM (default
  `/home/shared/nig-image.Jl6XFBsj/nig-backend-2.4.tar.gz`), dopo aver
  verificato `SHA256SUMS`. Percorso del checkout: variabile CI
  `NIG_DEV_DIR` (default `$HOME/nig-repository` dell'utente del runner).
- Un nuovo deploy **non** si riduce a ripetere il primo avvio: servono revisione
  target, personalizzazioni salvate, backup e migrazioni approvate. Vedere
  [vincoli di rilascio](../security/open-questions.md).

[Indice](../README.md)