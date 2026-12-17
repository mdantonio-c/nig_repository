# Test: quale eseguire

| Tipo | Cosa verifica | Isolamento richiesto |
|---|---|---|
| `tests/unit` | Logica, schema, planner, guardie e casi di errore con fake | Container effimero, senza rete/DB |
| `tests/smoke` | Pipeline genomica sintetica reale, opt-in | Container effimero con tool e QC |
| `tests/integration` | API Flask, Neo4j e servizi | Stack di test dedicato |
| `tests/live` | Contratto Omics e vero E2E remoto | Account/dati autorizzati; può caricare, eseguire e cancellare |

I percorsi sono relativi a
[projects/nig/backend](../../projects/nig/backend/tests).
Un test unitario passato non certifica pipeline su dati reali, UI o produzione.

## 1. Unitari: controllo rapido consigliato

Dalla root del repository, con l'immagine `nig/backend:2.4` già disponibile:

```bash
docker run --rm --network none -u root --entrypoint bash \
  -v "$PWD/projects/nig/backend:/code/nig:ro" \
  -v "$PWD/projects/nig/project_configuration.yaml:/code/project_configuration.yaml:ro" \
  -v "$PWD/projects/nig/confs:/code/confs:ro" \
  -w /code nig/backend:2.4 \
  -c 'PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/opt/miniconda3/bin python3 -m pytest -p no:cacheprovider -q nig/tests/unit'
```

Non monta i dati dell'applicazione. Per una verifica mirata sostituire l'ultimo
percorso con il file di test interessato. Root qui riguarda soltanto il container
effimero: non usare root per prove che scrivono nei log di un servizio live.

## 2. Smoke: tool genomici reali, dati sintetici

Gli [smoke test](../../projects/nig/backend/tests/smoke/) eseguono tool reali
su fixture ridotte, in un container effimero. Scegliere il test pertinente e
leggere la sua docstring per flag opt-in, mount e dipendenze richiesti.
Non usare input o output operativi. Un risultato positivo verifica il flusso
tecnico, non la concordanza biologica né tempi e memoria su dati reali.

## 3. API e regressione RAPyDo: solo stack sacrificabile

**Non eseguire `--destroy`, `forced-clean` o inizializzazioni forzate sullo stack
condiviso dev/prod.** Il runner RAPyDo può eliminare e ricreare dati.
Preparare uno stack di test separato, con questi valori già all'avvio:
`AUTH_LOGIN_BAN_TIME=10`, `SMTP_HOST=mock.mail.service`, `SMTP_PORT=0`,
`SMTP_ADMIN=mock@nomail.org`, `SMTP_NOREPLY=mock@nomail.org`.
Le mail vengono simulate. Senza il ban ridotto, i test di login possono bloccare
l'admin per 12 ore e provocare errori a cascata.

Con lo stack di test pronto, dalla root:

```bash
SYS_PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/opt/miniconda3/bin
rapydo shell backend "sh -c 'PATH=$SYS_PATH bash nig/scripts/init_hpo.sh'"
rapydo shell backend "sh -c 'PATH=$SYS_PATH restapi tests --wait --destroy --folder custom/integration'"
```

`--folder custom` seleziona i test NIG; senza `--folder` si aggiungono quelli del
framework. I test RAPyDo ereditati possono assumere il vecchio contratto admin:
analizzare il singolo errore, non cambiare la policy Root/Staff per farli passare.
Per nuovi test API usare le fixture di teardown esistenti, con cleanup anche
su eccezione; non affidarsi a rimozioni dopo l'ultima assert.

## 4. Live e prove end-to-end

I [test live](../../projects/nig/backend/tests/live) richiedono `OMICS_TEST_*`;
l'E2E richiede anche `OMICS_TEST_E2E=1` e `OMICS_TEST_FASTQ_DIR`. Leggere le
docstring prima di abilitarli: non sono semplici healthcheck. Non passare segreti
in comandi salvati, chat o report. Usare configurazione runtime protetta.

Per validare una pipeline su dati reali usare reference verificati, dati
autorizzati e una sandbox separata. Definire prima criteri di accettazione,
limiti di risorse e cleanup; coordinare le esecuzioni per evitare interferenze.

## 5. Frontend

Con il servizio frontend del profilo development avviato:

```bash
rapydo shell frontend "yarn install"
rapydo shell frontend "reload-types"
rapydo shell frontend "yarn run test:single"
```

È la sequenza Karma del [workflow frontend](../../.github/workflows/github_actions-frontend.yml).
Per Cypress seguire il [workflow dedicato](../../.github/workflows/github_actions-cypress.yml)
in uno stack di test completo; non eseguirlo contro dati operativi.

## Interpretare i risultati

Registrare commit, ambiente, suite eseguita, esito e warning nel rapporto di
verifica della modifica. Conteggi di suite o revisioni diverse non sono
confrontabili. Test presenti nel repository o comandi definiti in CI non
dimostrano che siano stati eseguiti né che il deployment sia validato.

Il PATH ordinario resta Conda-first per la pipeline. Usare system-first solo
per runner RAPyDo, HPO e comandi Python amministrativi; non sovrascrivere
`PYTHONPATH` o il PATH globale per correggere un singolo test.

[Avvio](run-and-build.md) · [Indice](../README.md)