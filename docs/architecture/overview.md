# NIG: architettura in breve

NIG gestisce studi genomici, dataset FASTQ, fenotipi, metadati tecnici e risultati
di analisi. Il ricercatore crea uno studio, carica i campioni e consulta gli output;
le elaborazioni lunghe avvengono fuori dalle richieste HTTP.

## Stack e responsabilità

| Livello | Tecnologia e funzione |
| --- | --- |
| Applicazione | RAPyDo 2.4: integra servizi, configurazione e ciclo di vita |
| API | Python 3.9, Flask, Marshmallow: validazione e logica NIG |
| Interfaccia | Angular 14, Bootstrap, NgxFormly: pagine e form da schema |
| Dati | Neo4j e Neomodel: fonte di verità per entità e relazioni |
| Lavori asincroni | Celery con Redis: accodamento ed esecuzione |
| WES locale | Snakemake 6.4.0, BWA, GATK4, samtools e controlli QC |
| WGS remoto | Omics/Parabricks: invio, monitoraggio e recupero verificato |

Fonti: [configurazione di progetto](../../projects/nig/project_configuration.yaml),
[modelli Neo4j](../../projects/nig/backend/models/neo4j.py),
[immagine backend](../../projects/nig/builds/backend/Dockerfile).

## Due percorsi di analisi distinti

- **Esoma (WES)**: il [dispatcher locale](../../projects/nig/backend/scripts/init_pipeline.py)
  seleziona solo studi `exome`; il [task Celery](../../projects/nig/backend/tasks/launch_pipeline.py)
  esegue Snakemake nel worker con i riferimenti configurati per la pipeline.
- **Genoma (WGS)**: il [dispatcher Omics](../../projects/nig/backend/scripts/init_omics_pipeline.py)
  seleziona studi `genome`; i [servizi Omics](../../projects/nig/backend/services/omics/)
  coordinano l'elaborazione remota. Non passa dalla pipeline WES locale.
- **Joint**: [selezione e configurazione](../../projects/nig/backend/services/joint_analysis.py)
  impongono coorti omogenee per tipo, manifest espliciti e controlli sul riferimento.

`Study.study_type` **esiste già**: è obbligatorio alla creazione (`exome`/`genome`),
restituito dall'API e non modificabile dal normale PUT dello
[studio](../../projects/nig/backend/endpoints/study.py).
I default versionati sono `OMICS_ENABLE=0` e `JOINT_GENOME_ENABLE=0`:
l'abilitazione in un ambiente dev non dimostra l'abilitazione in produzione.

## Persistenza e confine del framework

Neo4j conserva entità, relazioni e stato dei lavori; i file risiedono nei volumi
di input, output e workspace. Grafo e filesystem vanno considerati insieme:
un dump Neo4j da solo non comprende FASTQ e risultati.

NIG non è un'app Flask/Angular autonoma. RAPyDo fornisce autenticazione, ruoli,
scoperta endpoint, OpenAPI, primitive upload/download, SMTP, integrazione Celery,
proxy e infrastruttura di test. Il codice applicativo usa questi contratti;
le dipendenze in [submodules](../../submodules/) non sono il normale punto di modifica.

## Prossimi passi

- [Mappa del codice](structure.md): trovare il punto di ingresso.
- [Convenzioni](patterns.md): preservare i contratti applicativi.
- [Guida alle modifiche](../development/modification-guide.md): scegliere file e verifiche.
- [Avvio e build](../development/run-and-build.md): preparare l'ambiente.
