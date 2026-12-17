# Workflow e diagnosi

## 1. Dallo studio ai file

1. Creare uno studio con `study_type`: **exome** o **genome**.
2. Creare il dataset nello studio e caricare i FASTQ tramite l'API/UI.
3. I nomi ammessi sono `Sample_R1.fastq.gz` e, per paired-end,
   `Sample_R2.fastq.gz`; stesso nome campione per entrambi i mate.
4. Confermare il caricamento prima del dispatch. La sola presenza del file non
   equivale a dataset pronto o analisi completata.

Input: `/data/input/{group}/{study}/{dataset}/`.
Il caricamento a chunk valida dimensione e contenuto; i file finali sono `0440`.
Sorgenti: [studio](../../projects/nig/backend/endpoints/study.py),
[dataset](../../projects/nig/backend/endpoints/dataset.py),
[upload](../../projects/nig/backend/endpoints/files.py).

## 2. Esomi: pipeline ordinaria locale

[init_pipeline.py](../../projects/nig/backend/scripts/init_pipeline.py) seleziona
gli esomi pronti e accoda
[launch_pipeline](../../projects/nig/backend/tasks/launch_pipeline.py).

`UPLOAD COMPLETED → QUEUED → RUNNING → COMPLETED / ERROR`

Il task crea un `Job` e `/data/jobs/{task_id}`, prepara `fastq.csv`, esegue
[Single_Sample.smk](../../projects/nig/backend/snakemake/Single_Sample.smk) e i QC.
Passi: FastQC → conversione Q33 → BWA → rimozione duplicati/ordinamento → BQSR →
HaplotypeCaller. Output sotto `/data/output/{group}/{study}/{dataset}/`:
BAM/BAI in `bwa`, gVCF/TBI in `gatk_gvcf`.

I reference e le risorse sono definiti nella configurazione della pipeline.
Un cambio di reference richiede una procedura di migrazione e validazione dedicata.

## 3. Genomi: Omics

`init_omics_pipeline` pianifica e reclama i dataset → `omics_run_batch` carica e
invia → `omics_poll_tasks` controlla → `omics_fetch_results` scarica e verifica.
Le entità `OmicsBatch` e `OmicsArtifact` conservano batch, checkpoint e artefatti.

| Configurazione | Default | Uso |
|---|---|---|
| `OMICS_ENABLE` | `0` | Abilita il ramo remoto; richiede endpoint e account configurati |
| `JOINT_GENOME_ENABLE` | `0` | Abilita separatamente la Joint genome |
| `OMICS_MAX_FASTQ_BYTES` | `15000000000` | Somma FASTQ per dataset; deve essere positiva |
| `OMICS_MAX_CONCURRENT_BATCHES` | `1` | Limite batch attivi |
| `OMICS_CLEANUP_DELETE` | `0` | Cancellazioni del reconciler orfani, non del fetch |

Il planner usa quota remota e margine di sicurezza; il task ricontrolla la
dimensione prima di upload/submit. Un dataset sovradimensionato viene rifiutato,
non spezzato. `SUBMIT_UNKNOWN` richiede riconciliazione: non fare una nuova submit
alla cieca. Durante un batch attivo le modifiche distruttive al dataset sono bloccate.

Il fetch richiede gVCF/TBI/BAM/BAI, controlla contenuto, indici e compatibilità del
reference, inclusi i path nel BAM `@PG`. **Solo dopo** la verifica locale elimina
gli output remoti tracciati. Un errore di cancellazione lascia `CLEANUP PENDING`.
Il reconciler orfani è un percorso distinto, report-only per default; non esiste
un TTL locale automatico implicito.
Sorgenti: [servizi Omics](../../projects/nig/backend/services/omics),
[task](../../projects/nig/backend/tasks).

## 4. Joint ordinaria e recupero

[init_joint_analysis.py](../../projects/nig/backend/scripts/init_joint_analysis.py)
separa le coorti per tipo. Il task
[launch_joint_analysis](../../projects/nig/backend/tasks/launch_joint_analysis.py)
scrive `joint.csv` e `joint_run.yaml`, poi esegue
GenomicsDBImport → GenotypeGVCFs → VariantFiltration.
[joint.yaml](../../projects/nig/backend/snakemake/joint.yaml) definisce reference,
workspace, output e risorse per tipo; exome legacy e genome non si mescolano.

- Coorte, marker e workspace vengono controllati prima di creare il job.
- Esito su `JointAnalysisJob`: `RUNNING → COMPLETED / ERROR`. `False` da Snakemake
  è un errore; se Neo4j non salva l'errore, il job può restare `RUNNING` da riconciliare.
- Stesso ID già completato: nessuna riesecuzione. Job esistente con altro stato
  o storico non classificato: blocco, non falso successo.
- `Dataset.joint_analysis` significa “lanciata”, non “riuscita”. Lo stato
  per-campione non viene cambiato dalla Joint.

I quattro task lunghi (`launch_pipeline`, `launch_joint_analysis`,
`omics_run_batch`, `omics_fetch_results`) usano early ACK: evita la riconsegna
Redis per durata, **non** garantisce ripresa dopo crash o assenza di retry applicativi.
Un errore dopo la creazione del job Joint non viene ritentato automaticamente.
Prima di un recupero: fermare i producer pertinenti, verificare worker/coda,
riconciliare grafo, file e checkpoint remoti; ripristinare solo da backup coerente
e con autorizzazione. Nuovo ID non significa workspace sicuro: nessun rollback
automatico né lock distribuito è fornito dalla Joint ordinaria.

## 5. Diagnosi senza modificare dati

Nel runtime backend, con Python di sistema e utente applicativo:

```bash
python3 -m nig.scripts.check_omics_state
python3 -m nig.scripts.init_omics_pipeline --dry-run
```

Il primo riporta incoerenze grafo/artefatti; il secondo non accoda né scrive ma può
contattare Omics. Non stampare l'ambiente o credenziali per diagnosticare un errore.
Un log di errore isolato non basta: controllare esito del task, job, QC e file finali.

[Avvio e PATH](../development/run-and-build.md) · [Test](../development/testing.md) · [Indice](../README.md)