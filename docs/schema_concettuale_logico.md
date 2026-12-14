# Progettazione Concettuale e Logica — Piattaforma Farmaci Innovativi (Health AIFA)

## 1. Analisi dei Requisiti e Scelte di Normalizzazione

Dall'analisi dei 17 file CSV del dataset emergono diverse esigenze di ristrutturazione rispetto ai file sorgente (non normalizzati e contenenti anomalie tipiche di fonti reali):

1. **Entità perno `PRINCIPIO_ATTIVO`**: nei CSV `principio_attivo` compare ripetutamente come stringa libera in `AUTORIZZAZIONE_UE`, `DETERMINA_AIFA`, `FARMACO`, `INDICAZIONE`, `CENTRO_AUTORIZZATO` e `PIANO_TERAPEUTICO` (con asimmetrie quali `eplontersen` presente in `INDICAZIONE`/`CENTRO_AUTORIZZATO` ma non in `FARMACO`, e `foslevodopa/foscarbidopa` in `FARMACO` ma non in `AUTORIZZAZIONE_UE`). L'estrazione di `PRINCIPIO_ATTIVO` come entità autonoma garantisce integrità referenziale completa.
2. **Separazione `DETERMINA_AIFA` / `DETERMINA_PRINCIPIO`**: una stessa determina (es. `54/2024`, `466/2024`, `178/2025`, `1760/2025`) può riguardare più principi attivi; inoltre il solo `numero_determina` non è univoco tra anni/uffici diversi (es. `35/2024` del 29/01/2024 vs 17/05/2024), e i 2 pareri CSE negativi (`donanemab`, `lecanemab`) non hanno numero di determina né estremi GU. Pertanto si adotta una chiave surrogata `id_determina` e una tabella ponte `DETERMINA_PRINCIPIO`.
3. **Gestione `ATTO_REGIONALE` (Note scansionate e atti storici richiamati)**: 85 righe rappresentano note scansionate prive di protocollo e data (`file_origine` valorizzato). L'uso della chiave surrogata `id_atto` permette di conservare tutti gli atti, mentre l'inserimento di record placeholder per i 3 protocolli storici citati solo come sostituiti/richiamati (`PG/2023/0172236`, `PG/2024/0346718`, `PG/2025/0553305`) preserva le self-foreign key `id_atto_sostituito` e `id_atto_richiamato`.
4. **Normalizzazione 1NF di `MEDICO` e `REGISTRO_AIFA`**:
   - Il campo multivalore `MEDICO.registri_abilitati` (codici separati da `|`) è estratto nella tabella ponte `ABILITAZIONE_MEDICO_REGISTRO(codice_medico, codice_registro)`.
   - `REGISTRO_AIFA.csv` mescolava l'anagrafica del registro (153 registri) con le abilitazioni per struttura (3.282 righe): viene diviso in `REGISTRO_AIFA` e `ABILITAZIONE_REGISTRO`.
   - Le 5 strutture territoriali/private presenti solo in `REGISTRO_AIFA` senza `codice_struttura` sono censite in `STRUTTURA` con flag `flag_territoriale_extra = 'S'`.
5. **Gestione anomalie storiche in `EROGAZIONE` e `PIANO_TERAPEUTICO`**:
   - Rimozione dei 6 duplicati esatti su `codice_erogazione`.
   - Conservazione delle 8 erogazioni storiche prive di prescrizione valida (`PR9...`) tramite `codice_prescrizione` nullable (FK) affiancato a `codice_prescrizione_raw`, così da non perdere la spesa sostenuta e poter calcolare esattamente le percentuali di non conformità.
   - I 20 piani terapeutici storici emessi da strutture non autorizzate alla data di emissione sono mantenuti caricando i dati storici prima dell'attivazione dei trigger operativi (`03_trigger.sql`).
6. **Separazione `FARMACIA` e `NOTA_CLINICA`**: normalizzazione del nome farmacia (`FARMACIA`) e separazione del campo `CLOB` (`NOTA_CLINICA`) dalla tabella `VISITA_FOLLOWUP` (relazione 1:1) per ottimizzare le scansioni analitiche sulle scale cliniche.

---

## 2. Schema Concettuale (Diagramma E-R)

```mermaid
erDiagram
    PRINCIPIO_ATTIVO ||--o{ AUTORIZZAZIONE_UE : "ottiene"
    PRINCIPIO_ATTIVO ||--o{ DETERMINA_PRINCIPIO : "incluso_in"
    DETERMINA_AIFA ||--|{ DETERMINA_PRINCIPIO : "riguarda"
    DETERMINA_AIFA ||--o{ ATTO_REGIONALE : "recepita_da"
    ATTO_REGIONALE ||--o{ ATTO_REGIONALE : "sostituisce_o_richiama"
    ATTO_REGIONALE ||--o{ TESTO_ATTO : "composto_da_pagine"
    PRINCIPIO_ATTIVO ||--o{ FARMACO : "confezionato_in"
    PRINCIPIO_ATTIVO ||--o{ INDICAZIONE : "rimborsato_per"
    REGISTRO_AIFA ||--o{ INDICAZIONE : "monitora"
    REGISTRO_AIFA ||--o{ ABILITAZIONE_REGISTRO : "abilita"
    STRUTTURA ||--o{ ABILITAZIONE_REGISTRO : "abilitata_a"
    ATTO_REGIONALE ||--o{ AUTORIZZAZIONE_REGIONALE : "dispone"
    STRUTTURA ||--o{ AUTORIZZAZIONE_REGIONALE : "riceve"
    PRINCIPIO_ATTIVO ||--o{ AUTORIZZAZIONE_REGIONALE : "oggetto_di"
    INDICAZIONE ||--o{ AUTORIZZAZIONE_REGIONALE : "per_indicazione"
    STRUTTURA ||--o{ MEDICO : "impiega"
    MEDICO ||--o{ ABILITAZIONE_MEDICO_REGISTRO : "possiede"
    REGISTRO_AIFA ||--o{ ABILITAZIONE_MEDICO_REGISTRO : "abilita_medico"
    PAZIENTE ||--o{ DIAGNOSI : "riceve"
    PAZIENTE ||--o{ PIANO_TERAPEUTICO : "segue"
    MEDICO ||--o{ PIANO_TERAPEUTICO : "redige"
    STRUTTURA ||--o{ PIANO_TERAPEUTICO : "emette"
    PRINCIPIO_ATTIVO ||--o{ PIANO_TERAPEUTICO : "prescrive"
    INDICAZIONE ||--o{ PIANO_TERAPEUTICO : "motiva"
    PIANO_TERAPEUTICO ||--o{ PRESCRIZIONE : "genera"
    PRESCRIZIONE ||--o{ EROGAZIONE : "evasa_con"
    FARMACO ||--o{ EROGAZIONE : "dispensato_in"
    FARMACIA ||--o{ EROGAZIONE : "effettua"
    PAZIENTE ||--o{ VISITA_FOLLOWUP : "effettua"
    PIANO_TERAPEUTICO ||--o{ VISITA_FOLLOWUP : "monitorato_con"
    VISITA_FOLLOWUP ||--|| NOTA_CLINICA : "dettagliata_da"
```

---

## 3. Schema Logico Relazionale

- **PRINCIPIO_ATTIVO** (<u>principio_attivo</u>, codice_atc)
- **AUTORIZZAZIONE_UE** (<u>numero_procedura_ema</u>, *principio_attivo*, medicinale, data_parere_chmp, esito_parere, data_decisione_ce, indicazione_approvata)
- **DETERMINA_AIFA** (<u>id_determina</u>, numero_determina, data_determina, tipo_provvedimento, esito, classe, regime_fornitura, flag_registro_monitoraggio, gu_serie, gu_numero, gu_data)
- **DETERMINA_PRINCIPIO** (<u>*id_determina*</u>, <u>*principio_attivo*</u>, medicinale)
- **ATTO_REGIONALE** (<u>id_atto</u>, protocollo, data_atto, tipo_atto, oggetto, *id_determina_recepita*, *id_atto_sostituito*, *id_atto_richiamato*, file_origine)
- **TESTO_ATTO** (<u>*id_atto*</u>, <u>pagina</u>, testo)
- **FARMACO** (<u>codice_aic</u>, *principio_attivo*, medicinale, confezione, codice_atc, classe, regime_fornitura, modalita_erogazione, canale_rendicontazione)
- **REGISTRO_AIFA** (<u>codice_registro</u>, nome_registro)
- **INDICAZIONE** (<u>codice_indicazione</u>, *principio_attivo*, descrizione, area_terapeutica, *codice_registro*)
- **STRUTTURA** (<u>codice_struttura</u>, denominazione, azienda_sanitaria, tipo_struttura, comune, provincia, flag_territoriale_extra)
- **ABILITAZIONE_REGISTRO** (<u>id_abilitazione</u>, *codice_registro*, *codice_struttura*, data_abilitazione, denominazione_raw)
- **AUTORIZZAZIONE_REGIONALE** (<u>id_autorizzazione</u>, *id_atto*, *codice_struttura*, denominazione_raw, *principio_attivo*, *codice_indicazione*, data_inizio, data_fine, stato)
- **MEDICO** (<u>codice_medico</u>, cognome, nome, specializzazione, *codice_struttura*)
- **ABILITAZIONE_MEDICO_REGISTRO** (<u>*codice_medico*</u>, <u>*codice_registro*</u>)
- **PAZIENTE** (<u>codice_paziente</u>, sesso, data_nascita, comune_residenza, asl)
- **DIAGNOSI** (<u>id_diagnosi</u>, *codice_paziente*, data_diagnosi, codice_icd, descrizione, area_terapeutica)
- **PIANO_TERAPEUTICO** (<u>codice_piano</u>, *codice_paziente*, *codice_medico*, *codice_struttura*, *principio_attivo*, *codice_indicazione*, posologia, data_emissione, data_scadenza)
- **PRESCRIZIONE** (<u>codice_prescrizione</u>, *codice_piano*, data_prescrizione, confezioni)
- **FARMACIA** (<u>id_farmacia</u>, nome_farmacia)
- **EROGAZIONE** (<u>codice_erogazione</u>, *codice_prescrizione*, codice_prescrizione_raw, data_erogazione, *codice_aic*, confezioni, canale, costo_euro, *id_farmacia*)
- **VISITA_FOLLOWUP** (<u>codice_visita</u>, *codice_paziente*, *codice_piano*, data_visita, scala, valore)
- **NOTA_CLINICA** (<u>*codice_visita*</u>, testo)
- **LOG_ANOMALIE** (<u>id_log</u>, data_evento, entita, chiave_rif, motivo, azione)
