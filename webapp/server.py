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
from llm_assistant import (  # noqa: E402
    ask_assistant,
    generate_sql_with_llm,
    get_llm_status,
    save_llm_config,
    validate_readonly_sql,
)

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


def _days_between(d_start, d_end) -> int | None:
    if not d_start or not d_end:
        return None
    try:
        s1 = datetime.strptime(str(d_start)[:10], "%Y-%m-%d").date()
        s2 = datetime.strptime(str(d_end)[:10], "%Y-%m-%d").date()
        return (s2 - s1).days
    except Exception:
        return None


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
            ORDER BY mese ASC
        """
        spark_sq = f"""
            SELECT strftime('%Y-%m', data_erogazione) AS mese,
                   ROUND(SUM(costo_euro), 2) AS spesa_euro,
                   COUNT(*) AS erogazioni
            FROM V_EROGAZIONI_DETTAGLIO
            WHERE 1=1 {area_v}
            GROUP BY strftime('%Y-%m', data_erogazione)
            ORDER BY mese ASC
        """
        df_sp, _ = _query(spark_ora, spark_sq, params=params or None)
        spark_rows = _df_records(df_sp.tail(12)) if not df_sp.empty else []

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


def _build_principio_filiera(nome: str) -> dict | None:
    """Costruisce il dossier end-to-end (7 tappe) di un principio attivo (cercabile anche per nome commerciale o AIC)."""
    ora = _is_oracle()
    clean_n = (nome or "").strip()
    if not clean_n:
        return None
    p = [clean_n] if ora else (clean_n,)

    df_pa, _ = _query(
        "SELECT * FROM V_FILIERA_FARMACO WHERE LOWER(principio_attivo) = LOWER(:1)",
        "SELECT * FROM V_FILIERA_FARMACO WHERE LOWER(principio_attivo) = LOWER(?)",
        params=p,
    )
    if df_pa.empty:
        # Ricerca fallback per nome commerciale (medicinale) o codice AIC
        p3 = [clean_n, clean_n, clean_n] if ora else (clean_n, clean_n, clean_n)
        df_lookup, _ = _query(
            """
            SELECT principio_attivo FROM FARMACO WHERE LOWER(medicinale) = LOWER(:1) OR codice_aic = :2
            UNION
            SELECT principio_attivo FROM AUTORIZZAZIONE_UE WHERE LOWER(medicinale) = LOWER(:3)
            """,
            """
            SELECT principio_attivo FROM FARMACO WHERE LOWER(medicinale) = LOWER(?) OR codice_aic = ?
            UNION
            SELECT principio_attivo FROM AUTORIZZAZIONE_UE WHERE LOWER(medicinale) = LOWER(?)
            """,
            params=p3,
        )
        if df_lookup.empty:
            return None
        resolved = df_lookup["principio_attivo"].iloc[0]
        p = [resolved] if ora else (resolved,)
        df_pa, _ = _query(
            "SELECT * FROM V_FILIERA_FARMACO WHERE LOWER(principio_attivo) = LOWER(:1)",
            "SELECT * FROM V_FILIERA_FARMACO WHERE LOWER(principio_attivo) = LOWER(?)",
            params=p,
        )
        if df_pa.empty:
            return None

    summary = _df_records(df_pa)[0]
    canon_name = summary["principio_attivo"]
    p = [canon_name] if ora else (canon_name,)

    df_ue, _ = _query(
        "SELECT numero_procedura_ema, medicinale, data_parere_chmp, esito_parere, data_decisione_ce, indicazione_approvata FROM AUTORIZZAZIONE_UE WHERE LOWER(principio_attivo) = LOWER(:1) ORDER BY data_parere_chmp ASC",
        "SELECT numero_procedura_ema, medicinale, data_parere_chmp, esito_parere, data_decisione_ce, indicazione_approvata FROM AUTORIZZAZIONE_UE WHERE LOWER(principio_attivo) = LOWER(?) ORDER BY data_parere_chmp ASC",
        params=p,
    )
    df_det, _ = _query(
        """
        SELECT d.id_determina, d.numero_determina, d.data_determina, d.tipo_provvedimento, d.esito, d.classe,
               d.regime_fornitura, d.flag_registro_monitoraggio, d.gu_serie, d.gu_numero, d.gu_data, dp.medicinale
        FROM DETERMINA_AIFA d
        JOIN DETERMINA_PRINCIPIO dp ON dp.id_determina = d.id_determina
        WHERE LOWER(dp.principio_attivo) = LOWER(:1)
        ORDER BY d.data_determina ASC
        """,
        """
        SELECT d.id_determina, d.numero_determina, d.data_determina, d.tipo_provvedimento, d.esito, d.classe,
               d.regime_fornitura, d.flag_registro_monitoraggio, d.gu_serie, d.gu_numero, d.gu_data, dp.medicinale
        FROM DETERMINA_AIFA d
        JOIN DETERMINA_PRINCIPIO dp ON dp.id_determina = d.id_determina
        WHERE LOWER(dp.principio_attivo) = LOWER(?)
        ORDER BY d.data_determina ASC
        """,
        params=p,
    )
    p3_pa = [canon_name, canon_name, canon_name] if ora else (canon_name, canon_name, canon_name)
    df_atti, _ = _query(
        """
        SELECT DISTINCT a.id_atto, a.protocollo, a.data_atto, a.tipo_atto, a.oggetto,
               d.numero_determina, d.gu_data,
               a_sost.protocollo AS protocollo_sostituito,
               a_rich.protocollo AS protocollo_richiamato,
               (SELECT COUNT(*) FROM TESTO_ATTO t WHERE t.id_atto = a.id_atto) AS num_pagine_testo,
               (SELECT COUNT(*) FROM AUTORIZZAZIONE_REGIONALE ar2 WHERE ar2.id_atto = a.id_atto AND LOWER(ar2.principio_attivo) = LOWER(:1)) AS centri_per_farmaco
        FROM ATTO_REGIONALE a
        LEFT JOIN DETERMINA_AIFA d ON d.id_determina = a.id_determina_recepita
        LEFT JOIN ATTO_REGIONALE a_sost ON a_sost.id_atto = a.id_atto_sostituito
        LEFT JOIN ATTO_REGIONALE a_rich ON a_rich.id_atto = a.id_atto_richiamato
        WHERE a.id_determina_recepita IN (
                  SELECT id_determina FROM DETERMINA_PRINCIPIO WHERE LOWER(principio_attivo) = LOWER(:2)
              )
           OR a.id_atto IN (
                  SELECT id_atto FROM AUTORIZZAZIONE_REGIONALE WHERE LOWER(principio_attivo) = LOWER(:3)
              )
        ORDER BY CASE WHEN a.data_atto IS NULL THEN 1 ELSE 0 END, a.data_atto ASC, a.id_atto ASC
        """,
        """
        SELECT DISTINCT a.id_atto, a.protocollo, a.data_atto, a.tipo_atto, a.oggetto,
               d.numero_determina, d.gu_data,
               a_sost.protocollo AS protocollo_sostituito,
               a_rich.protocollo AS protocollo_richiamato,
               (SELECT COUNT(*) FROM TESTO_ATTO t WHERE t.id_atto = a.id_atto) AS num_pagine_testo,
               (SELECT COUNT(*) FROM AUTORIZZAZIONE_REGIONALE ar2 WHERE ar2.id_atto = a.id_atto AND LOWER(ar2.principio_attivo) = LOWER(?)) AS centri_per_farmaco
        FROM ATTO_REGIONALE a
        LEFT JOIN DETERMINA_AIFA d ON d.id_determina = a.id_determina_recepita
        LEFT JOIN ATTO_REGIONALE a_sost ON a_sost.id_atto = a.id_atto_sostituito
        LEFT JOIN ATTO_REGIONALE a_rich ON a_rich.id_atto = a.id_atto_richiamato
        WHERE a.id_determina_recepita IN (
                  SELECT id_determina FROM DETERMINA_PRINCIPIO WHERE LOWER(principio_attivo) = LOWER(?)
              )
           OR a.id_atto IN (
                  SELECT id_atto FROM AUTORIZZAZIONE_REGIONALE WHERE LOWER(principio_attivo) = LOWER(?)
              )
        ORDER BY CASE WHEN a.data_atto IS NULL THEN 1 ELSE 0 END, a.data_atto ASC, a.id_atto ASC
        """,
        params=p3_pa,
    )
    atti_list = _df_records(df_atti)
    for atto_row in atti_list:
        atto_row["giorni_da_gu"] = _days_between(atto_row.get("gu_data"), atto_row.get("data_atto"))

    df_ind, _ = _query(
        """
        SELECT i.codice_indicazione, i.descrizione, i.area_terapeutica, i.codice_registro, r.nome_registro
        FROM INDICAZIONE i
        LEFT JOIN REGISTRO_AIFA r ON r.codice_registro = i.codice_registro
        WHERE LOWER(i.principio_attivo) = LOWER(:1)
        ORDER BY i.codice_indicazione
        """,
        """
        SELECT i.codice_indicazione, i.descrizione, i.area_terapeutica, i.codice_registro, r.nome_registro
        FROM INDICAZIONE i
        LEFT JOIN REGISTRO_AIFA r ON r.codice_registro = i.codice_registro
        WHERE LOWER(i.principio_attivo) = LOWER(?)
        ORDER BY i.codice_indicazione
        """,
        params=p,
    )
    df_farm, _ = _query(
        "SELECT codice_aic, medicinale, confezione, classe, regime_fornitura, modalita_erogazione, canale_rendicontazione FROM FARMACO WHERE LOWER(principio_attivo) = LOWER(:1) ORDER BY codice_aic",
        "SELECT codice_aic, medicinale, confezione, classe, regime_fornitura, modalita_erogazione, canale_rendicontazione FROM FARMACO WHERE LOWER(principio_attivo) = LOWER(?) ORDER BY codice_aic",
        params=p,
    )
    df_centri, _ = _query(
        """
        SELECT ar.codice_struttura,
               COALESCE(s.denominazione, ar.denominazione_raw) AS struttura,
               s.provincia,
               ar.codice_indicazione,
               ind.codice_registro,
               atto.protocollo AS protocollo_atto,
               ar.data_inizio,
               ar.data_fine,
               ar.stato,
               CASE
                   WHEN ind.codice_registro IS NULL THEN 'Non richiesto'
                   WHEN EXISTS (
                       SELECT 1 FROM ABILITAZIONE_REGISTRO ab
                       WHERE ab.codice_struttura = ar.codice_struttura
                         AND ab.codice_registro = ind.codice_registro
                   ) THEN 'Abilitata'
                   ELSE 'Manca registro AIFA'
               END AS allineamento_registro,
               (SELECT COUNT(DISTINCT m.codice_medico)
                  FROM MEDICO m
                  LEFT JOIN ABILITAZIONE_MEDICO_REGISTRO amr ON amr.codice_medico = m.codice_medico
                 WHERE m.codice_struttura = ar.codice_struttura
                   AND (ind.codice_registro IS NULL OR amr.codice_registro = ind.codice_registro)
               ) AS medici_abilitati
        FROM AUTORIZZAZIONE_REGIONALE ar
        LEFT JOIN STRUTTURA s ON s.codice_struttura = ar.codice_struttura
        LEFT JOIN INDICAZIONE ind ON ind.codice_indicazione = ar.codice_indicazione
        LEFT JOIN ATTO_REGIONALE atto ON atto.id_atto = ar.id_atto
        WHERE LOWER(ar.principio_attivo) = LOWER(:1)
        ORDER BY CASE WHEN ar.stato = 'ATTIVA' THEN 0 ELSE 1 END, struttura ASC
        """,
        """
        SELECT ar.codice_struttura,
               COALESCE(s.denominazione, ar.denominazione_raw) AS struttura,
               s.provincia,
               ar.codice_indicazione,
               ind.codice_registro,
               atto.protocollo AS protocollo_atto,
               ar.data_inizio,
               ar.data_fine,
               ar.stato,
               CASE
                   WHEN ind.codice_registro IS NULL THEN 'Non richiesto'
                   WHEN EXISTS (
                       SELECT 1 FROM ABILITAZIONE_REGISTRO ab
                       WHERE ab.codice_struttura = ar.codice_struttura
                         AND ab.codice_registro = ind.codice_registro
                   ) THEN 'Abilitata'
                   ELSE 'Manca registro AIFA'
               END AS allineamento_registro,
               (SELECT COUNT(DISTINCT m.codice_medico)
                  FROM MEDICO m
                  LEFT JOIN ABILITAZIONE_MEDICO_REGISTRO amr ON amr.codice_medico = m.codice_medico
                 WHERE m.codice_struttura = ar.codice_struttura
                   AND (ind.codice_registro IS NULL OR amr.codice_registro = ind.codice_registro)
               ) AS medici_abilitati
        FROM AUTORIZZAZIONE_REGIONALE ar
        LEFT JOIN STRUTTURA s ON s.codice_struttura = ar.codice_struttura
        LEFT JOIN INDICAZIONE ind ON ind.codice_indicazione = ar.codice_indicazione
        LEFT JOIN ATTO_REGIONALE atto ON atto.id_atto = ar.id_atto
        WHERE LOWER(ar.principio_attivo) = LOWER(?)
        ORDER BY CASE WHEN ar.stato = 'ATTIVA' THEN 0 ELSE 1 END, struttura ASC
        """,
        params=p,
    )

    df_canali, _ = _query(
        """
        SELECT canale, COUNT(*) AS num_erogazioni, SUM(confezioni) AS confezioni, ROUND(SUM(costo_euro), 2) AS spesa_euro
        FROM V_EROGAZIONI_DETTAGLIO
        WHERE LOWER(principio_attivo) = LOWER(:1)
        GROUP BY canale
        ORDER BY spesa_euro DESC
        """,
        """
        SELECT canale, COUNT(*) AS num_erogazioni, SUM(confezioni) AS confezioni, ROUND(SUM(costo_euro), 2) AS spesa_euro
        FROM V_EROGAZIONI_DETTAGLIO
        WHERE LOWER(principio_attivo) = LOWER(?)
        GROUP BY canale
        ORDER BY spesa_euro DESC
        """,
        params=p,
    )
    df_piani_sample, _ = _query(
        """
        SELECT codice_piano, codice_paziente, codice_struttura, struttura_denominazione,
               codice_indicazione, data_emissione, data_scadenza, stato_conformita
        FROM V_PIANI_CONFORMITA
        WHERE LOWER(principio_attivo) = LOWER(:1)
        ORDER BY data_emissione DESC
        """,
        """
        SELECT codice_piano, codice_paziente, codice_struttura, struttura_denominazione,
               codice_indicazione, data_emissione, data_scadenza, stato_conformita
        FROM V_PIANI_CONFORMITA
        WHERE LOWER(principio_attivo) = LOWER(?)
        ORDER BY data_emissione DESC
        """,
        params=p,
    )
    primo_piano_dt = str(df_piani_sample["data_emissione"].min())[:10] if not df_piani_sample.empty else None

    df_erog_sample, _ = _query(
        """
        SELECT codice_erogazione, codice_prescrizione_raw, data_erogazione, codice_aic,
               medicinale, canale, costo_euro, nome_farmacia, codice_piano, stato_conformita
        FROM V_EROGAZIONI_DETTAGLIO
        WHERE LOWER(principio_attivo) = LOWER(:1)
        ORDER BY data_erogazione DESC
        """,
        """
        SELECT codice_erogazione, codice_prescrizione_raw, data_erogazione, codice_aic,
               medicinale, canale, costo_euro, nome_farmacia, codice_piano, stato_conformita
        FROM V_EROGAZIONI_DETTAGLIO
        WHERE LOWER(principio_attivo) = LOWER(?)
        ORDER BY data_erogazione DESC
        """,
        params=p,
    )
    df_scale_fu, _ = _query(
        """
        SELECT vf.scala, COUNT(*) AS num_visite, COUNT(DISTINCT vf.codice_paziente) AS pazienti_seguiti
        FROM VISITA_FOLLOWUP vf
        JOIN PIANO_TERAPEUTICO pt ON pt.codice_piano = vf.codice_piano
        WHERE LOWER(pt.principio_attivo) = LOWER(:1)
        GROUP BY vf.scala
        ORDER BY num_visite DESC
        """,
        """
        SELECT vf.scala, COUNT(*) AS num_visite, COUNT(DISTINCT vf.codice_paziente) AS pazienti_seguiti
        FROM VISITA_FOLLOWUP vf
        JOIN PIANO_TERAPEUTICO pt ON pt.codice_piano = vf.codice_piano
        WHERE LOWER(pt.principio_attivo) = LOWER(?)
        GROUP BY vf.scala
        ORDER BY num_visite DESC
        """,
        params=p,
    )

    # Calcolo lead times tra le tappe
    lead_times = {
        "giorni_chmp_ce": _days_between(summary.get("data_parere_chmp"), summary.get("data_decisione_ce")),
        "giorni_ce_aifa": _days_between(summary.get("data_decisione_ce"), summary.get("prima_data_determina")),
        "giorni_aifa_gu": _days_between(summary.get("prima_data_determina"), summary.get("prima_gu_data")),
        "giorni_gu_regione": _days_between(summary.get("prima_gu_data"), summary.get("prima_data_atto")),
        "giorni_regione_clinica": _days_between(summary.get("prima_data_atto"), primo_piano_dt),
    }

    # Costruzione timeline strutturata a 7 tappe
    ue_records = _df_records(df_ue)
    det_records = _df_records(df_det)
    ind_records = _df_records(df_ind)
    farm_records = _df_records(df_farm)
    centri_records = _df_records(df_centri)

    ema_status = "pending"
    if ue_records:
        es_ema = summary.get("esito_ema") or ""
        ema_status = "done" if es_ema == "Positivo" else "blocked"

    aifa_status = "pending"
    if det_records:
        aifa_status = "done" if summary.get("esito_aifa") == "Ammesso alla rimborsabilità" else "blocked"

    aifa_blocked = aifa_status == "blocked"
    reg_status = "done" if atti_list else ("skipped" if aifa_blocked else "pending")
    cat_status = "done" if (farm_records or ind_records) else ("skipped" if aifa_blocked else "pending")
    centri_status = "done" if summary["num_strutture_attive"] > 0 else ("skipped" if aifa_blocked else "pending")
    clin_status = "done" if (summary["num_piani"] > 0 or summary["num_erogazioni"] > 0) else ("skipped" if aifa_blocked else "pending")
    fu_status = "done" if summary["num_visite_followup"] > 0 else ("skipped" if aifa_blocked else "pending")

    steps = [
        {
            "step": 1,
            "key": "ema",
            "title": "Autorizzazione Europea (EMA)",
            "status": ema_status,
            "date": summary.get("data_decisione_ce") or summary.get("data_parere_chmp"),
            "badge": summary.get("esito_ema") or "Assente",
            "lead_days": lead_times["giorni_chmp_ce"],
            "lead_label": "CHMP → CE",
            "detail": (
                f"Procedura {ue_records[0]['numero_procedura_ema']} ({ue_records[0]['medicinale']}) · Parere CHMP: {ue_records[0]['data_parere_chmp'] or 'N/D'}"
                if ue_records else "Nessuna procedura centralizzata EMA registrata nel dataset."
            ),
        },
        {
            "step": 2,
            "key": "aifa",
            "title": "Determina AIFA & Gazzetta Ufficiale",
            "status": aifa_status,
            "date": summary.get("prima_gu_data") or summary.get("prima_data_determina"),
            "badge": summary.get("esito_aifa") or "Non ancora valutato",
            "lead_days": lead_times["giorni_ce_aifa"],
            "lead_label": "CE → AIFA",
            "detail": (
                f"{len(det_records)} provvedimento/i · Prima determina: {det_records[0]['numero_determina'] or 'Parere CSE'} del {det_records[0]['data_determina']}"
                + (f" · GU n.{det_records[0]['gu_numero']} del {det_records[0]['gu_data']}" if det_records[0].get("gu_data") else " (senza pubblicazione GU)")
                if det_records else "In attesa di determina nazionale AIFA di prezzo e rimborsabilità."
            ),
        },
        {
            "step": 3,
            "key": "regione",
            "title": "Recepimento Regione Campania",
            "status": reg_status,
            "date": summary.get("prima_data_atto"),
            "badge": f"{len(atti_list)} atti regionali" if atti_list else ("Iter interrotto in AIFA" if aifa_blocked else "Non recepito"),
            "lead_days": lead_times["giorni_gu_regione"],
            "lead_label": "GU → Regione",
            "detail": (
                f"Primo recepimento: {atti_list[0]['protocollo'] or ('Nota #' + str(atti_list[0]['id_atto']))} del {atti_list[0]['data_atto'] or 'N/D'}"
                if atti_list else (
                    "Il farmaco non è ammesso alla rimborsabilità SSN, quindi la Regione non emette atti di recepimento."
                    if aifa_blocked else "Nessun decreto o nota regionale di recepimento ancora censito."
                )
            ),
        },
        {
            "step": 4,
            "key": "catalogo",
            "title": "Confezioni AIC, Indicazioni & Registri AIFA",
            "status": cat_status,
            "date": None,
            "badge": f"{len(farm_records)} AIC · {len(ind_records)} indicazioni",
            "lead_days": None,
            "lead_label": None,
            "detail": (
                f"Registri monitoraggio AIFA collegati: {summary['num_registri_aifa']} · Area: {summary.get('area_terapeutica') or 'N/D'}"
                if (farm_records or ind_records) else "Nessuna confezione AIC o indicazione terapeutica SSN attiva."
            ),
        },
        {
            "step": 5,
            "key": "centri",
            "title": "Abilitazione Centri Prescrittori & Medici",
            "status": centri_status,
            "date": centri_records[0]["data_inizio"] if centri_records else None,
            "badge": f"{summary['num_strutture_attive']} centri attivi",
            "lead_days": None,
            "lead_label": None,
            "detail": (
                f"{summary['num_strutture_attive']} strutture ospedaliere con autorizzazione attiva ({len(centri_records)} righe totali di autorizzazione)."
                if centri_records else "Nessuna struttura ospedaliera regionale attualmente autorizzata alla prescrizione."
            ),
        },
        {
            "step": 6,
            "key": "clinica",
            "title": "Piani Terapeutici, Prescrizioni & Erogazioni",
            "status": clin_status,
            "date": primo_piano_dt,
            "badge": f"{summary['num_piani']} piani · {summary['num_erogazioni']} erogazioni",
            "lead_days": lead_times["giorni_regione_clinica"],
            "lead_label": "Atto → 1° Piano",
            "detail": (
                f"{summary['num_pazienti']} pazienti in cura · {summary['num_prescrizioni']} prescrizioni · Spesa erogata: € {summary['spesa_totale_euro']:,.2f}"
                if (summary["num_piani"] > 0 or summary["num_erogazioni"] > 0)
                else "Nessun piano terapeutico o dispensazione farmaceutica registrata."
            ),
        },
        {
            "step": 7,
            "key": "followup",
            "title": "Monitoraggio & Visite di Follow-up",
            "status": fu_status,
            "date": None,
            "badge": f"{summary['num_visite_followup']} visite",
            "lead_days": None,
            "lead_label": None,
            "detail": (
                f"Monitoraggio clinico attivo su {len(df_scale_fu)} scale di valutazione ({', '.join(df_scale_fu['scala'].head(3).tolist())})."
                if not df_scale_fu.empty else "Nessuna visita di follow-up registrata per questo principio attivo."
            ),
        },
    ]

    piani_nc = int((df_piani_sample["stato_conformita"] != "CONFORME").sum()) if not df_piani_sample.empty else 0
    erog_nc = int((df_erog_sample["stato_conformita"] != "CONFORME").sum()) if not df_erog_sample.empty else 0

    return {
        "principio_attivo": canon_name,
        "codice_atc": summary.get("codice_atc"),
        "medicinale": summary.get("medicinale"),
        "area_terapeutica": summary.get("area_terapeutica"),
        "stato_filiera": summary.get("stato_filiera"),
        "summary": summary,
        "spesa": {"erogazioni": summary["num_erogazioni"], "spesa_totale": summary["spesa_totale_euro"]},
        "strutture_autorizzate": summary["num_strutture_attive"],
        "lead_times": lead_times,
        "steps": steps,
        "autorizzazioni_ue": ue_records,
        "determine_aifa": det_records,
        "atti_regionali": atti_list,
        "indicazioni": ind_records,
        "confezioni_aic": farm_records,
        "centri_autorizzati": centri_records,
        "utilizzo_clinico": {
            "num_piani": summary["num_piani"],
            "num_pazienti": summary["num_pazienti"],
            "num_prescrizioni": summary["num_prescrizioni"],
            "num_erogazioni": summary["num_erogazioni"],
            "spesa_totale_euro": summary["spesa_totale_euro"],
            "piani_non_conformi": piani_nc,
            "erogazioni_non_conformi": erog_nc,
            "per_canale": _df_records(df_canali),
            "piani_recenti": _df_records(df_piani_sample.head(20)),
            "erogazioni_recenti": _df_records(df_erog_sample.head(20)),
            "scale_followup": _df_records(df_scale_fu),
        },
    }


async def api_principio_detail(request):
    nome = request.path_params["nome"]
    res = _build_principio_filiera(nome)
    if not res:
        return JSONResponse({"error": f"Principio attivo {nome} non trovato"}, status_code=404)
    return JSONResponse(res)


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
        """
        q_exp_list_sq = f"""
            SELECT pt.codice_piano, pt.codice_paziente, pt.principio_attivo,
                   s.denominazione AS struttura, pt.data_emissione, pt.data_scadenza
            FROM PIANO_TERAPEUTICO pt
            JOIN STRUTTURA s ON s.codice_struttura = pt.codice_struttura
            JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione
            WHERE pt.data_scadenza BETWEEN '2026-09-30' AND '2026-10-30' {area_ind}
            ORDER BY pt.data_scadenza ASC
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

    q_paz_all = f"""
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
    """
    df_paz, _ = _query(q_paz_all, q_paz_all, params=search_params if search_params else None)
    df_paz = df_paz.head(80)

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


async def api_filiera_overview(request):
    area = _sanitize_area(request.query_params.get("area"))

    def build():
        area_v, _, params = _area_clauses(area)
        q_fil = f"""
            SELECT *
            FROM V_FILIERA_FARMACO
            WHERE 1=1 {area_v}
            ORDER BY spesa_totale_euro DESC, num_strutture_attive DESC, principio_attivo ASC
        """
        df_fil, _ = _query(q_fil, q_fil, params=params or None)
        rows = _df_records(df_fil)

        funnel = [
            {"key": "all", "stage": "1. Principi attivi a catalogo", "count": len(rows)},
            {"key": "ema", "stage": "2. Valutazione EMA (UE)", "count": sum(1 for r in rows if (r.get("num_procedure_ema") or 0) > 0)},
            {"key": "aifa", "stage": "3. Determina AIFA", "count": sum(1 for r in rows if (r.get("num_determine_aifa") or 0) > 0)},
            {"key": "regione", "stage": "4. Recepiti in Regione Campania", "count": sum(1 for r in rows if (r.get("num_atti_regionali") or 0) > 0)},
            {"key": "centri", "stage": "5. Centri ospedalieri attivi", "count": sum(1 for r in rows if (r.get("num_strutture_attive") or 0) > 0)},
            {"key": "clinica", "stage": "6. Piani & erogazioni ai pazienti", "count": sum(1 for r in rows if (r.get("num_piani") or 0) > 0 or (r.get("num_erogazioni") or 0) > 0)},
            {"key": "followup", "stage": "7. Visite di follow-up", "count": sum(1 for r in rows if (r.get("num_visite_followup") or 0) > 0)},
        ]

        status_counts: dict[str, int] = {}
        for r in rows:
            st = r.get("stato_filiera") or "Altro"
            status_counts[st] = status_counts.get(st, 0) + 1
        by_status = [{"stato_filiera": k, "count": v} for k, v in sorted(status_counts.items(), key=lambda x: -x[1])]

        # Campioni reali di codici per l'ispettore Audit del singolo caso (senza LIMIT)
        sample_cases = []
        df_er_ok, _ = _query(
            "SELECT MIN(codice_erogazione) AS cod, MIN(principio_attivo) AS pa FROM V_EROGAZIONI_DETTAGLIO WHERE stato_conformita = 'CONFORME'",
            "SELECT MIN(codice_erogazione) AS cod, MIN(principio_attivo) AS pa FROM V_EROGAZIONI_DETTAGLIO WHERE stato_conformita = 'CONFORME'",
        )
        if not df_er_ok.empty and df_er_ok["cod"].iloc[0]:
            sample_cases.append({"codice": df_er_ok["cod"].iloc[0], "label": f"{df_er_ok['cod'].iloc[0]} (Conforme)", "kind": "ok"})

        for st_err, tag in (
            ("NON_CONFORME_SENZA_PRESCRIZIONE", "Senza prescrizione"),
            ("NON_CONFORME_PIANO_SCADUTO", "Piano scaduto"),
            ("NON_CONFORME_STRUTTURA", "Struttura non autorizzata"),
        ):
            p_st = [st_err] if _is_oracle() else (st_err,)
            df_e, _ = _query(
                "SELECT MIN(codice_erogazione) AS cod FROM V_EROGAZIONI_DETTAGLIO WHERE stato_conformita = :1",
                "SELECT MIN(codice_erogazione) AS cod FROM V_EROGAZIONI_DETTAGLIO WHERE stato_conformita = ?",
                params=p_st,
            )
            if not df_e.empty and df_e["cod"].iloc[0]:
                sample_cases.append({"codice": df_e["cod"].iloc[0], "label": f"{df_e['cod'].iloc[0]} ({tag})", "kind": "err"})

        df_pt_nc, _ = _query(
            "SELECT MIN(codice_piano) AS cod FROM V_PIANI_CONFORMITA WHERE stato_conformita <> 'CONFORME'",
            "SELECT MIN(codice_piano) AS cod FROM V_PIANI_CONFORMITA WHERE stato_conformita <> 'CONFORME'",
        )
        if not df_pt_nc.empty and df_pt_nc["cod"].iloc[0]:
            sample_cases.append({"codice": df_pt_nc["cod"].iloc[0], "label": f"{df_pt_nc['cod'].iloc[0]} (Piano NC)", "kind": "warn"})

        return {
            "area": area,
            "funnel": funnel,
            "by_status": by_status,
            "drugs": rows,
            "sample_cases": sample_cases,
        }

    return JSONResponse(_cached(("filiera", area, _is_oracle()), build))


async def api_tracciabilita_caso(request):
    """
    Ricostruisce a ritroso e in avanti l'intera catena legale-clinica (7 anelli)
    a partire da un codice Erogazione (ER...), Prescrizione (PR...) o Piano Terapeutico (PT...).
    """
    codice = (request.query_params.get("codice") or "").strip().upper()
    if not codice:
        return JSONResponse({"error": "Specifica un codice Piano (PT...), Prescrizione (PR...) o Erogazione (ER...)."}, status_code=400)

    ora = _is_oracle()
    p = [codice] if ora else (codice,)

    er_row = None
    pr_row = None
    pt_row = None
    input_type = None

    if codice.startswith("ER"):
        input_type = "EROGAZIONE"
        df_er, _ = _query(
            """
            SELECT er.*, f.principio_attivo, f.medicinale, f.confezione, f.classe, fm.nome_farmacia
            FROM EROGAZIONE er
            JOIN FARMACO f ON f.codice_aic = er.codice_aic
            JOIN FARMACIA fm ON fm.id_farmacia = er.id_farmacia
            WHERE UPPER(er.codice_erogazione) = :1
            """,
            """
            SELECT er.*, f.principio_attivo, f.medicinale, f.confezione, f.classe, fm.nome_farmacia
            FROM EROGAZIONE er
            JOIN FARMACO f ON f.codice_aic = er.codice_aic
            JOIN FARMACIA fm ON fm.id_farmacia = er.id_farmacia
            WHERE UPPER(er.codice_erogazione) = ?
            """,
            params=p,
        )
        if df_er.empty:
            return JSONResponse({"error": f"Erogazione {codice} non trovata nel database."}, status_code=404)
        er_row = _df_records(df_er)[0]
        if er_row.get("codice_prescrizione"):
            p_pr = [er_row["codice_prescrizione"]] if ora else (er_row["codice_prescrizione"],)
            df_pr, _ = _query("SELECT * FROM PRESCRIZIONE WHERE codice_prescrizione = :1", "SELECT * FROM PRESCRIZIONE WHERE codice_prescrizione = ?", params=p_pr)
            if not df_pr.empty:
                pr_row = _df_records(df_pr)[0]

    elif codice.startswith("PR"):
        input_type = "PRESCRIZIONE"
        df_pr, _ = _query("SELECT * FROM PRESCRIZIONE WHERE UPPER(codice_prescrizione) = :1", "SELECT * FROM PRESCRIZIONE WHERE UPPER(codice_prescrizione) = ?", params=p)
        if df_pr.empty:
            # Potrebbe essere un codice_prescrizione_raw anomalo (es. PR9...) presente solo in EROGAZIONE
            df_er_raw, _ = _query(
                """
                SELECT er.*, f.principio_attivo, f.medicinale, f.confezione, f.classe, fm.nome_farmacia
                FROM EROGAZIONE er
                JOIN FARMACO f ON f.codice_aic = er.codice_aic
                JOIN FARMACIA fm ON fm.id_farmacia = er.id_farmacia
                WHERE UPPER(er.codice_prescrizione_raw) = :1
                """,
                """
                SELECT er.*, f.principio_attivo, f.medicinale, f.confezione, f.classe, fm.nome_farmacia
                FROM EROGAZIONE er
                JOIN FARMACO f ON f.codice_aic = er.codice_aic
                JOIN FARMACIA fm ON fm.id_farmacia = er.id_farmacia
                WHERE UPPER(er.codice_prescrizione_raw) = ?
                """,
                params=p,
            )
            if df_er_raw.empty:
                return JSONResponse({"error": f"Prescrizione {codice} non trovata."}, status_code=404)
            er_row = _df_records(df_er_raw)[0]
        else:
            pr_row = _df_records(df_pr)[0]
            p_er = [pr_row["codice_prescrizione"]] if ora else (pr_row["codice_prescrizione"],)
            df_er, _ = _query(
                """
                SELECT er.*, f.principio_attivo, f.medicinale, f.confezione, f.classe, fm.nome_farmacia
                FROM EROGAZIONE er
                JOIN FARMACO f ON f.codice_aic = er.codice_aic
                JOIN FARMACIA fm ON fm.id_farmacia = er.id_farmacia
                WHERE er.codice_prescrizione = :1
                ORDER BY er.data_erogazione DESC
                """,
                """
                SELECT er.*, f.principio_attivo, f.medicinale, f.confezione, f.classe, fm.nome_farmacia
                FROM EROGAZIONE er
                JOIN FARMACO f ON f.codice_aic = er.codice_aic
                JOIN FARMACIA fm ON fm.id_farmacia = er.id_farmacia
                WHERE er.codice_prescrizione = ?
                ORDER BY er.data_erogazione DESC
                """,
                params=p_er,
            )
            if not df_er.empty:
                er_row = _df_records(df_er)[0]

    elif codice.startswith("PT"):
        input_type = "PIANO_TERAPEUTICO"
        df_pt_chk, _ = _query("SELECT * FROM PIANO_TERAPEUTICO WHERE UPPER(codice_piano) = :1", "SELECT * FROM PIANO_TERAPEUTICO WHERE UPPER(codice_piano) = ?", params=p)
        if df_pt_chk.empty:
            return JSONResponse({"error": f"Piano Terapeutico {codice} non trovato."}, status_code=404)
        pt_code = df_pt_chk["codice_piano"].iloc[0]
        p_pt = [pt_code] if ora else (pt_code,)
        df_pr, _ = _query("SELECT * FROM PRESCRIZIONE WHERE codice_piano = :1 ORDER BY data_prescrizione DESC", "SELECT * FROM PRESCRIZIONE WHERE codice_piano = ? ORDER BY data_prescrizione DESC", params=p_pt)
        if not df_pr.empty:
            pr_row = _df_records(df_pr)[0]
            p_pr_id = [pr_row["codice_prescrizione"]] if ora else (pr_row["codice_prescrizione"],)
            df_er, _ = _query(
                """
                SELECT er.*, f.principio_attivo, f.medicinale, f.confezione, f.classe, fm.nome_farmacia
                FROM EROGAZIONE er
                JOIN FARMACO f ON f.codice_aic = er.codice_aic
                JOIN FARMACIA fm ON fm.id_farmacia = er.id_farmacia
                WHERE er.codice_prescrizione = :1
                ORDER BY er.data_erogazione DESC
                """,
                """
                SELECT er.*, f.principio_attivo, f.medicinale, f.confezione, f.classe, fm.nome_farmacia
                FROM EROGAZIONE er
                JOIN FARMACO f ON f.codice_aic = er.codice_aic
                JOIN FARMACIA fm ON fm.id_farmacia = er.id_farmacia
                WHERE er.codice_prescrizione = ?
                ORDER BY er.data_erogazione DESC
                """,
                params=p_pr_id,
            )
            if not df_er.empty:
                er_row = _df_records(df_er)[0]
    else:
        return JSONResponse({"error": f"Formato codice '{codice}' non riconosciuto: inserisci un codice PT..., PR... o ER..."}, status_code=400)

    # Risalita al Piano Terapeutico completo (se collegato)
    target_pt_code = codice if input_type == "PIANO_TERAPEUTICO" else (pr_row["codice_piano"] if pr_row else None)
    if target_pt_code:
        p_pt = [target_pt_code] if ora else (target_pt_code,)
        df_pt, _ = _query(
            """
            SELECT pt.*, pz.sesso, pz.data_nascita, pz.comune_residenza, pz.asl,
                   m.cognome AS medico_cognome, m.nome AS medico_nome, m.specializzazione, m.codice_struttura AS medico_struttura,
                   s.denominazione AS struttura_denominazione, s.azienda_sanitaria, s.comune AS struttura_comune,
                   ind.descrizione AS indicazione_descrizione, ind.area_terapeutica, ind.codice_registro,
                   ra.nome_registro
            FROM PIANO_TERAPEUTICO pt
            JOIN PAZIENTE pz ON pz.codice_paziente = pt.codice_paziente
            JOIN MEDICO m ON m.codice_medico = pt.codice_medico
            JOIN STRUTTURA s ON s.codice_struttura = pt.codice_struttura
            JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione
            LEFT JOIN REGISTRO_AIFA ra ON ra.codice_registro = ind.codice_registro
            WHERE pt.codice_piano = :1
            """,
            """
            SELECT pt.*, pz.sesso, pz.data_nascita, pz.comune_residenza, pz.asl,
                   m.cognome AS medico_cognome, m.nome AS medico_nome, m.specializzazione, m.codice_struttura AS medico_struttura,
                   s.denominazione AS struttura_denominazione, s.azienda_sanitaria, s.comune AS struttura_comune,
                   ind.descrizione AS indicazione_descrizione, ind.area_terapeutica, ind.codice_registro,
                   ra.nome_registro
            FROM PIANO_TERAPEUTICO pt
            JOIN PAZIENTE pz ON pz.codice_paziente = pt.codice_paziente
            JOIN MEDICO m ON m.codice_medico = pt.codice_medico
            JOIN STRUTTURA s ON s.codice_struttura = pt.codice_struttura
            JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione
            LEFT JOIN REGISTRO_AIFA ra ON ra.codice_registro = ind.codice_registro
            WHERE pt.codice_piano = ?
            """,
            params=p_pt,
        )
        if not df_pt.empty:
            pt_row = _df_records(df_pt)[0]

    principio = (pt_row["principio_attivo"] if pt_row else None) or (er_row["principio_attivo"] if er_row else None)
    p_pa = [principio] if ora else (principio,)

    # 1. EMA & 2. AIFA
    df_ue, _ = _query("SELECT * FROM AUTORIZZAZIONE_UE WHERE LOWER(principio_attivo) = LOWER(:1)", "SELECT * FROM AUTORIZZAZIONE_UE WHERE LOWER(principio_attivo) = LOWER(?)", params=p_pa)
    ue_row = _df_records(df_ue)[0] if not df_ue.empty else None

    df_det, _ = _query(
        """
        SELECT d.* FROM DETERMINA_AIFA d
        JOIN DETERMINA_PRINCIPIO dp ON dp.id_determina = d.id_determina
        WHERE LOWER(dp.principio_attivo) = LOWER(:1)
        ORDER BY d.data_determina ASC
        """,
        """
        SELECT d.* FROM DETERMINA_AIFA d
        JOIN DETERMINA_PRINCIPIO dp ON dp.id_determina = d.id_determina
        WHERE LOWER(dp.principio_attivo) = LOWER(?)
        ORDER BY d.data_determina ASC
        """,
        params=p_pa,
    )
    det_rows = _df_records(df_det)
    det_ok = any(d.get("esito") == "Ammesso alla rimborsabilità" for d in det_rows)

    anomalies: list[str] = []
    chain: list[dict] = []

    # Anello 1: EMA
    chain.append({
        "ring": 1,
        "stage": "EMA (Autorizzazione UE)",
        "status": "ok" if (ue_row and ue_row.get("esito_parere") == "Positivo") else "warn",
        "code": ue_row["numero_procedura_ema"] if ue_row else "N/D",
        "date": ue_row.get("data_decisione_ce") if ue_row else None,
        "title": f"{ue_row['medicinale']} ({principio})" if ue_row else principio,
        "detail": f"Parere CHMP: {ue_row.get('esito_parere')} ({ue_row.get('data_parere_chmp')})" if ue_row else "Procedura EMA non censita",
    })

    # Anello 2: AIFA & GU
    first_det = det_rows[0] if det_rows else None
    chain.append({
        "ring": 2,
        "stage": "AIFA & Gazzetta Ufficiale",
        "status": "ok" if det_ok else "error",
        "code": (f"Det. {first_det['numero_determina']}" if first_det and first_det.get("numero_determina") else "Assente"),
        "date": first_det.get("gu_data") or (first_det.get("data_determina") if first_det else None),
        "title": first_det.get("esito") if first_det else "Nessuna determina AIFA",
        "detail": (
            f"GU n.{first_det['gu_numero']} del {first_det['gu_data']} · Classe {first_det.get('classe') or '-'}"
            if (first_det and first_det.get("gu_data")) else "Estremi Gazzetta Ufficiale non presenti"
        ),
    })
    if not det_ok:
        anomalies.append(f"Il principio attivo {principio} non risulta ammesso alla rimborsabilità SSN da AIFA.")

    # Anello 3 & 4 & 5: Atto Regionale / Struttura / Medico / Piano
    if pt_row:
        dt_em = pt_row["data_emissione"]
        p_aut = [pt_row["codice_struttura"], pt_row["principio_attivo"], pt_row["codice_indicazione"], dt_em, dt_em]
        df_aut, _ = _query(
            """
            SELECT ar.*, atto.protocollo, atto.data_atto, atto.tipo_atto
            FROM AUTORIZZAZIONE_REGIONALE ar
            JOIN ATTO_REGIONALE atto ON atto.id_atto = ar.id_atto
            WHERE ar.codice_struttura = :1
              AND LOWER(ar.principio_attivo) = LOWER(:2)
              AND ar.codice_indicazione = :3
              AND :4 >= ar.data_inizio
              AND (ar.data_fine IS NULL OR :5 <= ar.data_fine)
            """,
            """
            SELECT ar.*, atto.protocollo, atto.data_atto, atto.tipo_atto
            FROM AUTORIZZAZIONE_REGIONALE ar
            JOIN ATTO_REGIONALE atto ON atto.id_atto = ar.id_atto
            WHERE ar.codice_struttura = ?
              AND LOWER(ar.principio_attivo) = LOWER(?)
              AND ar.codice_indicazione = ?
              AND ? >= ar.data_inizio
              AND (ar.data_fine IS NULL OR ? <= ar.data_fine)
            """,
            params=p_aut if ora else tuple(p_aut),
        )
        aut_row = _df_records(df_aut)[0] if not df_aut.empty else None
        if not aut_row:
            anomalies.append(
                f"ANOMALIA STRUTTURA: {pt_row['struttura_denominazione']} ({pt_row['codice_struttura']}) NON aveva un'autorizzazione regionale valida per {principio} ({pt_row['codice_indicazione']}) alla data di emissione del piano ({dt_em})."
            )

        chain.append({
            "ring": 3,
            "stage": "Atto Regionale & Autorizzazione Centro",
            "status": "ok" if aut_row else "error",
            "code": (aut_row["protocollo"] or f"Atto #{aut_row['id_atto']}") if aut_row else "MANCANTE",
            "date": aut_row.get("data_inizio") if aut_row else dt_em,
            "title": (
                f"Autorizzazione attiva per {pt_row['struttura_denominazione']}"
                if aut_row else f"Autorizzazione regionale ASSENTE alla data {dt_em}"
            ),
            "detail": (
                f"Atto del {aut_row.get('data_atto') or 'N/D'} · Validità dal {aut_row['data_inizio']} ({aut_row['stato']})"
                if aut_row else f"Nessun atto regionale copriva {pt_row['codice_struttura']} su {pt_row['codice_indicazione']} il {dt_em}"
            ),
        })

        # Verifica registro struttura + medico
        cod_reg = pt_row.get("codice_registro")
        med_str_ok = pt_row["medico_struttura"] == pt_row["codice_struttura"]
        med_reg_ok = True
        str_reg_ok = True
        if cod_reg:
            df_sr, _ = _query(
                "SELECT COUNT(*) AS cnt FROM ABILITAZIONE_REGISTRO WHERE codice_struttura = :1 AND codice_registro = :2",
                "SELECT COUNT(*) AS cnt FROM ABILITAZIONE_REGISTRO WHERE codice_struttura = ? AND codice_registro = ?",
                params=[pt_row["codice_struttura"], cod_reg] if ora else (pt_row["codice_struttura"], cod_reg),
            )
            str_reg_ok = int(df_sr["cnt"].iloc[0]) > 0
            df_mr, _ = _query(
                "SELECT COUNT(*) AS cnt FROM ABILITAZIONE_MEDICO_REGISTRO WHERE codice_medico = :1 AND codice_registro = :2",
                "SELECT COUNT(*) AS cnt FROM ABILITAZIONE_MEDICO_REGISTRO WHERE codice_medico = ? AND codice_registro = ?",
                params=[pt_row["codice_medico"], cod_reg] if ora else (pt_row["codice_medico"], cod_reg),
            )
            med_reg_ok = int(df_mr["cnt"].iloc[0]) > 0

        if not med_str_ok:
            anomalies.append(f"Il medico {pt_row['codice_medico']} afferisce a {pt_row['medico_struttura']} anziché a {pt_row['codice_struttura']}.")

        chain.append({
            "ring": 4,
            "stage": "Centro Prescrittore, Registro AIFA & Medico",
            "status": "ok" if (med_str_ok and med_reg_ok and str_reg_ok) else "warn",
            "code": f"{pt_row['codice_struttura']} · {pt_row['codice_medico']}",
            "date": None,
            "title": f"Dott. {pt_row['medico_cognome']} {pt_row['medico_nome']} ({pt_row['specializzazione']})",
            "detail": (
                f"{pt_row['struttura_denominazione']} · Registro {cod_reg or 'N/R'} "
                f"(Struttura: {'OK' if str_reg_ok else 'Non abil.'}, Medico: {'OK' if med_reg_ok else 'Non abil.'})"
            ),
        })

        # Anello 5: Piano Terapeutico & Paziente
        df_cnt_pt, _ = _query(
            """
            SELECT (SELECT COUNT(*) FROM PRESCRIZIONE WHERE codice_piano = :1) AS tot_pr,
                   (SELECT COUNT(*) FROM VISITA_FOLLOWUP WHERE codice_piano = :2) AS tot_vf
            """ + (" FROM DUAL" if ora else ""),
            """
            SELECT (SELECT COUNT(*) FROM PRESCRIZIONE WHERE codice_piano = ?) AS tot_pr,
                   (SELECT COUNT(*) FROM VISITA_FOLLOWUP WHERE codice_piano = ?) AS tot_vf
            """,
            params=[pt_row["codice_piano"], pt_row["codice_piano"]] if ora else (pt_row["codice_piano"], pt_row["codice_piano"]),
        )
        tot_pr = int(df_cnt_pt["tot_pr"].iloc[0])
        tot_vf = int(df_cnt_pt["tot_vf"].iloc[0])

        chain.append({
            "ring": 5,
            "stage": "Piano Terapeutico & Paziente",
            "status": "ok" if aut_row else "warn",
            "code": f"{pt_row['codice_piano']} · {pt_row['codice_paziente']}",
            "date": f"{pt_row['data_emissione']} → {pt_row['data_scadenza']}",
            "title": f"Paziente {pt_row['codice_paziente']} ({pt_row['asl']}) · {pt_row['area_terapeutica']}",
            "detail": f"Indicazione {pt_row['codice_indicazione']} · Posologia: {pt_row['posologia']} · {tot_pr} prescrizioni, {tot_vf} visite follow-up",
        })
    else:
        tot_vf = 0
        chain.append({
            "ring": 3,
            "stage": "Atto Regionale, Centro & Piano Terapeutico",
            "status": "error",
            "code": "CATENA INTERROTTA",
            "date": None,
            "title": "Impossibile risalire a Piano Terapeutico, Medico e Struttura",
            "detail": "L'erogazione non è agganciata ad alcuna prescrizione valida nel database, quindi manca la copertura di un Piano Terapeutico.",
        })

    # Anello 6: Prescrizione
    if pr_row:
        pr_dt = pr_row["data_prescrizione"]
        in_window = True
        if pt_row:
            in_window = pt_row["data_emissione"] <= pr_dt <= pt_row["data_scadenza"]
            if not in_window:
                anomalies.append(
                    f"ANOMALIA VALIDITÀ PIANO: la prescrizione {pr_row['codice_prescrizione']} del {pr_dt} cade fuori dalla validità del piano {pt_row['codice_piano']} ({pt_row['data_emissione']} .. {pt_row['data_scadenza']})."
                )
        chain.append({
            "ring": 6,
            "stage": "Prescrizione Medica",
            "status": "ok" if in_window else "error",
            "code": pr_row["codice_prescrizione"],
            "date": pr_dt,
            "title": f"{pr_row['confezioni']} confezione/i prescritte sul piano {pr_row['codice_piano']}",
            "detail": (
                "Data prescrizione coerente con la finestra di validità del Piano Terapeutico."
                if in_window else f"FUORI VALIDITÀ PIANO ({pt_row['data_emissione']} → {pt_row['data_scadenza']})"
            ),
        })
    elif er_row:
        raw_pr = er_row.get("codice_prescrizione_raw") or "ASSENTE"
        anomalies.append(
            f"ANOMALIA GRAVE SENZA PRESCRIZIONE: l'erogazione {er_row['codice_erogazione']} riporta il riferimento '{raw_pr}', inesistente in PRESCRIZIONE."
        )
        chain.append({
            "ring": 6,
            "stage": "Prescrizione Medica",
            "status": "error",
            "code": f"{raw_pr} (INESISTENTE)",
            "date": None,
            "title": "Prescrizione medica assente o codice orfano",
            "detail": f"Il riferimento grezzo '{raw_pr}' non corrisponde ad alcuna ricetta registrata sul sistema.",
        })
    else:
        chain.append({
            "ring": 6,
            "stage": "Prescrizione Medica",
            "status": "info",
            "code": "Nessuna",
            "date": None,
            "title": "Nessuna prescrizione ancora emessa su questo piano",
            "detail": "Il piano terapeutico non ha ancora generato prescrizioni.",
        })

    # Anello 7: Erogazione & Follow-up
    if er_row:
        er_dt = er_row["data_erogazione"]
        dt_coherent = True
        pa_coherent = True
        if pr_row and er_dt < pr_row["data_prescrizione"]:
            dt_coherent = False
            anomalies.append(f"Data erogazione ({er_dt}) antecedente alla data prescrizione ({pr_row['data_prescrizione']}).")
        if pt_row and er_row["principio_attivo"].lower() != pt_row["principio_attivo"].lower():
            pa_coherent = False
            anomalies.append(f"Principio attivo AIC erogato ({er_row['principio_attivo']}) diverso dal piano ({pt_row['principio_attivo']}).")

        chain.append({
            "ring": 7,
            "stage": "Erogazione Farmaceutica & Follow-up",
            "status": "ok" if (dt_coherent and pa_coherent and pr_row is not None) else ("warn" if pr_row is None else "error"),
            "code": f"{er_row['codice_erogazione']} · AIC {er_row['codice_aic']}",
            "date": er_dt,
            "title": f"{er_row['medicinale']} — {er_row['nome_farmacia']} (€ {er_row['costo_euro']:,.2f})",
            "detail": f"{er_row['confezioni']} conf. ({er_row['confezione']}) · Canale: {er_row['canale']} · Visite follow-up sul piano: {tot_vf}",
        })
    else:
        chain.append({
            "ring": 7,
            "stage": "Erogazione Farmaceutica & Follow-up",
            "status": "info",
            "code": "In attesa",
            "date": None,
            "title": "Nessuna erogazione in farmacia associata",
            "detail": f"Visite di follow-up registrate sul piano: {tot_vf}",
        })

    is_conforme = len(anomalies) == 0
    return JSONResponse({
        "codice_input": codice,
        "tipo_input": input_type,
        "principio_attivo": principio,
        "codice_paziente": pt_row["codice_paziente"] if pt_row else None,
        "codice_piano": pt_row["codice_piano"] if pt_row else None,
        "codice_struttura": pt_row["codice_struttura"] if pt_row else None,
        "audit_status": "CONFORME" if is_conforme else "NON_CONFORME",
        "anomalies": anomalies,
        "chain": chain,
    })


async def api_assistant_status(request):
    return JSONResponse(get_llm_status(autostart_ollama=False))


async def api_assistant_config(request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Payload JSON non valido."}, status_code=400)

    status = save_llm_config(
        provider=body.get("provider"),
        gemini_api_key=body.get("gemini_api_key"),
        gemini_model=body.get("gemini_model"),
        ollama_url=body.get("ollama_url"),
        ollama_model=body.get("ollama_model"),
        persist_env=bool(body.get("persist_env", True)),
    )
    return JSONResponse({"ok": True, "status": status})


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
        res = ask_assistant(
            question=question,
            dialect=dialect,
            run_query_fn=_query,
            provider=body.get("provider") or "Auto",
            api_key=body.get("api_key") or "",
            model=body.get("model") or "",
        )
        if not res["ok"]:
            return JSONResponse(
                {
                    "ok": False,
                    "sql": res.get("sql", ""),
                    "source": res.get("source", ""),
                    "retries": res.get("retries", 0),
                    "error": res.get("error", "Query non valida."),
                },
                status_code=400,
            )

        df_res = res["df"]
        num_cols = df_res.select_dtypes(include="number").columns.tolist()
        cat_cols = [c for c in df_res.columns if c not in num_cols]
        chart_hint = None
        if num_cols and cat_cols and 1 < len(df_res) <= 35:
            chart_hint = {"x": cat_cols[0], "y": num_cols[0]}

        return JSONResponse({
            "ok": True,
            "sql": res["sql"],
            "source": res.get("source", ""),
            "retries": res.get("retries", 0),
            "summary": res.get("summary", ""),
            "engine": res["engine"],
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
    Route("/api/filiera", api_filiera_overview),
    Route("/api/filiera/principio/{nome:path}", api_principio_detail),
    Route("/api/tracciabilita/caso", api_tracciabilita_caso),
    Route("/api/compliance", api_compliance),
    Route("/api/regulatory", api_regulatory),
    Route("/api/atto/{id_atto:int}", api_atto_detail),
    Route("/api/indicazioni", api_indicazioni),
    Route("/api/simulate", api_simulate, methods=["POST"]),
    Route("/api/followup", api_followup),
    Route("/api/paziente/{codice}", api_paziente_detail),
    Route("/api/assistant", api_assistant, methods=["POST"]),
    Route("/api/assistant/status", api_assistant_status),
    Route("/api/assistant/config", api_assistant_config, methods=["POST"]),
    Mount("/static", StaticFiles(directory=STATIC_DIR), name="static"),
]

app = Starlette(debug=False, routes=routes)
