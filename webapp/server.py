"""
Backend Starlette per l'Osservatorio Regionale Farmaci Innovativi (Health AIFA).
Espone API REST JSON sopra app/db.py e app/llm_assistant.py e serve la SPA in webapp/static/.
"""

import math
import os
import sys
import time
from datetime import datetime
from starlette.applications import Starlette
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_DIR = os.path.join(BASE_DIR, "app")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

from db import check_prescrivibilita, oracle_available, run_query  # noqa: E402
from llm_assistant import generate_sql_with_llm, validate_readonly_sql  # noqa: E402

VALID_AREAS = {"Tutte", "Oncologia", "Ematologia", "Neurologia", "Immunologia"}
CACHE_TTL_SECONDS = 300.0
_CACHE: dict[tuple, tuple[float, object]] = {}


def _is_oracle() -> bool:
    return oracle_available()


def _clean_val(val):
    if val is None:
        return None
    if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
        return None
    if hasattr(val, "isoformat"):
        return val.isoformat()[:10]
    return val


def _df_records(df) -> list[dict]:
    if df is None or df.empty:
        return []
    records = []
    for row in df.to_dict(orient="records"):
        records.append({k: _clean_val(v) for k, v in row.items()})
    return records


def _cached(key: tuple, builder):
    now = time.time()
    hit = _CACHE.get(key)
    if hit and (now - hit[0]) < CACHE_TTL_SECONDS:
        return hit[1]
    val = builder()
    _CACHE[key] = (now, val)
    return val


def _sanitize_area(area: str | None) -> str:
    if not area or area not in VALID_AREAS:
        return "Tutte"
    return area


def _query(sql_oracle: str, sql_sqlite: str | None = None, readonly: bool = False, params=None):
    return run_query(sql_oracle, sql_sqlite, readonly=readonly, params=params)


def _area_clauses(area: str):
    if area == "Tutte":
        return "", "", []
    if _is_oracle():
        return "AND area_terapeutica = :1", "AND ind.area_terapeutica = :1", [area]
    return "AND area_terapeutica = ?", "AND ind.area_terapeutica = ?", (area,)


# -----------------------------------------------------------------------------
# Endpoint Handlers
# -----------------------------------------------------------------------------

async def index(request):
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


async def clear_cache(request):
    _CACHE.clear()
    return JSONResponse({"ok": True, "cleared": True})


async def api_meta(request):
    def build():
        ora = _is_oracle()
        df_str, _ = _query(
            "SELECT codice_struttura, denominazione, azienda_sanitaria, tipo_struttura, comune, provincia FROM STRUTTURA WHERE flag_territoriale_extra = 'N' ORDER BY denominazione",
            "SELECT codice_struttura, denominazione, azienda_sanitaria, tipo_struttura, comune, provincia FROM STRUTTURA WHERE flag_territoriale_extra = 'N' ORDER BY denominazione",
        )
        df_pa, _ = _query(
            "SELECT principio_attivo, codice_atc FROM PRINCIPIO_ATTIVO ORDER BY principio_attivo",
            "SELECT principio_attivo, codice_atc FROM PRINCIPIO_ATTIVO ORDER BY principio_attivo",
        )
        df_med, _ = _query(
            "SELECT m.codice_medico, m.cognome, m.nome, m.specializzazione, m.codice_struttura, s.denominazione AS struttura FROM MEDICO m JOIN STRUTTURA s ON s.codice_struttura = m.codice_struttura ORDER BY m.cognome, m.nome",
            "SELECT m.codice_medico, m.cognome, m.nome, m.specializzazione, m.codice_struttura, s.denominazione AS struttura FROM MEDICO m JOIN STRUTTURA s ON s.codice_struttura = m.codice_struttura ORDER BY m.cognome, m.nome",
        )
        return {
            "engine": "oracle" if ora else "sqlite_preview",
            "reference_date": "2026-09-30",
            "areas": ["Tutte", "Oncologia", "Ematologia", "Neurologia", "Immunologia"],
            "strutture": _df_records(df_str),
            "principi_attivi": _df_records(df_pa),
            "medici": _df_records(df_med),
        }

    return JSONResponse(_cached(("meta", _is_oracle()), build))


async def api_overview(request):
    area = _sanitize_area(request.query_params.get("area"))

    def build():
        ora = _is_oracle()
        area_v, area_ind, params = _area_clauses(area)

        if area == "Tutte":
            kpi_ora = """
                SELECT
                    (SELECT COUNT(DISTINCT codice_paziente) FROM PIANO_TERAPEUTICO) AS pazienti_terapia,
                    (SELECT COUNT(*) FROM PIANO_TERAPEUTICO) AS totale_piani,
                    (SELECT COUNT(*) FROM EROGAZIONE) AS totale_erogazioni,
                    (SELECT ROUND(SUM(costo_euro), 2) FROM EROGAZIONE) AS spesa_totale,
                    (SELECT COUNT(*) FROM PIANO_TERAPEUTICO WHERE data_scadenza BETWEEN DATE '2026-09-30' AND DATE '2026-10-30') AS piani_scad_30g,
                    (SELECT COUNT(*) FROM V_PIANI_CONFORMITA WHERE stato_conformita <> 'CONFORME') AS piani_non_conformi,
                    (SELECT COUNT(*) FROM V_EROGAZIONI_DETTAGLIO WHERE stato_conformita <> 'CONFORME') AS erogazioni_non_conformi
                FROM DUAL
            """
            kpi_sq = """
                SELECT
                    (SELECT COUNT(DISTINCT codice_paziente) FROM PIANO_TERAPEUTICO) AS pazienti_terapia,
                    (SELECT COUNT(*) FROM PIANO_TERAPEUTICO) AS totale_piani,
                    (SELECT COUNT(*) FROM EROGAZIONE) AS totale_erogazioni,
                    (SELECT ROUND(SUM(costo_euro), 2) FROM EROGAZIONE) AS spesa_totale,
                    (SELECT COUNT(*) FROM PIANO_TERAPEUTICO WHERE data_scadenza BETWEEN '2026-09-30' AND '2026-10-30') AS piani_scad_30g,
                    (SELECT COUNT(*) FROM V_PIANI_CONFORMITA WHERE stato_conformita <> 'CONFORME') AS piani_non_conformi,
                    (SELECT COUNT(*) FROM V_EROGAZIONI_DETTAGLIO WHERE stato_conformita <> 'CONFORME') AS erogazioni_non_conformi
            """
            k_row = _df_records(_query(kpi_ora, kpi_sq)[0])[0]
        else:
            p_arg = [area, area, area, area] if ora else (area, area, area, area)
            kpi_ora = """
                SELECT
                    (SELECT COUNT(DISTINCT pt.codice_paziente) FROM PIANO_TERAPEUTICO pt JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione WHERE ind.area_terapeutica = :1) AS pazienti_terapia,
                    (SELECT COUNT(*) FROM PIANO_TERAPEUTICO pt JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione WHERE ind.area_terapeutica = :2) AS totale_piani,
                    (SELECT COUNT(*) FROM V_EROGAZIONI_DETTAGLIO WHERE area_terapeutica = :3) AS totale_erogazioni,
                    (SELECT ROUND(COALESCE(SUM(costo_euro), 0), 2) FROM V_EROGAZIONI_DETTAGLIO WHERE area_terapeutica = :4) AS spesa_totale,
                    0 AS piani_scad_30g,
                    0 AS piani_non_conformi,
                    0 AS erogazioni_non_conformi
                FROM DUAL
            """
            kpi_sq = """
                SELECT
                    (SELECT COUNT(DISTINCT pt.codice_paziente) FROM PIANO_TERAPEUTICO pt JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione WHERE ind.area_terapeutica = ?) AS pazienti_terapia,
                    (SELECT COUNT(*) FROM PIANO_TERAPEUTICO pt JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione WHERE ind.area_terapeutica = ?) AS totale_piani,
                    (SELECT COUNT(*) FROM V_EROGAZIONI_DETTAGLIO WHERE area_terapeutica = ?) AS totale_erogazioni,
                    (SELECT ROUND(COALESCE(SUM(costo_euro), 0), 2) FROM V_EROGAZIONI_DETTAGLIO WHERE area_terapeutica = ?) AS spesa_totale,
                    (SELECT COUNT(*) FROM PIANO_TERAPEUTICO pt JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione WHERE ind.area_terapeutica = ? AND pt.data_scadenza BETWEEN '2026-09-30' AND '2026-10-30') AS piani_scad_30g,
                    (SELECT COUNT(*) FROM V_PIANI_CONFORMITA WHERE area_terapeutica = ? AND stato_conformita <> 'CONFORME') AS piani_non_conformi,
                    (SELECT COUNT(*) FROM V_EROGAZIONI_DETTAGLIO WHERE area_terapeutica = ? AND stato_conformita <> 'CONFORME') AS erogazioni_non_conformi
            """
            if not ora:
                p_arg = (area, area, area, area, area, area, area)
            k_row = _df_records(_query(kpi_ora, kpi_sq, params=p_arg)[0])[0]

        spark_ora = f"""
            SELECT TO_CHAR(data_erogazione, 'YYYY-MM') AS mese,
                   ROUND(SUM(costo_euro), 2) AS spesa_euro,
                   COUNT(*) AS erogazioni
            FROM V_EROGAZIONI_DETTAGLIO
            WHERE 1=1 {area_v}
            GROUP BY TO_CHAR(data_erogazione, 'YYYY-MM')
            ORDER BY mese DESC
            FETCH FIRST 12 ROWS ONLY
        """
        spark_sq = f"""
            SELECT strftime('%Y-%m', data_erogazione) AS mese,
                   ROUND(SUM(costo_euro), 2) AS spesa_euro,
                   COUNT(*) AS erogazioni
            FROM V_EROGAZIONI_DETTAGLIO
            WHERE 1=1 {area_v}
            GROUP BY strftime('%Y-%m', data_erogazione)
            ORDER BY mese DESC
            LIMIT 12
        """
        df_sp, _ = _query(spark_ora, spark_sq, params=params or None)
        spark_rows = _df_records(df_sp.sort_values("mese")) if not df_sp.empty else []

        q_asl = f"""
            SELECT pz.asl AS asl_residenza,
                   COUNT(DISTINCT pt.codice_paziente) AS pazienti_in_terapia,
                   COUNT(DISTINCT pt.codice_piano) AS totale_piani,
                   ROUND(COALESCE(SUM(er.costo_euro), 0), 2) AS spesa_totale_euro,
                   ROUND(COALESCE(SUM(er.costo_euro), 0) / NULLIF(COUNT(DISTINCT pt.codice_paziente), 0), 2) AS spesa_media_paziente
            FROM PAZIENTE pz
            JOIN PIANO_TERAPEUTICO pt ON pt.codice_paziente = pz.codice_paziente
            JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione
            LEFT JOIN PRESCRIZIONE pr ON pr.codice_piano = pt.codice_piano
            LEFT JOIN EROGAZIONE er ON er.codice_prescrizione = pr.codice_prescrizione
            WHERE 1=1 {area_ind}
            GROUP BY pz.asl
            ORDER BY spesa_totale_euro DESC
        """
        df_asl, _ = _query(q_asl, q_asl, params=params or None)

        q_str = f"""
            SELECT s.codice_struttura,
                   s.denominazione,
                   s.azienda_sanitaria,
                   s.tipo_struttura,
                   s.comune,
                   s.provincia,
                   COUNT(DISTINCT pt.codice_paziente) AS pazienti_in_terapia,
                   COUNT(DISTINCT pt.codice_piano) AS totale_piani,
                   ROUND(COALESCE(SUM(er.costo_euro), 0), 2) AS spesa_totale_euro,
                   ROUND(COALESCE(SUM(er.costo_euro), 0) / NULLIF(COUNT(DISTINCT pt.codice_paziente), 0), 2) AS spesa_media_paziente
            FROM STRUTTURA s
            JOIN PIANO_TERAPEUTICO pt ON pt.codice_struttura = s.codice_struttura
            JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione
            LEFT JOIN PRESCRIZIONE pr ON pr.codice_piano = pt.codice_piano
            LEFT JOIN EROGAZIONE er ON er.codice_prescrizione = pr.codice_prescrizione
            WHERE 1=1 {area_ind}
            GROUP BY s.codice_struttura, s.denominazione, s.azienda_sanitaria, s.tipo_struttura, s.comune, s.provincia
            ORDER BY spesa_totale_euro DESC
        """
        df_str, _ = _query(q_str, q_str, params=params or None)

        return {
            "area": area,
            "kpis": {**k_row, "sparkline_spesa_mensile": spark_rows},
            "asl_summary": _df_records(df_asl),
            "top_strutture": _df_records(df_str),
        }

    return JSONResponse(_cached(("overview", area, _is_oracle()), build))


async def api_struttura_detail(request):
    codice = request.path_params["codice"]
    ora = _is_oracle()
    p = [codice] if ora else (codice,)

    df_info, _ = _query(
        "SELECT * FROM STRUTTURA WHERE codice_struttura = :1",
        "SELECT * FROM STRUTTURA WHERE codice_struttura = ?",
        params=p,
    )
    if df_info.empty:
        return JSONResponse({"error": f"Struttura {codice} non trovata"}, status_code=404)

    df_kpi, _ = _query(
        """
        SELECT COUNT(DISTINCT pt.codice_paziente) AS pazienti,
               COUNT(DISTINCT pt.codice_piano) AS piani,
               ROUND(COALESCE(SUM(er.costo_euro), 0), 2) AS spesa_totale
        FROM PIANO_TERAPEUTICO pt
        LEFT JOIN PRESCRIZIONE pr ON pr.codice_piano = pt.codice_piano
        LEFT JOIN EROGAZIONE er ON er.codice_prescrizione = pr.codice_prescrizione
        WHERE pt.codice_struttura = :1
        """,
        """
        SELECT COUNT(DISTINCT pt.codice_paziente) AS pazienti,
               COUNT(DISTINCT pt.codice_piano) AS piani,
               ROUND(COALESCE(SUM(er.costo_euro), 0), 2) AS spesa_totale
        FROM PIANO_TERAPEUTICO pt
        LEFT JOIN PRESCRIZIONE pr ON pr.codice_piano = pt.codice_piano
        LEFT JOIN EROGAZIONE er ON er.codice_prescrizione = pr.codice_prescrizione
        WHERE pt.codice_struttura = ?
        """,
        params=p,
    )

    df_aut, _ = _query(
        """
        SELECT ar.principio_attivo, ar.codice_indicazione, ind.area_terapeutica,
               ar.data_inizio, ar.data_fine, ar.stato, atto.protocollo
        FROM AUTORIZZAZIONE_REGIONALE ar
        JOIN INDICAZIONE ind ON ind.codice_indicazione = ar.codice_indicazione
        JOIN ATTO_REGIONALE atto ON atto.id_atto = ar.id_atto
        WHERE ar.codice_struttura = :1
        ORDER BY ar.stato ASC, ar.principio_attivo ASC
        """,
        """
        SELECT ar.principio_attivo, ar.codice_indicazione, ind.area_terapeutica,
               ar.data_inizio, ar.data_fine, ar.stato, atto.protocollo
        FROM AUTORIZZAZIONE_REGIONALE ar
        JOIN INDICAZIONE ind ON ind.codice_indicazione = ar.codice_indicazione
        JOIN ATTO_REGIONALE atto ON atto.id_atto = ar.id_atto
        WHERE ar.codice_struttura = ?
        ORDER BY ar.stato ASC, ar.principio_attivo ASC
        """,
        params=p,
    )

    df_med, _ = _query(
        """
        SELECT m.codice_medico, m.cognome, m.nome, m.specializzazione,
               COUNT(amr.codice_registro) AS num_registri
        FROM MEDICO m
        LEFT JOIN ABILITAZIONE_MEDICO_REGISTRO amr ON amr.codice_medico = m.codice_medico
        WHERE m.codice_struttura = :1
        GROUP BY m.codice_medico, m.cognome, m.nome, m.specializzazione
        ORDER BY m.cognome, m.nome
        """,
        """
        SELECT m.codice_medico, m.cognome, m.nome, m.specializzazione,
               COUNT(amr.codice_registro) AS num_registri
        FROM MEDICO m
        LEFT JOIN ABILITAZIONE_MEDICO_REGISTRO amr ON amr.codice_medico = m.codice_medico
        WHERE m.codice_struttura = ?
        GROUP BY m.codice_medico, m.cognome, m.nome, m.specializzazione
        ORDER BY m.cognome, m.nome
        """,
        params=p,
    )

    df_reg, _ = _query(
        """
        SELECT DISTINCT ra.codice_registro, ra.nome_registro, ab.data_abilitazione
        FROM ABILITAZIONE_REGISTRO ab
        JOIN REGISTRO_AIFA ra ON ra.codice_registro = ab.codice_registro
        WHERE ab.codice_struttura = :1
        ORDER BY ra.codice_registro
        """,
        """
        SELECT DISTINCT ra.codice_registro, ra.nome_registro, ab.data_abilitazione
        FROM ABILITAZIONE_REGISTRO ab
        JOIN REGISTRO_AIFA ra ON ra.codice_registro = ab.codice_registro
        WHERE ab.codice_struttura = ?
        ORDER BY ra.codice_registro
        """,
        params=p,
    )

    return JSONResponse({
        "struttura": _df_records(df_info)[0],
        "kpi": _df_records(df_kpi)[0],
        "autorizzazioni": _df_records(df_aut),
        "medici": _df_records(df_med),
        "registri_aifa": _df_records(df_reg),
    })


async def api_spending(request):
    area = _sanitize_area(request.query_params.get("area"))

    def build():
        area_v, _, params = _area_clauses(area)

        q_area = """
            SELECT COALESCE(area_terapeutica, 'Non associata a piano') AS area_terapeutica,
                   COUNT(*) AS num_erogazioni,
                   SUM(confezioni) AS totale_confezioni,
                   ROUND(SUM(costo_euro), 2) AS spesa_totale_euro
            FROM V_EROGAZIONI_DETTAGLIO
            GROUP BY COALESCE(area_terapeutica, 'Non associata a piano')
            ORDER BY spesa_totale_euro DESC
        """
        df_area, _ = _query(q_area, q_area)
        if not df_area.empty:
            tot_a = df_area["spesa_totale_euro"].sum()
            df_area["quota_pct"] = (100 * df_area["spesa_totale_euro"] / tot_a).round(2)

        q_pa = f"""
            SELECT principio_attivo,
                   COUNT(*) AS num_erogazioni,
                   SUM(confezioni) AS totale_confezioni,
                   ROUND(SUM(costo_euro), 2) AS spesa_totale_euro
            FROM V_EROGAZIONI_DETTAGLIO
            WHERE 1=1 {area_v}
            GROUP BY principio_attivo
            ORDER BY spesa_totale_euro DESC
        """
        df_pa, _ = _query(q_pa, q_pa, params=params or None)
        if not df_pa.empty:
            tot_p = df_pa["spesa_totale_euro"].sum()
            df_pa["quota_pct"] = (100 * df_pa["spesa_totale_euro"] / tot_p).round(2)
            df_pa["quota_cumulativa_pct"] = df_pa["quota_pct"].cumsum().round(2)

        q_tr_ora = f"""
            SELECT TO_CHAR(data_erogazione, 'YYYY-MM') AS anno_mese,
                   canale,
                   COUNT(*) AS num_erogazioni,
                   ROUND(SUM(costo_euro), 2) AS spesa_euro
            FROM V_EROGAZIONI_DETTAGLIO
            WHERE 1=1 {area_v}
            GROUP BY TO_CHAR(data_erogazione, 'YYYY-MM'), canale
            ORDER BY anno_mese
        """
        q_tr_sq = f"""
            SELECT strftime('%Y-%m', data_erogazione) AS anno_mese,
                   canale,
                   COUNT(*) AS num_erogazioni,
                   ROUND(SUM(costo_euro), 2) AS spesa_euro
            FROM V_EROGAZIONI_DETTAGLIO
            WHERE 1=1 {area_v}
            GROUP BY strftime('%Y-%m', data_erogazione), canale
            ORDER BY anno_mese
        """
        df_tr, _ = _query(q_tr_ora, q_tr_sq, params=params or None)
        monthly = []
        if not df_tr.empty:
            piv = df_tr.pivot(index="anno_mese", columns="canale", values="spesa_euro").fillna(0).reset_index().sort_values("anno_mese")
            for _, row in piv.iterrows():
                dd = round(float(row.get("Distribuzione diretta", 0.0)), 2)
                dpc = round(float(row.get("Distribuzione per conto", 0.0)), 2)
                monthly.append({
                    "anno_mese": row["anno_mese"],
                    "distribuzione_diretta": dd,
                    "distribuzione_per_conto": dpc,
                    "totale": round(dd + dpc, 2),
                })

        return {
            "area": area,
            "by_area": _df_records(df_area),
            "pareto_principi": _df_records(df_pa),
            "monthly_trend": monthly,
        }

    return JSONResponse(_cached(("spending", area, _is_oracle()), build))


async def api_principio_detail(request):
    nome = request.path_params["nome"]
    ora = _is_oracle()
    p = [nome] if ora else (nome,)

    df_pa, _ = _query(
        "SELECT * FROM PRINCIPIO_ATTIVO WHERE LOWER(principio_attivo) = LOWER(:1)",
        "SELECT * FROM PRINCIPIO_ATTIVO WHERE LOWER(principio_attivo) = LOWER(?)",
        params=p,
    )
    if df_pa.empty:
        return JSONResponse({"error": f"Principio attivo {nome} non trovato"}, status_code=404)
    canon_name = df_pa["principio_attivo"].iloc[0]

    df_ue, _ = _query(
        "SELECT numero_procedura_ema, medicinale, data_parere_chmp, esito_parere, data_decisione_ce, indicazione_approvata FROM AUTORIZZAZIONE_UE WHERE LOWER(principio_attivo) = LOWER(:1)",
        "SELECT numero_procedura_ema, medicinale, data_parere_chmp, esito_parere, data_decisione_ce, indicazione_approvata FROM AUTORIZZAZIONE_UE WHERE LOWER(principio_attivo) = LOWER(?)",
        params=p,
    )
    df_det, _ = _query(
        """
        SELECT d.numero_determina, d.data_determina, d.tipo_provvedimento, d.esito, d.classe,
               d.regime_fornitura, d.flag_registro_monitoraggio, d.gu_numero, d.gu_data, dp.medicinale
        FROM DETERMINA_AIFA d
        JOIN DETERMINA_PRINCIPIO dp ON dp.id_determina = d.id_determina
        WHERE LOWER(dp.principio_attivo) = LOWER(:1)
        ORDER BY d.data_determina DESC
        """,
        """
        SELECT d.numero_determina, d.data_determina, d.tipo_provvedimento, d.esito, d.classe,
               d.regime_fornitura, d.flag_registro_monitoraggio, d.gu_numero, d.gu_data, dp.medicinale
        FROM DETERMINA_AIFA d
        JOIN DETERMINA_PRINCIPIO dp ON dp.id_determina = d.id_determina
        WHERE LOWER(dp.principio_attivo) = LOWER(?)
        ORDER BY d.data_determina DESC
        """,
        params=p,
    )
    df_ind, _ = _query(
        "SELECT codice_indicazione, descrizione, area_terapeutica, codice_registro FROM INDICAZIONE WHERE LOWER(principio_attivo) = LOWER(:1)",
        "SELECT codice_indicazione, descrizione, area_terapeutica, codice_registro FROM INDICAZIONE WHERE LOWER(principio_attivo) = LOWER(?)",
        params=p,
    )
    df_farm, _ = _query(
        "SELECT codice_aic, medicinale, confezione, classe, regime_fornitura, modalita_erogazione FROM FARMACO WHERE LOWER(principio_attivo) = LOWER(:1)",
        "SELECT codice_aic, medicinale, confezione, classe, regime_fornitura, modalita_erogazione FROM FARMACO WHERE LOWER(principio_attivo) = LOWER(?)",
        params=p,
    )
    df_spesa, _ = _query(
        "SELECT COUNT(*) AS erogazioni, ROUND(COALESCE(SUM(costo_euro), 0), 2) AS spesa_totale FROM V_EROGAZIONI_DETTAGLIO WHERE LOWER(principio_attivo) = LOWER(:1)",
        "SELECT COUNT(*) AS erogazioni, ROUND(COALESCE(SUM(costo_euro), 0), 2) AS spesa_totale FROM V_EROGAZIONI_DETTAGLIO WHERE LOWER(principio_attivo) = LOWER(?)",
        params=p,
    )
    df_auth, _ = _query(
        "SELECT COUNT(DISTINCT codice_struttura) AS strutture_autorizzate FROM AUTORIZZAZIONE_REGIONALE WHERE LOWER(principio_attivo) = LOWER(:1) AND stato = 'ATTIVA' AND codice_struttura IS NOT NULL",
        "SELECT COUNT(DISTINCT codice_struttura) AS strutture_autorizzate FROM AUTORIZZAZIONE_REGIONALE WHERE LOWER(principio_attivo) = LOWER(?) AND stato = 'ATTIVA' AND codice_struttura IS NOT NULL",
        params=p,
    )

    return JSONResponse({
        "principio_attivo": canon_name,
        "codice_atc": _clean_val(df_pa["codice_atc"].iloc[0]),
        "spesa": _df_records(df_spesa)[0],
        "strutture_autorizzate": int(df_auth["strutture_autorizzate"].iloc[0]),
        "autorizzazioni_ue": _df_records(df_ue),
        "determine_aifa": _df_records(df_det),
        "indicazioni": _df_records(df_ind),
        "confezioni_aic": _df_records(df_farm),
    })


async def api_compliance(request):
    area = _sanitize_area(request.query_params.get("area"))

    def build():
        area_v, area_ind, params = _area_clauses(area)

        q_scad_ora = f"""
            SELECT CASE
                       WHEN pt.data_scadenza BETWEEN DATE '2026-09-30' AND DATE '2026-10-30' THEN 'Entro 30 giorni'
                       WHEN pt.data_scadenza BETWEEN DATE '2026-10-31' AND DATE '2026-11-29' THEN '31-60 giorni'
                       ELSE '61-90 giorni'
                   END AS fascia_scadenza,
                   COUNT(*) AS num_piani,
                   COUNT(DISTINCT pt.codice_paziente) AS pazienti_coinvolti
            FROM PIANO_TERAPEUTICO pt
            JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione
            WHERE pt.data_scadenza BETWEEN DATE '2026-09-30' AND DATE '2026-12-29' {area_ind}
            GROUP BY CASE
                       WHEN pt.data_scadenza BETWEEN DATE '2026-09-30' AND DATE '2026-10-30' THEN 'Entro 30 giorni'
                       WHEN pt.data_scadenza BETWEEN DATE '2026-10-31' AND DATE '2026-11-29' THEN '31-60 giorni'
                       ELSE '61-90 giorni'
                   END
            ORDER BY MIN(pt.data_scadenza)
        """
        q_scad_sq = f"""
            SELECT CASE
                       WHEN pt.data_scadenza BETWEEN '2026-09-30' AND '2026-10-30' THEN 'Entro 30 giorni'
                       WHEN pt.data_scadenza BETWEEN '2026-10-31' AND '2026-11-29' THEN '31-60 giorni'
                       ELSE '61-90 giorni'
                   END AS fascia_scadenza,
                   COUNT(*) AS num_piani,
                   COUNT(DISTINCT pt.codice_paziente) AS pazienti_coinvolti
            FROM PIANO_TERAPEUTICO pt
            JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione
            WHERE pt.data_scadenza BETWEEN '2026-09-30' AND '2026-12-29' {area_ind}
            GROUP BY fascia_scadenza
            ORDER BY MIN(pt.data_scadenza)
        """
        df_scad, _ = _query(q_scad_ora, q_scad_sq, params=params or None)

        q_exp_list_ora = f"""
            SELECT pt.codice_piano, pt.codice_paziente, pt.principio_attivo,
                   s.denominazione AS struttura, pt.data_emissione, pt.data_scadenza
            FROM PIANO_TERAPEUTICO pt
            JOIN STRUTTURA s ON s.codice_struttura = pt.codice_struttura
            JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione
            WHERE pt.data_scadenza BETWEEN DATE '2026-09-30' AND DATE '2026-10-30' {area_ind}
            ORDER BY pt.data_scadenza ASC
            FETCH FIRST 50 ROWS ONLY
        """
        q_exp_list_sq = f"""
            SELECT pt.codice_piano, pt.codice_paziente, pt.principio_attivo,
                   s.denominazione AS struttura, pt.data_emissione, pt.data_scadenza
            FROM PIANO_TERAPEUTICO pt
            JOIN STRUTTURA s ON s.codice_struttura = pt.codice_struttura
            JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione
            WHERE pt.data_scadenza BETWEEN '2026-09-30' AND '2026-10-30' {area_ind}
            ORDER BY pt.data_scadenza ASC
            LIMIT 50
        """
        df_exp_list, _ = _query(q_exp_list_ora, q_exp_list_sq, params=params or None)

        q_nc_asl = f"""
            SELECT asl_residenza,
                   COUNT(DISTINCT codice_piano) AS totale_piani,
                   COUNT(DISTINCT CASE WHEN stato_conformita <> 'CONFORME' THEN codice_piano END) AS piani_non_conformi,
                   ROUND(100.0 * COUNT(DISTINCT CASE WHEN stato_conformita <> 'CONFORME' THEN codice_piano END) / NULLIF(COUNT(DISTINCT codice_piano), 0), 2) AS pct_non_conformi
            FROM V_PIANI_CONFORMITA
            WHERE 1=1 {area_v}
            GROUP BY asl_residenza
            ORDER BY pct_non_conformi DESC
        """
        df_nc_asl, _ = _query(q_nc_asl, q_nc_asl, params=params or None)

        q_nc_str = f"""
            SELECT codice_struttura, struttura_denominazione,
                   COUNT(*) AS totale_piani,
                   SUM(CASE WHEN stato_conformita <> 'CONFORME' THEN 1 ELSE 0 END) AS piani_non_conformi,
                   ROUND(100.0 * SUM(CASE WHEN stato_conformita <> 'CONFORME' THEN 1 ELSE 0 END) / COUNT(*), 2) AS pct_non_conformi
            FROM V_PIANI_CONFORMITA
            WHERE 1=1 {area_v}
            GROUP BY codice_struttura, struttura_denominazione
            HAVING SUM(CASE WHEN stato_conformita <> 'CONFORME' THEN 1 ELSE 0 END) > 0
            ORDER BY piani_non_conformi DESC
        """
        df_nc_str, _ = _query(q_nc_str, q_nc_str, params=params or None)

        q_nc_pt = f"""
            SELECT codice_piano, codice_paziente, codice_struttura, struttura_denominazione,
                   principio_attivo, codice_indicazione, data_emissione, data_scadenza, stato_conformita
            FROM V_PIANI_CONFORMITA
            WHERE stato_conformita <> 'CONFORME' {area_v}
            ORDER BY data_emissione DESC
        """
        df_nc_pt, _ = _query(q_nc_pt, q_nc_pt, params=params or None)

        q_er_nc = f"""
            SELECT codice_erogazione, codice_prescrizione_raw, data_erogazione, principio_attivo,
                   costo_euro, nome_farmacia, codice_paziente, stato_conformita
            FROM V_EROGAZIONI_DETTAGLIO
            WHERE stato_conformita <> 'CONFORME' {area_v}
            ORDER BY data_erogazione DESC
        """
        df_er_nc, _ = _query(q_er_nc, q_er_nc, params=params or None)

        return {
            "area": area,
            "expiring_buckets": _df_records(df_scad),
            "expiring_30d_list": _df_records(df_exp_list),
            "non_compliant_by_asl": _df_records(df_nc_asl),
            "non_compliant_by_struttura": _df_records(df_nc_str),
            "non_compliant_piani": _df_records(df_nc_pt),
            "anomalous_erogazioni": _df_records(df_er_nc),
        }

    return JSONResponse(_cached(("compliance", area, _is_oracle()), build))


async def api_regulatory(request):
    area = _sanitize_area(request.query_params.get("area"))

    def build():
        area_v, _, params = _area_clauses(area)

        q_tempi = f"""
            SELECT COALESCE(area_terapeutica, 'Altro') AS area_terapeutica,
                   COUNT(DISTINCT id_atto) AS atti_analizzati,
                   ROUND(AVG(giorni_gu_atto), 1) AS media_giorni,
                   MIN(giorni_gu_atto) AS min_giorni,
                   MAX(giorni_gu_atto) AS max_giorni
            FROM V_TEMPI_RECEPIMENTO
            WHERE giorni_gu_atto >= 0 {area_v}
            GROUP BY COALESCE(area_terapeutica, 'Altro')
            ORDER BY media_giorni DESC
        """
        df_tempi, _ = _query(q_tempi, q_tempi, params=params or None)

        q_align_sq = """
            WITH auth_reg AS (
                SELECT DISTINCT ar.codice_struttura, ind.codice_registro
                FROM AUTORIZZAZIONE_REGIONALE ar
                JOIN INDICAZIONE ind ON ind.codice_indicazione = ar.codice_indicazione
                WHERE ar.codice_struttura IS NOT NULL AND ar.stato = 'ATTIVA' AND ind.codice_registro IS NOT NULL
            ),
            ab_reg AS (SELECT DISTINCT codice_struttura, codice_registro FROM ABILITAZIONE_REGISTRO),
            unione AS (
                SELECT CASE WHEN b.codice_struttura IS NOT NULL THEN 'Allineata (Regione + Registro)' ELSE 'Solo Regione' END AS stato
                FROM auth_reg a LEFT JOIN ab_reg b ON a.codice_struttura = b.codice_struttura AND a.codice_registro = b.codice_registro
                UNION ALL
                SELECT 'Solo Registro AIFA' AS stato
                FROM ab_reg b LEFT JOIN auth_reg a ON a.codice_struttura = b.codice_struttura AND a.codice_registro = b.codice_registro
                WHERE a.codice_struttura IS NULL
            )
            SELECT stato, COUNT(*) AS coppie FROM unione GROUP BY stato
        """
        q_align_ora = """
            WITH auth_reg AS (
                SELECT DISTINCT ar.codice_struttura, ind.codice_registro
                FROM AUTORIZZAZIONE_REGIONALE ar
                JOIN INDICAZIONE ind ON ind.codice_indicazione = ar.codice_indicazione
                WHERE ar.codice_struttura IS NOT NULL AND ar.stato = 'ATTIVA' AND ind.codice_registro IS NOT NULL
            ),
            ab_reg AS (SELECT DISTINCT codice_struttura, codice_registro FROM ABILITAZIONE_REGISTRO)
            SELECT CASE
                       WHEN a.codice_struttura IS NOT NULL AND b.codice_struttura IS NOT NULL THEN 'Allineata (Regione + Registro)'
                       WHEN a.codice_struttura IS NOT NULL AND b.codice_struttura IS NULL THEN 'Solo Regione'
                       ELSE 'Solo Registro AIFA'
                   END AS stato,
                   COUNT(*) AS coppie
            FROM auth_reg a
            FULL OUTER JOIN ab_reg b ON a.codice_struttura = b.codice_struttura AND a.codice_registro = b.codice_registro
            GROUP BY CASE
                       WHEN a.codice_struttura IS NOT NULL AND b.codice_struttura IS NOT NULL THEN 'Allineata (Regione + Registro)'
                       WHEN a.codice_struttura IS NOT NULL AND b.codice_struttura IS NULL THEN 'Solo Regione'
                       ELSE 'Solo Registro AIFA'
                   END
        """
        df_align, _ = _query(q_align_ora, q_align_sq)

        q_atti = """
            SELECT a.id_atto,
                   a.protocollo,
                   a.data_atto,
                   a.tipo_atto,
                   a.oggetto,
                   d.numero_determina,
                   a_sost.protocollo AS protocollo_sostituito,
                   a_rich.protocollo AS protocollo_richiamato,
                   a.file_origine,
                   (SELECT COUNT(*) FROM TESTO_ATTO t WHERE t.id_atto = a.id_atto) AS num_pagine_testo,
                   (SELECT COUNT(*) FROM AUTORIZZAZIONE_REGIONALE ar WHERE ar.id_atto = a.id_atto) AS num_centri_autorizzati
            FROM ATTO_REGIONALE a
            LEFT JOIN DETERMINA_AIFA d ON d.id_determina = a.id_determina_recepita
            LEFT JOIN ATTO_REGIONALE a_sost ON a_sost.id_atto = a.id_atto_sostituito
            LEFT JOIN ATTO_REGIONALE a_rich ON a_rich.id_atto = a.id_atto_richiamato
            ORDER BY CASE WHEN a.data_atto IS NULL THEN 1 ELSE 0 END, a.data_atto DESC, a.id_atto DESC
        """
        df_atti, _ = _query(q_atti, q_atti)

        return {
            "area": area,
            "reception_times": _df_records(df_tempi),
            "registry_alignment": _df_records(df_align),
            "atti_regionali": _df_records(df_atti),
        }

    return JSONResponse(_cached(("regulatory", area, _is_oracle()), build))


async def api_atto_detail(request):
    id_atto = int(request.path_params["id_atto"])
    ora = _is_oracle()
    p = [id_atto] if ora else (id_atto,)

    df_atto, _ = _query(
        """
        SELECT a.*, d.numero_determina, d.data_determina, d.tipo_provvedimento, d.esito, d.gu_numero, d.gu_data,
               a_sost.protocollo AS protocollo_sostituito, a_rich.protocollo AS protocollo_richiamato
        FROM ATTO_REGIONALE a
        LEFT JOIN DETERMINA_AIFA d ON d.id_determina = a.id_determina_recepita
        LEFT JOIN ATTO_REGIONALE a_sost ON a_sost.id_atto = a.id_atto_sostituito
        LEFT JOIN ATTO_REGIONALE a_rich ON a_rich.id_atto = a.id_atto_richiamato
        WHERE a.id_atto = :1
        """,
        """
        SELECT a.*, d.numero_determina, d.data_determina, d.tipo_provvedimento, d.esito, d.gu_numero, d.gu_data,
               a_sost.protocollo AS protocollo_sostituito, a_rich.protocollo AS protocollo_richiamato
        FROM ATTO_REGIONALE a
        LEFT JOIN DETERMINA_AIFA d ON d.id_determina = a.id_determina_recepita
        LEFT JOIN ATTO_REGIONALE a_sost ON a_sost.id_atto = a.id_atto_sostituito
        LEFT JOIN ATTO_REGIONALE a_rich ON a_rich.id_atto = a.id_atto_richiamato
        WHERE a.id_atto = ?
        """,
        params=p,
    )
    if df_atto.empty:
        return JSONResponse({"error": f"Atto ID {id_atto} non trovato"}, status_code=404)

    df_pages, _ = _query(
        "SELECT pagina, testo FROM TESTO_ATTO WHERE id_atto = :1 ORDER BY pagina ASC",
        "SELECT pagina, testo FROM TESTO_ATTO WHERE id_atto = ? ORDER BY pagina ASC",
        params=p,
    )
    df_centri, _ = _query(
        """
        SELECT ar.codice_struttura, COALESCE(s.denominazione, ar.denominazione_raw) AS struttura,
               ar.principio_attivo, ar.codice_indicazione, ar.data_inizio, ar.data_fine, ar.stato
        FROM AUTORIZZAZIONE_REGIONALE ar
        LEFT JOIN STRUTTURA s ON s.codice_struttura = ar.codice_struttura
        WHERE ar.id_atto = :1
        ORDER BY struttura, ar.principio_attivo
        """,
        """
        SELECT ar.codice_struttura, COALESCE(s.denominazione, ar.denominazione_raw) AS struttura,
               ar.principio_attivo, ar.codice_indicazione, ar.data_inizio, ar.data_fine, ar.stato
        FROM AUTORIZZAZIONE_REGIONALE ar
        LEFT JOIN STRUTTURA s ON s.codice_struttura = ar.codice_struttura
        WHERE ar.id_atto = ?
        ORDER BY struttura, ar.principio_attivo
        """,
        params=p,
    )

    return JSONResponse({
        "atto": _df_records(df_atto)[0],
        "pagine": _df_records(df_pages),
        "centri_autorizzati": _df_records(df_centri),
    })


async def api_indicazioni(request):
    pa = request.query_params.get("principio_attivo", "")
    ora = _is_oracle()
    p = [pa] if ora else (pa,)
    df_ind, _ = _query(
        "SELECT codice_indicazione, descrizione, area_terapeutica, codice_registro FROM INDICAZIONE WHERE LOWER(principio_attivo) = LOWER(:1) ORDER BY codice_indicazione",
        "SELECT codice_indicazione, descrizione, area_terapeutica, codice_registro FROM INDICAZIONE WHERE LOWER(principio_attivo) = LOWER(?) ORDER BY codice_indicazione",
        params=p,
    )
    df_farm, _ = _query(
        "SELECT codice_aic, medicinale, confezione FROM FARMACO WHERE LOWER(principio_attivo) = LOWER(:1) ORDER BY codice_aic",
        "SELECT codice_aic, medicinale, confezione FROM FARMACO WHERE LOWER(principio_attivo) = LOWER(?) ORDER BY codice_aic",
        params=p,
    )
    return JSONResponse({
        "indicazioni": _df_records(df_ind),
        "confezioni": _df_records(df_farm),
    })


async def api_simulate(request):
    body = await request.json()
    mode = body.get("mode", "prescrivibilita")
    ora = _is_oracle()

    if mode == "prescrivibilita":
        cs = body.get("codice_struttura", "STR001")
        pa = body.get("principio_attivo", "ibrutinib")
        ind = body.get("codice_indicazione") or None
        dt = body.get("data_rif") or "2026-09-30"
        msg = check_prescrivibilita(cs, pa, ind, dt)
        status = "ok" if msg.startswith("AUTORIZZATA:") else ("partial" if msg.startswith("AUTORIZZAZIONE PARZIALE") else "blocked")

        # Costruiamo la checklist dettagliata dei 3 controlli
        p_pa = [pa] if ora else (pa,)
        det_df, _ = _query(
            "SELECT d.esito, d.numero_determina, d.data_determina FROM DETERMINA_AIFA d JOIN DETERMINA_PRINCIPIO dp ON dp.id_determina = d.id_determina WHERE LOWER(dp.principio_attivo) = LOWER(:1)",
            "SELECT d.esito, d.numero_determina, d.data_determina FROM DETERMINA_AIFA d JOIN DETERMINA_PRINCIPIO dp ON dp.id_determina = d.id_determina WHERE LOWER(dp.principio_attivo) = LOWER(?)",
            params=p_pa,
        )
        det_ok = not det_df.empty and "Ammesso alla rimborsabilità" in det_df["esito"].values

        p_aut = [cs, pa, dt, dt] if ora else (cs, pa, dt, dt)
        ind_sql = "AND ar.codice_indicazione = :5" if (ind and ora) else ("AND ar.codice_indicazione = ?" if ind else "")
        if ind:
            p_aut = [cs, pa, dt, dt, ind] if ora else (cs, pa, dt, dt, ind)
        aut_df, _ = _query(
            f"SELECT COUNT(*) AS cnt FROM AUTORIZZAZIONE_REGIONALE ar WHERE ar.codice_struttura = :1 AND LOWER(ar.principio_attivo) = LOWER(:2) AND ar.stato = 'ATTIVA' AND :3 >= ar.data_inizio AND (ar.data_fine IS NULL OR :4 <= ar.data_fine) {ind_sql}",
            f"SELECT COUNT(*) AS cnt FROM AUTORIZZAZIONE_REGIONALE ar WHERE ar.codice_struttura = ? AND LOWER(ar.principio_attivo) = LOWER(?) AND ar.stato = 'ATTIVA' AND ? >= ar.data_inizio AND (ar.data_fine IS NULL OR ? <= ar.data_fine) {ind_sql}",
            params=p_aut,
        )
        aut_ok = int(aut_df["cnt"].iloc[0]) > 0

        reg_ok = True
        reg_note = "Non richiesto per questa selezione"
        if ind:
            r_df, _ = _query(
                "SELECT codice_registro FROM INDICAZIONE WHERE codice_indicazione = :1",
                "SELECT codice_registro FROM INDICAZIONE WHERE codice_indicazione = ?",
                params=[ind] if ora else (ind,),
            )
            if not r_df.empty and r_df["codice_registro"].iloc[0]:
                cod_reg = r_df["codice_registro"].iloc[0]
                ab_df, _ = _query(
                    "SELECT COUNT(*) AS cnt FROM ABILITAZIONE_REGISTRO WHERE codice_struttura = :1 AND codice_registro = :2",
                    "SELECT COUNT(*) AS cnt FROM ABILITAZIONE_REGISTRO WHERE codice_struttura = ? AND codice_registro = ?",
                    params=[cs, cod_reg] if ora else (cs, cod_reg),
                )
                reg_ok = int(ab_df["cnt"].iloc[0]) > 0
                reg_note = f"Registro {cod_reg}: {'struttura abilitata' if reg_ok else 'struttura NON abilitata'}"

        return JSONResponse({
            "mode": mode,
            "status": status,
            "message": msg,
            "checks": [
                {"step": "1. Determina AIFA (Rimborsabilità SSN)", "passed": det_ok, "detail": "Ammessa alla rimborsabilità" if det_ok else "Non ammessa / assente"},
                {"step": "2. Autorizzazione Regionale attiva", "passed": aut_ok, "detail": f"Attiva al {dt}" if aut_ok else f"Nessuna autorizzazione attiva al {dt}"},
                {"step": "3. Registro di Monitoraggio AIFA", "passed": reg_ok, "detail": reg_note},
            ],
        })

    if mode == "trigger_piano":
        cod_med = body.get("codice_medico", "MED0001")
        cod_str = body.get("codice_struttura", "STR001")
        pa = body.get("principio_attivo", "ibrutinib")
        ind = body.get("codice_indicazione", "IND0055")
        dt = body.get("data_emissione", "2026-09-30")

        checks = []
        blocked_code = None
        m_df, _ = _query(
            "SELECT codice_struttura, cognome, nome FROM MEDICO WHERE codice_medico = :1",
            "SELECT codice_struttura, cognome, nome FROM MEDICO WHERE codice_medico = ?",
            params=[cod_med] if ora else (cod_med,),
        )
        if m_df.empty:
            return JSONResponse({"mode": mode, "status": "blocked", "oracle_code": "NO_DATA_FOUND", "message": f"Medico {cod_med} inesistente.", "checks": []})
        med_str = m_df["codice_struttura"].iloc[0]
        c1_ok = med_str == cod_str
        if not c1_ok:
            blocked_code = "ORA-20010"
        checks.append({
            "step": "Coerenza Medico -> Struttura (ORA-20010)",
            "passed": c1_ok,
            "detail": f"Medico {cod_med} afferisce a {med_str} (richiesta {cod_str})",
        })

        aut_df, _ = _query(
            "SELECT COUNT(*) AS cnt FROM AUTORIZZAZIONE_REGIONALE WHERE codice_struttura = :1 AND LOWER(principio_attivo) = LOWER(:2) AND codice_indicazione = :3 AND stato = 'ATTIVA' AND :4 >= data_inizio AND (data_fine IS NULL OR :5 <= data_fine)",
            "SELECT COUNT(*) AS cnt FROM AUTORIZZAZIONE_REGIONALE WHERE codice_struttura = ? AND LOWER(principio_attivo) = LOWER(?) AND codice_indicazione = ? AND stato = 'ATTIVA' AND ? >= data_inizio AND (data_fine IS NULL OR ? <= data_fine)",
            params=[cod_str, pa, ind, dt, dt] if ora else (cod_str, pa, ind, dt, dt),
        )
        c2_ok = int(aut_df["cnt"].iloc[0]) > 0
        if not c2_ok and not blocked_code:
            blocked_code = "ORA-20011"
        checks.append({
            "step": "Autorizzazione Regionale attiva alla data (ORA-20011)",
            "passed": c2_ok,
            "detail": f"Struttura {cod_str} autorizzata per {pa} ({ind}) al {dt}" if c2_ok else f"Struttura {cod_str} NON autorizzata per {pa} ({ind}) al {dt}",
        })

        reg_df, _ = _query(
            "SELECT codice_registro FROM INDICAZIONE WHERE codice_indicazione = :1",
            "SELECT codice_registro FROM INDICAZIONE WHERE codice_indicazione = ?",
            params=[ind] if ora else (ind,),
        )
        cod_reg = reg_df["codice_registro"].iloc[0] if not reg_df.empty else None
        c3_ok = True
        c3_detail = "L'indicazione non prevede registro AIFA dedicato"
        if cod_reg:
            ab_m, _ = _query(
                "SELECT COUNT(*) AS cnt FROM ABILITAZIONE_MEDICO_REGISTRO WHERE codice_medico = :1 AND codice_registro = :2",
                "SELECT COUNT(*) AS cnt FROM ABILITAZIONE_MEDICO_REGISTRO WHERE codice_medico = ? AND codice_registro = ?",
                params=[cod_med, cod_reg] if ora else (cod_med, cod_reg),
            )
            c3_ok = int(ab_m["cnt"].iloc[0]) > 0
            c3_detail = f"Medico {cod_med} {'abilitato' if c3_ok else 'NON abilitato'} al registro {cod_reg}"
            if not c3_ok and not blocked_code:
                blocked_code = "ORA-20012"
        checks.append({"step": "Abilitazione Medico al Registro AIFA (ORA-20012)", "passed": c3_ok, "detail": c3_detail})

        all_ok = c1_ok and c2_ok and c3_ok
        return JSONResponse({
            "mode": mode,
            "trigger": "TRG_PIANO_AUTORIZZAZIONE",
            "status": "ok" if all_ok else "blocked",
            "oracle_code": None if all_ok else blocked_code,
            "message": "Inserimento Piano Terapeutico CONSENTITO dal trigger." if all_ok else f"Inserimento RIFIUTATO da TRG_PIANO_AUTORIZZAZIONE ({blocked_code}).",
            "checks": checks,
        })

    if mode == "trigger_prescrizione":
        cod_piano = body.get("codice_piano", "PT000001")
        dt_pr = body.get("data_prescrizione", "2026-09-30")
        cod_aic = body.get("codice_aic") or None
        dt_er = body.get("data_erogazione") or dt_pr

        pt_df, _ = _query(
            "SELECT * FROM PIANO_TERAPEUTICO WHERE codice_piano = :1",
            "SELECT * FROM PIANO_TERAPEUTICO WHERE codice_piano = ?",
            params=[cod_piano] if ora else (cod_piano,),
        )
        if pt_df.empty:
            return JSONResponse({"mode": mode, "status": "blocked", "oracle_code": "NO_DATA_FOUND", "message": f"Piano {cod_piano} non trovato.", "checks": []})
        pt = pt_df.iloc[0]
        de, ds = str(pt["data_emissione"])[:10], str(pt["data_scadenza"])[:10]
        c_win = de <= dt_pr <= ds
        blocked = None if c_win else "ORA-20020"
        checks = [{
            "step": "Finestra validità Piano Terapeutico (ORA-20020)",
            "passed": c_win,
            "detail": f"Data prescrizione {dt_pr} in [{de} .. {ds}]" if c_win else f"Data prescrizione {dt_pr} fuori validità [{de} .. {ds}]",
        }]

        aut_df, _ = _query(
            "SELECT COUNT(*) AS cnt FROM AUTORIZZAZIONE_REGIONALE WHERE codice_struttura = :1 AND LOWER(principio_attivo) = LOWER(:2) AND codice_indicazione = :3 AND stato = 'ATTIVA' AND :4 >= data_inizio AND (data_fine IS NULL OR :5 <= data_fine)",
            "SELECT COUNT(*) AS cnt FROM AUTORIZZAZIONE_REGIONALE WHERE codice_struttura = ? AND LOWER(principio_attivo) = LOWER(?) AND codice_indicazione = ? AND stato = 'ATTIVA' AND ? >= data_inizio AND (data_fine IS NULL OR ? <= data_fine)",
            params=[pt["codice_struttura"], pt["principio_attivo"], pt["codice_indicazione"], de, de] if ora else (pt["codice_struttura"], pt["principio_attivo"], pt["codice_indicazione"], de, de),
        )
        c_aut = int(aut_df["cnt"].iloc[0]) > 0
        if not c_aut and not blocked:
            blocked = "ORA-20021"
        checks.append({
            "step": "Autorizzazione struttura del Piano (ORA-20021)",
            "passed": c_aut,
            "detail": f"Struttura {pt['codice_struttura']} autorizzata" if c_aut else f"Struttura {pt['codice_struttura']} non autorizzata per {pt['principio_attivo']}",
        })

        c_er_dt = dt_er >= dt_pr
        if not c_er_dt and not blocked:
            blocked = "ORA-20031"
        checks.append({
            "step": "Coerenza temporale Erogazione >= Prescrizione (ORA-20031)",
            "passed": c_er_dt,
            "detail": f"Erogazione {dt_er} vs Prescrizione {dt_pr}",
        })

        if cod_aic:
            f_df, _ = _query(
                "SELECT principio_attivo, medicinale FROM FARMACO WHERE codice_aic = :1",
                "SELECT principio_attivo, medicinale FROM FARMACO WHERE codice_aic = ?",
                params=[cod_aic] if ora else (cod_aic,),
            )
            if not f_df.empty:
                pa_f = f_df["principio_attivo"].iloc[0]
                c_aic = pa_f.lower() == pt["principio_attivo"].lower()
                if not c_aic and not blocked:
                    blocked = "ORA-20032"
                checks.append({
                    "step": "Coerenza Principio Attivo AIC == Piano (ORA-20032)",
                    "passed": c_aic,
                    "detail": f"AIC {cod_aic} ({pa_f}) vs Piano ({pt['principio_attivo']})",
                })

        all_ok = blocked is None
        return JSONResponse({
            "mode": mode,
            "trigger": "TRG_PRESCRIZIONE_VALIDITA + TRG_EROGAZIONE_CONTROLLO",
            "status": "ok" if all_ok else "blocked",
            "oracle_code": blocked,
            "message": "Prescrizione ed erogazione CONFORMI ai trigger operativi." if all_ok else f"Operazione RIFIUTATA dai trigger ({blocked}).",
            "checks": checks,
        })

    if mode == "trigger_atto_sostitutivo":
        id_atto = int(body.get("id_atto_sostituito", 12))
        dt_nuovo = body.get("data_nuovo_atto", "2026-09-30")
        p = [id_atto] if ora else (id_atto,)

        atto_df, _ = _query(
            "SELECT id_atto, protocollo, oggetto FROM ATTO_REGIONALE WHERE id_atto = :1",
            "SELECT id_atto, protocollo, oggetto FROM ATTO_REGIONALE WHERE id_atto = ?",
            params=p,
        )
        if atto_df.empty:
            return JSONResponse({"mode": mode, "status": "blocked", "message": f"Atto {id_atto} non trovato.", "checks": []})

        aut_df, _ = _query(
            "SELECT ar.codice_struttura, COALESCE(s.denominazione, ar.denominazione_raw) AS struttura, ar.principio_attivo, ar.codice_indicazione, ar.data_inizio, ar.stato FROM AUTORIZZAZIONE_REGIONALE ar LEFT JOIN STRUTTURA s ON s.codice_struttura = ar.codice_struttura WHERE ar.id_atto = :1 AND (ar.stato = 'ATTIVA' OR ar.data_fine IS NULL)",
            "SELECT ar.codice_struttura, COALESCE(s.denominazione, ar.denominazione_raw) AS struttura, ar.principio_attivo, ar.codice_indicazione, ar.data_inizio, ar.stato FROM AUTORIZZAZIONE_REGIONALE ar LEFT JOIN STRUTTURA s ON s.codice_struttura = ar.codice_struttura WHERE ar.id_atto = ? AND (ar.stato = 'ATTIVA' OR ar.data_fine IS NULL)",
            params=p,
        )
        affected = _df_records(aut_df)
        prot = atto_df["protocollo"].iloc[0] or f"ID {id_atto}"
        return JSONResponse({
            "mode": mode,
            "trigger": "TRG_ATTO_SOSTITUTIVO (Dry-Run)",
            "status": "ok" if affected else "partial",
            "message": f"La registrazione di un atto sostitutivo di {prot} al {dt_nuovo} chiuderebbe automaticamente {len(affected)} autorizzazioni regionali attive e registrerebbe l'evento in LOG_ANOMALIE.",
            "affected_count": len(affected),
            "affected_preview": affected[:25],
            "checks": [
                {"step": "Aggiornamento AUTORIZZAZIONE_REGIONALE", "passed": True, "detail": f"stato = 'CHIUSA', data_fine = '{dt_nuovo}' su {len(affected)} righe"},
                {"step": "Audit automatico LOG_ANOMALIE", "passed": True, "detail": f"azione = 'CHIUSURA_AUTOMATICA', chiave_rif = 'ATTO_ID:{id_atto}'"},
            ],
        })

    return JSONResponse({"error": f"Modalità simulazione sconosciuta: {mode}"}, status_code=400)


async def api_followup(request):
    area = _sanitize_area(request.query_params.get("area"))
    q = (request.query_params.get("q") or "").strip()
    ora = _is_oracle()
    _, area_ind, params = _area_clauses(area)

    q_scale = f"""
        SELECT vf.scala, COUNT(*) AS num_visite, COUNT(DISTINCT vf.codice_paziente) AS pazienti_seguiti
        FROM VISITA_FOLLOWUP vf
        JOIN PIANO_TERAPEUTICO pt ON pt.codice_piano = vf.codice_piano
        JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione
        WHERE 1=1 {area_ind}
        GROUP BY vf.scala
        ORDER BY num_visite DESC
    """
    df_scale, _ = _query(q_scale, q_scale, params=params or None)

    search_clause = ""
    search_params = list(params)
    if q:
        like_val = f"%{q.lower()}%"
        if ora:
            search_clause = "AND (LOWER(pz.codice_paziente) LIKE :2 OR LOWER(pz.comune_residenza) LIKE :3 OR LOWER(pz.asl) LIKE :4)"
            search_params.extend([like_val, like_val, like_val])
        else:
            search_clause = "AND (LOWER(pz.codice_paziente) LIKE ? OR LOWER(pz.comune_residenza) LIKE ? OR LOWER(pz.asl) LIKE ?)"
            search_params.extend([like_val, like_val, like_val])

    q_paz_ora = f"""
        SELECT pz.codice_paziente, pz.sesso, pz.data_nascita, pz.comune_residenza, pz.asl,
               COUNT(DISTINCT pt.codice_piano) AS num_piani,
               COUNT(DISTINCT vf.codice_visita) AS num_visite
        FROM PAZIENTE pz
        JOIN PIANO_TERAPEUTICO pt ON pt.codice_paziente = pz.codice_paziente
        JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione
        LEFT JOIN VISITA_FOLLOWUP vf ON vf.codice_paziente = pz.codice_paziente
        WHERE 1=1 {area_ind} {search_clause}
        GROUP BY pz.codice_paziente, pz.sesso, pz.data_nascita, pz.comune_residenza, pz.asl
        ORDER BY num_visite DESC, pz.codice_paziente ASC
        FETCH FIRST 80 ROWS ONLY
    """
    q_paz_sq = q_paz_ora.replace("FETCH FIRST 80 ROWS ONLY", "LIMIT 80")
    df_paz, _ = _query(q_paz_ora, q_paz_sq, params=search_params if search_params else None)

    return JSONResponse({
        "area": area,
        "scales": _df_records(df_scale),
        "patients": _df_records(df_paz),
    })


async def api_paziente_detail(request):
    cod = request.path_params["codice"]
    ora = _is_oracle()
    p = [cod] if ora else (cod,)

    df_pz, _ = _query(
        "SELECT * FROM PAZIENTE WHERE codice_paziente = :1",
        "SELECT * FROM PAZIENTE WHERE codice_paziente = ?",
        params=p,
    )
    if df_pz.empty:
        return JSONResponse({"error": f"Paziente {cod} non trovato"}, status_code=404)

    df_diag, _ = _query(
        "SELECT data_diagnosi, codice_icd, descrizione, area_terapeutica FROM DIAGNOSI WHERE codice_paziente = :1 ORDER BY data_diagnosi DESC",
        "SELECT data_diagnosi, codice_icd, descrizione, area_terapeutica FROM DIAGNOSI WHERE codice_paziente = ? ORDER BY data_diagnosi DESC",
        params=p,
    )
    df_piani, _ = _query(
        """
        SELECT vp.codice_piano, vp.principio_attivo, vp.codice_indicazione, vp.area_terapeutica,
               vp.struttura_denominazione, vp.data_emissione, vp.data_scadenza, vp.stato_conformita
        FROM V_PIANI_CONFORMITA vp
        WHERE vp.codice_paziente = :1
        ORDER BY vp.data_emissione DESC
        """,
        """
        SELECT vp.codice_piano, vp.principio_attivo, vp.codice_indicazione, vp.area_terapeutica,
               vp.struttura_denominazione, vp.data_emissione, vp.data_scadenza, vp.stato_conformita
        FROM V_PIANI_CONFORMITA vp
        WHERE vp.codice_paziente = ?
        ORDER BY vp.data_emissione DESC
        """,
        params=p,
    )
    df_vf, _ = _query(
        """
        SELECT vf.codice_visita, vf.codice_piano, pt.principio_attivo, vf.data_visita, vf.scala, vf.valore, nc.testo AS nota_clinica
        FROM VISITA_FOLLOWUP vf
        JOIN PIANO_TERAPEUTICO pt ON pt.codice_piano = vf.codice_piano
        LEFT JOIN NOTA_CLINICA nc ON nc.codice_visita = vf.codice_visita
        WHERE vf.codice_paziente = :1
        ORDER BY vf.data_visita ASC
        """,
        """
        SELECT vf.codice_visita, vf.codice_piano, pt.principio_attivo, vf.data_visita, vf.scala, vf.valore, nc.testo AS nota_clinica
        FROM VISITA_FOLLOWUP vf
        JOIN PIANO_TERAPEUTICO pt ON pt.codice_piano = vf.codice_piano
        LEFT JOIN NOTA_CLINICA nc ON nc.codice_visita = vf.codice_visita
        WHERE vf.codice_paziente = ?
        ORDER BY vf.data_visita ASC
        """,
        params=p,
    )

    return JSONResponse({
        "paziente": _df_records(df_pz)[0],
        "diagnosi": _df_records(df_diag),
        "piani": _df_records(df_piani),
        "visite": _df_records(df_vf),
    })


async def api_assistant(request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Payload JSON non valido."}, status_code=400)

    question = (body.get("question") or "").strip()
    if not question:
        return JSONResponse({"ok": False, "error": "Inserisci una domanda in linguaggio naturale."}, status_code=400)

    dialect = "Oracle" if _is_oracle() else "SQLite"
    try:
        # Se l'utente testa esplicitamente SQL vietato (es. DROP TABLE...), catturiamo prima ancora o via validate
        upper_q = question.strip().upper()
        if any(upper_q.startswith(kw) for kw in ("DROP ", "DELETE ", "INSERT ", "UPDATE ", "ALTER ", "TRUNCATE ")):
            sql_gen = question.strip()
        else:
            sql_gen, _ = generate_sql_with_llm(question, dialect=dialect)

        ok, reason = validate_readonly_sql(sql_gen)
        if not ok:
            return JSONResponse({"ok": False, "sql": sql_gen, "error": reason}, status_code=400)

        df_res, engine_used = _query(sql_gen, sql_gen, readonly=True)
        num_cols = df_res.select_dtypes(include="number").columns.tolist()
        cat_cols = [c for c in df_res.columns if c not in num_cols]
        chart_hint = None
        if num_cols and cat_cols and 1 < len(df_res) <= 35:
            chart_hint = {"x": cat_cols[0], "y": num_cols[0]}

        return JSONResponse({
            "ok": True,
            "sql": sql_gen,
            "engine": engine_used,
            "columns": list(df_res.columns),
            "rows": _df_records(df_res),
            "row_count": len(df_res),
            "chart_hint": chart_hint,
        })
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)


routes = [
    Route("/", index),
    Route("/api/meta", api_meta),
    Route("/api/cache/clear", clear_cache, methods=["POST"]),
    Route("/api/overview", api_overview),
    Route("/api/struttura/{codice}", api_struttura_detail),
    Route("/api/spending", api_spending),
    Route("/api/principio/{nome:path}", api_principio_detail),
    Route("/api/compliance", api_compliance),
    Route("/api/regulatory", api_regulatory),
    Route("/api/atto/{id_atto:int}", api_atto_detail),
    Route("/api/indicazioni", api_indicazioni),
    Route("/api/simulate", api_simulate, methods=["POST"]),
    Route("/api/followup", api_followup),
    Route("/api/paziente/{codice}", api_paziente_detail),
    Route("/api/assistant", api_assistant, methods=["POST"]),
    Mount("/static", StaticFiles(directory=STATIC_DIR), name="static"),
]

app = Starlette(debug=False, routes=routes)
