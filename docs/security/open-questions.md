# Sicurezza e vincoli di rilascio

Questa pagina distingue le regole del codice dai controlli necessari
nell'ambiente target. Un test su dev non dimostra lo stato della produzione.

## Accessi e dati riservati

- La Root è l'utenza configurata di default, unica con `admin_root`, attiva,
  non scaduta e senza altri ruoli. Non è modificabile tramite API.
- Staff (`staff_user`) gestisce gli utenti nei limiti della policy. La logica è in
  [admin_policy.py](../../projects/nig/backend/services/admin_policy.py).
- TOTP Root richiesto per default; l'override di sviluppo non è una soluzione
  per prod. Gli endpoint e l'avvio verificano l'invariante Root secondo il profilo.
- Il reset password restituisce risposte neutre per non rivelare gli account.
  I cambi ruolo revocano i token del destinatario.
- Proteggere credenziali, TOTP, dump, report e artefatti di rollback; condividere
  solo riepiloghi non identificativi. Audit applicativo in `/logs/security-events.log`.
- Verificare TLS e rate limiting attraverso il proxy, non solo il backend diretto.

## Migrazioni: non correggere il grafo a mano

Per Root/Staff esistono
[pre-check](../../projects/nig/backend/scripts/precheck_admin_hierarchy.py) e
[migrazione](../../projects/nig/backend/scripts/migrate_admin_hierarchy.py).
Sequenza: rehearsal isolato → pre-check live → dry-run e review → apply autorizzato
→ post-check e idempotenza. Rollback solo su decisione esplicita, non automatico.
I comandi dipendono da inventario, backup e approvazioni del target: richiedere
al referente il runbook operativo aggiornato, non ricostruirlo da questa sintesi.

Anche gli studi storici richiedono verifica di `study_type` tramite lo
[script dedicato](../../projects/nig/backend/scripts/migrate_study_type.py).
Non dedurre il tipo dal nome dello studio e non eseguire migrazioni all'avvio
senza un piano approvato.

## Prima di riaprire un ambiente aggiornato

| Verifica | Criterio minimo |
|---|---|
| Revisione effettiva | Commit, immagini, submodule e personalizzazioni target identificati |
| Recuperabilità | Backup coerente di Neo4j, input/output/jobs, configurazioni e segreti; procedura di restore verificata |
| Migrazioni | Inventario e piano approvati; ordine codice/dati e rollback definiti |
| Reference | Bundle installato e checksum verificati su entrambi i lati; workspace separati e identità dimostrata |
| Servizi remoti | Endpoint, account, quota, SMTP e destinatari verificati senza esporre segreti |
| Risorse | Spazio per generazioni parallele/intermedi/backup; RAM, CPU e concorrenza adeguate |
| Ripartenza | Task e code riconciliati, flag/cron attivati per fasi, smoke API e pilota approvati |

Un marker identifica il reference dichiarato: **non certifica la provenienza
storica**. Non etichettare per ipotesi né riutilizzare un workspace con un
reference diverso. Se l'identità non è dimostrabile, preservare il workspace
esistente e isolare il nuovo percorso.

## Retention produzione

Policy concordata: log per **6 mesi** in area non utente; FASTQ e BAM/BAI/gVCF/TBI
fino alla verifica della correttezza dell'output finale; finali annotati/aggregati
fino al termine del progetto salvo istruzioni dei centri NIG. L'operatore deve
definire trigger di approvazione, responsabile e copertura dei backup prima della
pulizia. Non cancellare input necessari a rianalisi, Joint o rollback. Questa
policy non implementa un job di cancellazione e non si applica alle fixture dev.

Restano verifiche **per ambiente**, non difetti automaticamente risolti dal merge:
stato dei dati prod, migrazioni, restore, consumer/browser, capacità e accettazione
degli allarmi. Non avviare o modificare prod sulla sola base di queste guide.

[Indice](../README.md)