# NIG — Guida al progetto

NIG gestisce studi, dataset FASTQ e metadati clinici. Gli esomi sono analizzati
localmente con Snakemake/GATK; i genomi tramite Omics/Parabricks.

## Da dove iniziare

| Devo… | Leggere |
|---|---|
| Capire componenti e responsabilità | [Architettura](architecture/overview.md) |
| Trovare il codice | [Mappa del repository](architecture/structure.md) |
| Avviare l'ambiente e usare i container | [Avvio e gestione](development/run-and-build.md) |
| Scegliere ed eseguire i test | [Test](development/testing.md) |
| Modificare API, form o pipeline | [Guida alle modifiche](development/modification-guide.md) e [convenzioni](architecture/patterns.md) |
| Seguire un dataset o diagnosticare un errore | [Workflow](workflows/workflows.md) |
| Preparare un intervento o un rilascio | [Sicurezza e vincoli operativi](security/open-questions.md) |

## Ambito delle guide

Questa documentazione spiega architettura, uso, test e manutenzione del progetto.
Non è un diario di sviluppo né una certificazione dell'ambiente installato:
configurazioni, reference, risorse e migrazioni dati vanno verificati nel target.

Queste guide contengono istruzioni riusabili, non inventari o rapporti riservati.
Piani, evidenze sperimentali e runbook di migrazione sono mantenuti separatamente
dal referente. Non commettere segreti, dump, report identificativi o artefatti di
rollback. L'assenza di tali materiali da un clone non autorizza a saltare i gate.