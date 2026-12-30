"""
Data access layer per la piattaforma Health (AIFA).
Supporta:
1) Connessione diretta a Oracle Database (modalità primaria di produzione),
   con utente separato in sola lettura per l'assistente Text-to-SQL.
2) Modalità Preview Locale (SQLite read-only costruito dai CSV puliti in etl/cleaned)
   quando l'istanza Oracle Docker non è attiva.
"""

import csv
import os
import sqlite3
from datetime import datetime
import pandas as pd

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLEAN_DIR = os.path.join(BASE_DIR, "etl", "cleaned")
PREVIEW_DB = os.path.join(BASE_DIR, "app", "preview_health.db")

ORACLE_USER = os.getenv("ORACLE_USER", "health_user")
ORACLE_PASSWORD = os.getenv("ORACLE_PASSWORD", "HealthUser123!")
ORACLE_RO_USER = os.getenv("ORACLE_RO_USER", "health_readonly")
ORACLE_RO_PASSWORD = os.getenv("ORACLE_RO_PASSWORD", "ReadOnly2026!")
ORACLE_DSN = os.getenv("ORACLE_DSN", "localhost:1521/FREEPDB1")


_ORACLE_CACHE = {"ts": 0.0, "ok": None}


def oracle_available():
    import time

    now = time.time()
    if _ORACLE_CACHE["ok"] is not None and (now - _ORACLE_CACHE["ts"]) < 10.0:
        return _ORACLE_CACHE["ok"]
    try:
        import oracledb

        conn = oracledb.connect(
            user=ORACLE_USER,
            password=ORACLE_PASSWORD,
            dsn=ORACLE_DSN,
            tcp_connect_timeout=0.3,
        )
        conn.close()
        _ORACLE_CACHE.update({"ts": now, "ok": True})
        return True
    except Exception:
        _ORACLE_CACHE.update({"ts": now, "ok": False})
        return False


def _ensure_preview_db():
    """Costruisce il mirror SQLite locale dai CSV puliti se mancante o se privo delle viste aggiornate."""
    if os.path.exists(PREVIEW_DB):
        try:
            chk = sqlite3.connect(f"file:{PREVIEW_DB}?mode=ro", uri=True)
            has_view = chk.execute(
                "SELECT 1 FROM sqlite_master WHERE type='view' AND name='V_FILIERA_FARMACO'"
            ).fetchone()
            chk.close()
            if has_view:
                return
        except Exception:
            pass
    conn = sqlite3.connect(PREVIEW_DB)
    cur = conn.cursor()

    files_schema = {
        "PRINCIPIO_ATTIVO": ("principio_attivo TEXT PRIMARY KEY, codice_atc TEXT", ["principio_attivo", "codice_atc"]),
        "AUTORIZZAZIONE_UE": ("numero_procedura_ema TEXT PRIMARY KEY, principio_attivo TEXT, medicinale TEXT, data_parere_chmp TEXT, esito_parere TEXT, data_decisione_ce TEXT, indicazione_approvata TEXT", None),
        "DETERMINA_AIFA": ("id_determina INTEGER PRIMARY KEY, numero_determina TEXT, data_determina TEXT, tipo_provvedimento TEXT, esito TEXT, classe TEXT, regime_fornitura TEXT, flag_registro_monitoraggio TEXT, gu_serie TEXT, gu_numero INTEGER, gu_data TEXT", None),
        "DETERMINA_PRINCIPIO": ("id_determina INTEGER, principio_attivo TEXT, medicinale TEXT", None),
        "ATTO_REGIONALE": ("id_atto INTEGER PRIMARY KEY, protocollo TEXT, data_atto TEXT, tipo_atto TEXT, oggetto TEXT, id_determina_recepita INTEGER, id_atto_sostituito INTEGER, id_atto_richiamato INTEGER, file_origine TEXT", None),
        "TESTO_ATTO": ("id_atto INTEGER, pagina INTEGER, testo TEXT", None),
        "FARMACO": ("codice_aic TEXT PRIMARY KEY, principio_attivo TEXT, medicinale TEXT, confezione TEXT, codice_atc TEXT, classe TEXT, regime_fornitura TEXT, modalita_erogazione TEXT, canale_rendicontazione TEXT", None),
        "REGISTRO_AIFA": ("codice_registro TEXT PRIMARY KEY, nome_registro TEXT", None),
        "STRUTTURA": ("codice_struttura TEXT PRIMARY KEY, denominazione TEXT, azienda_sanitaria TEXT, tipo_struttura TEXT, comune TEXT, provincia TEXT, flag_territoriale_extra TEXT", None),
        "ABILITAZIONE_REGISTRO": ("codice_registro TEXT, codice_struttura TEXT, data_abilitazione TEXT, denominazione_raw TEXT", None),
        "INDICAZIONE": ("codice_indicazione TEXT PRIMARY KEY, principio_attivo TEXT, descrizione TEXT, area_terapeutica TEXT, codice_registro TEXT", None),
        "AUTORIZZAZIONE_REGIONALE": ("id_atto INTEGER, codice_struttura TEXT, denominazione_raw TEXT, principio_attivo TEXT, codice_indicazione TEXT, data_inizio TEXT, data_fine TEXT, stato TEXT", None),
        "MEDICO": ("codice_medico TEXT PRIMARY KEY, cognome TEXT, nome TEXT, specializzazione TEXT, codice_struttura TEXT", None),
        "ABILITAZIONE_MEDICO_REGISTRO": ("codice_medico TEXT, codice_registro TEXT", None),
        "PAZIENTE": ("codice_paziente TEXT PRIMARY KEY, sesso TEXT, data_nascita TEXT, comune_residenza TEXT, asl TEXT", None),
        "DIAGNOSI": ("codice_paziente TEXT, data_diagnosi TEXT, codice_icd TEXT, descrizione TEXT, area_terapeutica TEXT", None),
        "PIANO_TERAPEUTICO": ("codice_piano TEXT PRIMARY KEY, codice_paziente TEXT, codice_medico TEXT, codice_struttura TEXT, principio_attivo TEXT, codice_indicazione TEXT, posologia TEXT, data_emissione TEXT, data_scadenza TEXT", None),
        "PRESCRIZIONE": ("codice_prescrizione TEXT PRIMARY KEY, codice_piano TEXT, data_prescrizione TEXT, confezioni INTEGER", None),
        "FARMACIA": ("id_farmacia INTEGER PRIMARY KEY, nome_farmacia TEXT", None),
        "EROGAZIONE": ("codice_erogazione TEXT PRIMARY KEY, codice_prescrizione TEXT, codice_prescrizione_raw TEXT, data_erogazione TEXT, codice_aic TEXT, confezioni INTEGER, canale TEXT, costo_euro REAL, id_farmacia INTEGER", None),
        "VISITA_FOLLOWUP": ("codice_visita TEXT PRIMARY KEY, codice_paziente TEXT, codice_piano TEXT, data_visita TEXT, scala TEXT, valore TEXT", None),
        "NOTA_CLINICA": ("codice_visita TEXT PRIMARY KEY, testo TEXT", None),
    }

    for tbl, (ddl, _) in files_schema.items():
        cur.execute(f"DROP TABLE IF EXISTS {tbl}")
        cur.execute(f"CREATE TABLE {tbl} ({ddl})")
        path = os.path.join(CLEAN_DIR, f"{tbl}.csv")
        with open(path, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            header = next(reader)
            placeholders = ",".join("?" for _ in header)
            rows = [[v if v != "" else None for v in row] for row in reader]
            cur.executemany(f"INSERT INTO {tbl} ({','.join(header)}) VALUES ({placeholders})", rows)

    # Viste equivalenti a 05_query.sql
    cur.execute("""
        CREATE VIEW V_PIANI_CONFORMITA AS
        SELECT pt.codice_piano, pt.codice_paziente, pz.asl AS asl_residenza,
               pt.codice_medico, pt.codice_struttura, s.denominazione AS struttura_denominazione,
               pt.principio_attivo, pt.codice_indicazione, ind.area_terapeutica, ind.codice_registro,
               pt.data_emissione, pt.data_scadenza,
               CASE WHEN EXISTS (
                   SELECT 1 FROM AUTORIZZAZIONE_REGIONALE ar
                   WHERE ar.codice_struttura = pt.codice_struttura
                     AND ar.principio_attivo = pt.principio_attivo
                     AND ar.codice_indicazione = pt.codice_indicazione
                     AND pt.data_emissione >= ar.data_inizio
                     AND (ar.data_fine IS NULL OR pt.data_emissione <= ar.data_fine)
               ) THEN 'CONFORME' ELSE 'NON_CONFORME_STRUTTURA' END AS stato_conformita
        FROM PIANO_TERAPEUTICO pt
        JOIN PAZIENTE pz ON pz.codice_paziente = pt.codice_paziente
        JOIN STRUTTURA s ON s.codice_struttura = pt.codice_struttura
        JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione
    """)

    cur.execute("""
        CREATE VIEW V_EROGAZIONI_DETTAGLIO AS
        SELECT er.codice_erogazione, er.codice_prescrizione, er.codice_prescrizione_raw,
               er.data_erogazione, er.codice_aic, f.principio_attivo, f.medicinale,
               er.confezioni, er.canale, er.costo_euro, fm.nome_farmacia,
               pt.codice_piano, pt.codice_paziente, pz.asl AS asl_residenza,
               pt.codice_struttura, s.denominazione AS struttura_denominazione, ind.area_terapeutica,
               CASE
                   WHEN er.codice_prescrizione IS NULL THEN 'NON_CONFORME_SENZA_PRESCRIZIONE'
                   WHEN pr.data_prescrizione < pt.data_emissione OR pr.data_prescrizione > pt.data_scadenza THEN 'NON_CONFORME_PIANO_SCADUTO'
                   WHEN NOT EXISTS (
                       SELECT 1 FROM AUTORIZZAZIONE_REGIONALE ar
                       WHERE ar.codice_struttura = pt.codice_struttura
                         AND ar.principio_attivo = pt.principio_attivo
                         AND ar.codice_indicazione = pt.codice_indicazione
                         AND pt.data_emissione >= ar.data_inizio
                         AND (ar.data_fine IS NULL OR pt.data_emissione <= ar.data_fine)
                   ) THEN 'NON_CONFORME_STRUTTURA'
                   ELSE 'CONFORME'
               END AS stato_conformita
        FROM EROGAZIONE er
        JOIN FARMACO f ON f.codice_aic = er.codice_aic
        JOIN FARMACIA fm ON fm.id_farmacia = er.id_farmacia
        LEFT JOIN PRESCRIZIONE pr ON pr.codice_prescrizione = er.codice_prescrizione
        LEFT JOIN PIANO_TERAPEUTICO pt ON pt.codice_piano = pr.codice_piano
        LEFT JOIN PAZIENTE pz ON pz.codice_paziente = pt.codice_paziente
        LEFT JOIN STRUTTURA s ON s.codice_struttura = pt.codice_struttura
        LEFT JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione
    """)

    cur.execute("""
        CREATE VIEW V_TEMPI_RECEPIMENTO AS
        SELECT ar_atto.id_atto, ar_atto.protocollo, ar_atto.data_atto,
               det.numero_determina, det.data_determina, det.gu_numero, det.gu_data,
               dp.principio_attivo, ind.area_terapeutica,
               CAST(julianday(ar_atto.data_atto) - julianday(det.gu_data) AS INTEGER) AS giorni_gu_atto
        FROM ATTO_REGIONALE ar_atto
        JOIN DETERMINA_AIFA det ON det.id_determina = ar_atto.id_determina_recepita
        JOIN DETERMINA_PRINCIPIO dp ON dp.id_determina = det.id_determina
        LEFT JOIN INDICAZIONE ind ON LOWER(ind.principio_attivo) = LOWER(dp.principio_attivo)
        WHERE ar_atto.data_atto IS NOT NULL AND det.gu_data IS NOT NULL
    """)

    cur.execute("""
        CREATE VIEW V_FILIERA_FARMACO AS
        WITH ue_agg AS (
            SELECT principio_attivo,
                   COUNT(*) AS num_procedure_ema,
                   MIN(medicinale) AS medicinale_ema,
                   MIN(data_parere_chmp) AS data_parere_chmp,
                   MIN(data_decisione_ce) AS data_decisione_ce,
                   CASE
                       WHEN SUM(CASE WHEN esito_parere = 'Positivo' THEN 1 ELSE 0 END) > 0 THEN 'Positivo'
                       ELSE MAX(esito_parere)
                   END AS esito_ema
            FROM AUTORIZZAZIONE_UE
            GROUP BY principio_attivo
        ),
        det_agg AS (
            SELECT dp.principio_attivo,
                   COUNT(DISTINCT d.id_determina) AS num_determine_aifa,
                   MIN(dp.medicinale) AS medicinale_aifa,
                   MIN(d.data_determina) AS prima_data_determina,
                   MIN(d.gu_data) AS prima_gu_data,
                   CASE
                       WHEN SUM(CASE WHEN d.esito = 'Ammesso alla rimborsabilità' THEN 1 ELSE 0 END) > 0
                       THEN 'Ammesso alla rimborsabilità'
                       ELSE MAX(d.esito)
                   END AS esito_aifa
            FROM DETERMINA_PRINCIPIO dp
            JOIN DETERMINA_AIFA d ON d.id_determina = dp.id_determina
            GROUP BY dp.principio_attivo
        ),
        atti_unione AS (
            SELECT dp.principio_attivo, a.id_atto, a.data_atto
            FROM ATTO_REGIONALE a
            JOIN DETERMINA_PRINCIPIO dp ON dp.id_determina = a.id_determina_recepita
            UNION
            SELECT ar.principio_attivo, a.id_atto, a.data_atto
            FROM AUTORIZZAZIONE_REGIONALE ar
            JOIN ATTO_REGIONALE a ON a.id_atto = ar.id_atto
        ),
        atti_agg AS (
            SELECT principio_attivo,
                   COUNT(DISTINCT id_atto) AS num_atti_regionali,
                   MIN(data_atto) AS prima_data_atto
            FROM atti_unione
            GROUP BY principio_attivo
        ),
        ind_agg AS (
            SELECT principio_attivo,
                   MIN(area_terapeutica) AS area_terapeutica,
                   COUNT(*) AS num_indicazioni,
                   COUNT(DISTINCT codice_registro) AS num_registri_aifa
            FROM INDICAZIONE
            GROUP BY principio_attivo
        ),
        aic_agg AS (
            SELECT principio_attivo,
                   MIN(medicinale) AS medicinale_aic,
                   COUNT(*) AS num_confezioni_aic
            FROM FARMACO
            GROUP BY principio_attivo
        ),
        aut_agg AS (
            SELECT principio_attivo,
                   COUNT(DISTINCT CASE WHEN stato = 'ATTIVA' AND codice_struttura IS NOT NULL THEN codice_struttura END) AS num_strutture_attive,
                   COUNT(DISTINCT CASE WHEN codice_struttura IS NOT NULL THEN codice_struttura END) AS num_strutture_totali
            FROM AUTORIZZAZIONE_REGIONALE
            GROUP BY principio_attivo
        ),
        pt_agg AS (
            SELECT pt.principio_attivo,
                   COUNT(DISTINCT pt.codice_piano) AS num_piani,
                   COUNT(DISTINCT pt.codice_paziente) AS num_pazienti,
                   COUNT(DISTINCT pr.codice_prescrizione) AS num_prescrizioni,
                   COUNT(DISTINCT vf.codice_visita) AS num_visite_followup
            FROM PIANO_TERAPEUTICO pt
            LEFT JOIN PRESCRIZIONE pr ON pr.codice_piano = pt.codice_piano
            LEFT JOIN VISITA_FOLLOWUP vf ON vf.codice_piano = pt.codice_piano
            GROUP BY pt.principio_attivo
        ),
        er_agg AS (
            SELECT f.principio_attivo,
                   COUNT(er.codice_erogazione) AS num_erogazioni,
                   ROUND(COALESCE(SUM(er.costo_euro), 0), 2) AS spesa_totale_euro
            FROM FARMACO f
            JOIN EROGAZIONE er ON er.codice_aic = f.codice_aic
            GROUP BY f.principio_attivo
        )
        SELECT pa.principio_attivo,
               pa.codice_atc,
               COALESCE(aic.medicinale_aic, det.medicinale_aifa, ue.medicinale_ema) AS medicinale,
               ind.area_terapeutica,
               COALESCE(ue.num_procedure_ema, 0) AS num_procedure_ema,
               ue.data_parere_chmp,
               ue.esito_ema,
               ue.data_decisione_ce,
               COALESCE(det.num_determine_aifa, 0) AS num_determine_aifa,
               det.esito_aifa,
               det.prima_data_determina,
               det.prima_gu_data,
               COALESCE(atti.num_atti_regionali, 0) AS num_atti_regionali,
               atti.prima_data_atto,
               COALESCE(ind.num_indicazioni, 0) AS num_indicazioni,
               COALESCE(ind.num_registri_aifa, 0) AS num_registri_aifa,
               COALESCE(aic.num_confezioni_aic, 0) AS num_confezioni_aic,
               COALESCE(aut.num_strutture_attive, 0) AS num_strutture_attive,
               COALESCE(pt.num_piani, 0) AS num_piani,
               COALESCE(pt.num_pazienti, 0) AS num_pazienti,
               COALESCE(pt.num_prescrizioni, 0) AS num_prescrizioni,
               COALESCE(er.num_erogazioni, 0) AS num_erogazioni,
               COALESCE(er.spesa_totale_euro, 0) AS spesa_totale_euro,
               COALESCE(pt.num_visite_followup, 0) AS num_visite_followup,
               CASE
                   WHEN COALESCE(er.num_erogazioni, 0) > 0 OR COALESCE(pt.num_piani, 0) > 0 THEN 'In uso clinico'
                   WHEN COALESCE(aut.num_strutture_attive, 0) > 0 THEN 'Centri autorizzati (nessun piano)'
                   WHEN COALESCE(atti.num_atti_regionali, 0) > 0 THEN 'Recepito in Regione (senza centri attivi)'
                   WHEN det.esito_aifa = 'Ammesso alla rimborsabilità' THEN 'Ammesso AIFA (attesa recepimento)'
                   WHEN det.esito_aifa = 'Non ammesso alla rimborsabilità' THEN 'Non rimborsabile SSN (bocciato AIFA)'
                   WHEN COALESCE(ue.num_procedure_ema, 0) > 0 THEN 'Solo valutazione EMA'
                   ELSE 'Censito (senza iter EMA/AIFA)'
               END AS stato_filiera
        FROM PRINCIPIO_ATTIVO pa
        LEFT JOIN ue_agg ue ON ue.principio_attivo = pa.principio_attivo
        LEFT JOIN det_agg det ON det.principio_attivo = pa.principio_attivo
        LEFT JOIN atti_agg atti ON atti.principio_attivo = pa.principio_attivo
        LEFT JOIN ind_agg ind ON ind.principio_attivo = pa.principio_attivo
        LEFT JOIN aic_agg aic ON aic.principio_attivo = pa.principio_attivo
        LEFT JOIN aut_agg aut ON aut.principio_attivo = pa.principio_attivo
        LEFT JOIN pt_agg pt ON pt.principio_attivo = pa.principio_attivo
        LEFT JOIN er_agg er ON er.principio_attivo = pa.principio_attivo
    """)

    # Indici SQLite per performance della dashboard
    cur.execute("CREATE INDEX idx_aut_lkp ON AUTORIZZAZIONE_REGIONALE(codice_struttura, principio_attivo, codice_indicazione)")
    cur.execute("CREATE INDEX idx_pt_pz ON PIANO_TERAPEUTICO(codice_paziente)")
    cur.execute("CREATE INDEX idx_er_pr ON EROGAZIONE(codice_prescrizione)")
    cur.execute("CREATE INDEX idx_vf_pt ON VISITA_FOLLOWUP(codice_piano)")

    conn.commit()
    conn.close()


def run_query(sql_oracle, sql_sqlite=None, readonly=False, params=None):
    """
    Esegue una query SELECT sul DB attivo (Oracle o Preview SQLite).
    In modalità Oracle usa `health_readonly` quando `readonly=True`.
    """
    if oracle_available():
        import oracledb

        user = ORACLE_RO_USER if readonly else ORACLE_USER
        pwd = ORACLE_RO_PASSWORD if readonly else ORACLE_PASSWORD
        try:
            conn = oracledb.connect(user=user, password=pwd, dsn=ORACLE_DSN)
        except Exception:
            conn = oracledb.connect(user=ORACLE_USER, password=ORACLE_PASSWORD, dsn=ORACLE_DSN)
        try:
            df = pd.read_sql(sql_oracle, conn, params=params)
            df.columns = [c.lower() for c in df.columns]
            return df, "oracle"
        finally:
            conn.close()

    _ensure_preview_db()
    q = sql_sqlite or sql_oracle
    uri = f"file:{PREVIEW_DB}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        df = pd.read_sql_query(q, conn, params=params)
        df.columns = [c.lower() for c in df.columns]
        return df, "sqlite_preview"
    finally:
        conn.close()


def check_prescrivibilita(codice_struttura, principio_attivo, codice_indicazione=None, data_rif="2026-09-30"):
    """Invoca FN_VERIFICA_PRESCRIVIBILITA su Oracle o esegue logica equivalente in preview."""
    if oracle_available():
        import oracledb

        conn = oracledb.connect(user=ORACLE_USER, password=ORACLE_PASSWORD, dsn=ORACLE_DSN)
        try:
            cur = conn.cursor()
            dt = datetime.strptime(data_rif, "%Y-%m-%d").date()
            res = cur.callfunc("FN_VERIFICA_PRESCRIVIBILITA", oracledb.STRING, [codice_struttura, principio_attivo, codice_indicazione, dt])
            return res
        finally:
            conn.close()

    # Logica equivalente in preview
    det_df, _ = run_query(
        "",
        """
        SELECT d.esito
        FROM DETERMINA_AIFA d
        JOIN DETERMINA_PRINCIPIO dp ON dp.id_determina = d.id_determina
        WHERE LOWER(dp.principio_attivo) = LOWER(?)
        """,
        params=(principio_attivo,),
    )
    if det_df.empty or "Ammesso alla rimborsabilità" not in det_df["esito"].values:
        esito = det_df["esito"].iloc[0] if not det_df.empty else "Assente"
        return f'NON PRESCRIVIBILE: {principio_attivo} ha esito AIFA "{esito}" (non rimborsabile SSN).'

    ind_clause = "AND ar.codice_indicazione = ?" if codice_indicazione else ""
    params = [codice_struttura, principio_attivo] + ([codice_indicazione] if codice_indicazione else []) + [data_rif, data_rif]
    aut_df, _ = run_query(
        "",
        f"""
        SELECT COUNT(*) AS cnt
        FROM AUTORIZZAZIONE_REGIONALE ar
        WHERE ar.codice_struttura = ?
          AND LOWER(ar.principio_attivo) = LOWER(?)
          {ind_clause}
          AND ar.stato = 'ATTIVA'
          AND ? >= ar.data_inizio
          AND (ar.data_fine IS NULL OR ? <= ar.data_fine)
        """,
        params=params,
    )
    if aut_df["cnt"].iloc[0] == 0:
        return f"NON AUTORIZZATA: la struttura {codice_struttura} non dispone di autorizzazione regionale attiva per {principio_attivo} alla data {data_rif}."

    if codice_indicazione:
        reg_df, _ = run_query("", "SELECT codice_registro FROM INDICAZIONE WHERE codice_indicazione = ?", params=(codice_indicazione,))
        if not reg_df.empty and reg_df["codice_registro"].iloc[0]:
            cod_reg = reg_df["codice_registro"].iloc[0]
            ab_df, _ = run_query(
                "",
                "SELECT COUNT(*) AS cnt FROM ABILITAZIONE_REGISTRO WHERE codice_struttura = ? AND codice_registro = ?",
                params=(codice_struttura, cod_reg),
            )
            if ab_df["cnt"].iloc[0] == 0:
                return f"AUTORIZZAZIONE PARZIALE: struttura autorizzata dalla Regione ma non abilitata al registro AIFA {cod_reg}."

    return f"AUTORIZZATA: la struttura {codice_struttura} può prescrivere {principio_attivo} alla data {data_rif}."
