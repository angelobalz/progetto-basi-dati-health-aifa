-- =============================================================================
-- 05_query.sql
-- Viste analitiche e Query statistiche di supporto alle decisioni (Regione,
-- farmacie ospedaliere, centri prescrittori) e alla Dashboard.
-- Data di riferimento operativo per scadenze: 2026-09-30
-- =============================================================================

-- -----------------------------------------------------------------------------
-- VISTE DI SUPPORTO
-- -----------------------------------------------------------------------------

-- Vista 1: Stato di conformità di ciascun Piano Terapeutico
CREATE OR REPLACE VIEW V_PIANI_CONFORMITA AS
SELECT pt.codice_piano,
       pt.codice_paziente,
       pz.asl AS asl_residenza,
       pt.codice_medico,
       pt.codice_struttura,
       s.denominazione AS struttura_denominazione,
       pt.principio_attivo,
       pt.codice_indicazione,
       ind.area_terapeutica,
       ind.codice_registro,
       pt.data_emissione,
       pt.data_scadenza,
       CASE
           WHEN EXISTS (
               SELECT 1
                 FROM AUTORIZZAZIONE_REGIONALE ar
                WHERE ar.codice_struttura   = pt.codice_struttura
                  AND LOWER(ar.principio_attivo) = LOWER(pt.principio_attivo)
                  AND ar.codice_indicazione = pt.codice_indicazione
                  AND pt.data_emissione    >= ar.data_inizio
                  AND (ar.data_fine IS NULL OR pt.data_emissione <= ar.data_fine)
           ) THEN 'CONFORME'
           ELSE 'NON_CONFORME_STRUTTURA'
       END AS stato_conformita
  FROM PIANO_TERAPEUTICO pt
  JOIN PAZIENTE pz     ON pz.codice_paziente = pt.codice_paziente
  JOIN STRUTTURA s     ON s.codice_struttura = pt.codice_struttura
  JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione;

-- Vista 2: Stato di conformità e spesa di ciascuna Erogazione
CREATE OR REPLACE VIEW V_EROGAZIONI_DETTAGLIO AS
SELECT er.codice_erogazione,
       er.codice_prescrizione,
       er.codice_prescrizione_raw,
       er.data_erogazione,
       er.codice_aic,
       f.principio_attivo,
       f.medicinale,
       er.confezioni,
       er.canale,
       er.costo_euro,
       fm.nome_farmacia,
       pt.codice_piano,
       pt.codice_paziente,
       pz.asl AS asl_residenza,
       pt.codice_struttura,
       s.denominazione AS struttura_denominazione,
       ind.area_terapeutica,
       CASE
           WHEN er.codice_prescrizione IS NULL THEN 'NON_CONFORME_SENZA_PRESCRIZIONE'
           WHEN pr.data_prescrizione < pt.data_emissione
             OR pr.data_prescrizione > pt.data_scadenza THEN 'NON_CONFORME_PIANO_SCADUTO'
           WHEN NOT EXISTS (
               SELECT 1
                 FROM AUTORIZZAZIONE_REGIONALE ar
                WHERE ar.codice_struttura   = pt.codice_struttura
                  AND LOWER(ar.principio_attivo) = LOWER(pt.principio_attivo)
                  AND ar.codice_indicazione = pt.codice_indicazione
                  AND pt.data_emissione    >= ar.data_inizio
                  AND (ar.data_fine IS NULL OR pt.data_emissione <= ar.data_fine)
           ) THEN 'NON_CONFORME_STRUTTURA'
           ELSE 'CONFORME'
       END AS stato_conformita
  FROM EROGAZIONE er
  JOIN FARMACO f              ON f.codice_aic = er.codice_aic
  JOIN FARMACIA fm            ON fm.id_farmacia = er.id_farmacia
  LEFT JOIN PRESCRIZIONE pr   ON pr.codice_prescrizione = er.codice_prescrizione
  LEFT JOIN PIANO_TERAPEUTICO pt ON pt.codice_piano = pr.codice_piano
  LEFT JOIN PAZIENTE pz       ON pz.codice_paziente = pt.codice_paziente
  LEFT JOIN STRUTTURA s       ON s.codice_struttura = pt.codice_struttura
  LEFT JOIN INDICAZIONE ind   ON ind.codice_indicazione = pt.codice_indicazione;

-- Vista 3: Tempi di recepimento regionale (Gazzetta Ufficiale -> Atto Regionale)
CREATE OR REPLACE VIEW V_TEMPI_RECEPIMENTO AS
SELECT ar_atto.id_atto,
       ar_atto.protocollo,
       ar_atto.data_atto,
       det.numero_determina,
       det.data_determina,
       det.gu_numero,
       det.gu_data,
       dp.principio_attivo,
       ind.area_terapeutica,
       (ar_atto.data_atto - det.gu_data) AS giorni_gu_atto
  FROM ATTO_REGIONALE ar_atto
  JOIN DETERMINA_AIFA det       ON det.id_determina = ar_atto.id_determina_recepita
  JOIN DETERMINA_PRINCIPIO dp   ON dp.id_determina  = det.id_determina
  LEFT JOIN INDICAZIONE ind     ON LOWER(ind.principio_attivo) = LOWER(dp.principio_attivo)
 WHERE ar_atto.data_atto IS NOT NULL
   AND det.gu_data IS NOT NULL;

-- -----------------------------------------------------------------------------
-- QUERY 1A: Confronto ASL di residenza per pazienti in terapia e spesa media
-- -----------------------------------------------------------------------------
SELECT pz.asl AS asl_residenza,
       COUNT(DISTINCT pt.codice_paziente) AS pazienti_in_terapia,
       COUNT(DISTINCT er.codice_erogazione) AS totale_erogazioni,
       ROUND(NVL(SUM(er.costo_euro), 0), 2) AS spesa_totale_euro,
       ROUND(
           NVL(SUM(er.costo_euro), 0) / NULLIF(COUNT(DISTINCT pt.codice_paziente), 0),
           2
       ) AS spesa_media_per_paziente
  FROM PAZIENTE pz
  JOIN PIANO_TERAPEUTICO pt ON pt.codice_paziente = pz.codice_paziente
  LEFT JOIN PRESCRIZIONE pr ON pr.codice_piano = pt.codice_piano
  LEFT JOIN EROGAZIONE er   ON er.codice_prescrizione = pr.codice_prescrizione
 GROUP BY pz.asl
 ORDER BY spesa_totale_euro DESC;

-- -----------------------------------------------------------------------------
-- QUERY 1B: Confronto Strutture prescrittrici per pazienti in terapia e spesa media
-- -----------------------------------------------------------------------------
SELECT s.codice_struttura,
       s.denominazione,
       s.azienda_sanitaria,
       COUNT(DISTINCT pt.codice_paziente) AS pazienti_in_terapia,
       COUNT(DISTINCT pt.codice_piano) AS totale_piani,
       ROUND(NVL(SUM(er.costo_euro), 0), 2) AS spesa_totale_euro,
       ROUND(
           NVL(SUM(er.costo_euro), 0) / NULLIF(COUNT(DISTINCT pt.codice_paziente), 0),
           2
       ) AS spesa_media_per_paziente
  FROM STRUTTURA s
  JOIN PIANO_TERAPEUTICO pt ON pt.codice_struttura = s.codice_struttura
  LEFT JOIN PRESCRIZIONE pr ON pr.codice_piano = pt.codice_piano
  LEFT JOIN EROGAZIONE er   ON er.codice_prescrizione = pr.codice_prescrizione
 GROUP BY s.codice_struttura, s.denominazione, s.azienda_sanitaria
 ORDER BY spesa_totale_euro DESC;

-- -----------------------------------------------------------------------------
-- QUERY 2A: Aree terapeutiche con spesa più alta e quota percentuale
-- -----------------------------------------------------------------------------
SELECT NVL(area_terapeutica, 'Non associata a piano') AS area_terapeutica,
       COUNT(*) AS num_erogazioni,
       SUM(confezioni) AS totale_confezioni,
       ROUND(SUM(costo_euro), 2) AS spesa_totale_euro,
       ROUND(100 * SUM(costo_euro) / SUM(SUM(costo_euro)) OVER (), 2) AS quota_spesa_pct
  FROM V_EROGAZIONI_DETTAGLIO
 GROUP BY NVL(area_terapeutica, 'Non associata a piano')
 ORDER BY spesa_totale_euro DESC;

-- -----------------------------------------------------------------------------
-- QUERY 2B: Principi attivi più costosi e concentrazione cumulativa (Pareto)
-- -----------------------------------------------------------------------------
WITH spesa_pa AS (
    SELECT f.principio_attivo,
           COUNT(*) AS num_erogazioni,
           ROUND(SUM(er.costo_euro), 2) AS spesa_totale_euro
      FROM EROGAZIONE er
      JOIN FARMACO f ON f.codice_aic = er.codice_aic
     GROUP BY f.principio_attivo
),
ranked AS (
    SELECT principio_attivo,
           num_erogazioni,
           spesa_totale_euro,
           ROW_NUMBER() OVER (ORDER BY spesa_totale_euro DESC) AS rank_spesa,
           ROUND(100 * spesa_totale_euro / SUM(spesa_totale_euro) OVER (), 2) AS quota_pct,
           ROUND(
               100 * SUM(spesa_totale_euro) OVER (ORDER BY spesa_totale_euro DESC)
               / SUM(spesa_totale_euro) OVER (),
               2
           ) AS quota_cumulativa_pct
      FROM spesa_pa
)
SELECT rank_spesa,
       principio_attivo,
       num_erogazioni,
       spesa_totale_euro,
       quota_pct,
       quota_cumulativa_pct
  FROM ranked
 ORDER BY rank_spesa;

-- -----------------------------------------------------------------------------
-- QUERY 3A: Distribuzione temporale mensile delle erogazioni e della spesa
-- -----------------------------------------------------------------------------
SELECT TO_CHAR(data_erogazione, 'YYYY-MM') AS anno_mese,
       canale,
       COUNT(*) AS num_erogazioni,
       SUM(confezioni) AS totale_confezioni,
       ROUND(SUM(costo_euro), 2) AS spesa_totale_euro
  FROM EROGAZIONE
 GROUP BY TO_CHAR(data_erogazione, 'YYYY-MM'), canale
 ORDER BY anno_mese, canale;

-- -----------------------------------------------------------------------------
-- QUERY 3B: Piani terapeutici in scadenza entro 30/60/90 giorni dal 30/09/2026
-- -----------------------------------------------------------------------------
SELECT CASE
           WHEN data_scadenza BETWEEN DATE '2026-09-30' AND DATE '2026-10-30' THEN 'Entro 30 giorni'
           WHEN data_scadenza BETWEEN DATE '2026-10-31' AND DATE '2026-11-29' THEN '31-60 giorni'
           WHEN data_scadenza BETWEEN DATE '2026-11-30' AND DATE '2026-12-29' THEN '61-90 giorni'
       END AS fascia_scadenza,
       COUNT(*) AS num_piani_in_scadenza,
       COUNT(DISTINCT codice_paziente) AS pazienti_coinvolti
  FROM PIANO_TERAPEUTICO
 WHERE data_scadenza BETWEEN DATE '2026-09-30' AND DATE '2026-12-29'
 GROUP BY CASE
           WHEN data_scadenza BETWEEN DATE '2026-09-30' AND DATE '2026-10-30' THEN 'Entro 30 giorni'
           WHEN data_scadenza BETWEEN DATE '2026-10-31' AND DATE '2026-11-29' THEN '31-60 giorni'
           WHEN data_scadenza BETWEEN DATE '2026-11-30' AND DATE '2026-12-29' THEN '61-90 giorni'
       END
 ORDER BY MIN(data_scadenza);

-- -----------------------------------------------------------------------------
-- QUERY 4A: Percentuale di piani ed erogazioni non conformi per Struttura
-- -----------------------------------------------------------------------------
SELECT s.codice_struttura,
       s.denominazione,
       COUNT(DISTINCT vp.codice_piano) AS totale_piani,
       COUNT(DISTINCT CASE WHEN vp.stato_conformita <> 'CONFORME' THEN vp.codice_piano END) AS piani_non_conformi,
       ROUND(
           100 * COUNT(DISTINCT CASE WHEN vp.stato_conformita <> 'CONFORME' THEN vp.codice_piano END)
           / NULLIF(COUNT(DISTINCT vp.codice_piano), 0),
           2
       ) AS pct_piani_non_conformi,
       COUNT(DISTINCT ve.codice_erogazione) AS totale_erogazioni,
       COUNT(DISTINCT CASE WHEN ve.stato_conformita <> 'CONFORME' THEN ve.codice_erogazione END) AS erogazioni_non_conformi,
       ROUND(
           100 * COUNT(DISTINCT CASE WHEN ve.stato_conformita <> 'CONFORME' THEN ve.codice_erogazione END)
           / NULLIF(COUNT(DISTINCT ve.codice_erogazione), 0),
           2
       ) AS pct_erogazioni_non_conformi
  FROM STRUTTURA s
  JOIN V_PIANI_CONFORMITA vp        ON vp.codice_struttura = s.codice_struttura
  LEFT JOIN V_EROGAZIONI_DETTAGLIO ve ON ve.codice_piano = vp.codice_piano
 GROUP BY s.codice_struttura, s.denominazione
 HAVING COUNT(DISTINCT CASE WHEN vp.stato_conformita <> 'CONFORME' THEN vp.codice_piano END) > 0
     OR COUNT(DISTINCT CASE WHEN ve.stato_conformita <> 'CONFORME' THEN ve.codice_erogazione END) > 0
 ORDER BY pct_piani_non_conformi DESC, totale_piani DESC;

-- -----------------------------------------------------------------------------
-- QUERY 4B: Percentuale di piani ed erogazioni non conformi per ASL di residenza
-- -----------------------------------------------------------------------------
SELECT pz.asl AS asl_residenza,
       COUNT(DISTINCT vp.codice_piano) AS totale_piani,
       COUNT(DISTINCT CASE WHEN vp.stato_conformita <> 'CONFORME' THEN vp.codice_piano END) AS piani_non_conformi,
       ROUND(
           100 * COUNT(DISTINCT CASE WHEN vp.stato_conformita <> 'CONFORME' THEN vp.codice_piano END)
           / NULLIF(COUNT(DISTINCT vp.codice_piano), 0),
           2
       ) AS pct_piani_non_conformi,
       COUNT(DISTINCT ve.codice_erogazione) AS totale_erogazioni,
       COUNT(DISTINCT CASE WHEN ve.stato_conformita <> 'CONFORME' THEN ve.codice_erogazione END) AS erogazioni_non_conformi,
       ROUND(
           100 * COUNT(DISTINCT CASE WHEN ve.stato_conformita <> 'CONFORME' THEN ve.codice_erogazione END)
           / NULLIF(COUNT(DISTINCT ve.codice_erogazione), 0),
           2
       ) AS pct_erogazioni_non_conformi
  FROM PAZIENTE pz
  JOIN V_PIANI_CONFORMITA vp        ON vp.codice_paziente = pz.codice_paziente
  LEFT JOIN V_EROGAZIONI_DETTAGLIO ve ON ve.codice_piano = vp.codice_piano
 GROUP BY pz.asl
 ORDER BY pct_piani_non_conformi DESC;

-- -----------------------------------------------------------------------------
-- QUERY 5: Tempo medio (giorni) tra Gazzetta Ufficiale e atto regionale per area
-- -----------------------------------------------------------------------------
SELECT NVL(area_terapeutica, 'Area non specificata') AS area_terapeutica,
       COUNT(DISTINCT id_atto) AS atti_analizzati,
       ROUND(AVG(giorni_gu_atto), 1) AS media_giorni_recepimento,
       MIN(giorni_gu_atto) AS min_giorni,
       MAX(giorni_gu_atto) AS max_giorni
  FROM V_TEMPI_RECEPIMENTO
 WHERE giorni_gu_atto >= 0
 GROUP BY NVL(area_terapeutica, 'Area non specificata')
 ORDER BY media_giorni_recepimento DESC;

-- -----------------------------------------------------------------------------
-- QUERY 6: Confronto tra Strutture autorizzate dalla Regione e abilitate ai Registri AIFA
-- -----------------------------------------------------------------------------
WITH auth_reg AS (
    SELECT DISTINCT ar.codice_struttura,
           ar.principio_attivo,
           ind.codice_registro
      FROM AUTORIZZAZIONE_REGIONALE ar
      JOIN INDICAZIONE ind ON ind.codice_indicazione = ar.codice_indicazione
     WHERE ar.codice_struttura IS NOT NULL
       AND ar.stato = 'ATTIVA'
       AND ind.codice_registro IS NOT NULL
),
ab_reg AS (
    SELECT DISTINCT codice_struttura, codice_registro
      FROM ABILITAZIONE_REGISTRO
)
SELECT COALESCE(a.codice_struttura, b.codice_struttura) AS codice_struttura,
       s.denominazione,
       COALESCE(a.codice_registro, b.codice_registro) AS codice_registro,
       ra.nome_registro,
       CASE
           WHEN a.codice_struttura IS NOT NULL AND b.codice_struttura IS NOT NULL THEN 'ALLINEATA (Regione + Registro AIFA)'
           WHEN a.codice_struttura IS NOT NULL AND b.codice_struttura IS NULL THEN 'SOLO AUTORIZZATA REGIONE (Manca Registro AIFA)'
           ELSE 'SOLO ABILITATA REGISTRO AIFA (Manca Atto Regionale)'
       END AS stato_allineamento
  FROM auth_reg a
  FULL OUTER JOIN ab_reg b
    ON a.codice_struttura = b.codice_struttura
   AND a.codice_registro  = b.codice_registro
  JOIN STRUTTURA s      ON s.codice_struttura = COALESCE(a.codice_struttura, b.codice_struttura)
  JOIN REGISTRO_AIFA ra ON ra.codice_registro = COALESCE(a.codice_registro, b.codice_registro)
 ORDER BY stato_allineamento, s.denominazione, ra.codice_registro;
