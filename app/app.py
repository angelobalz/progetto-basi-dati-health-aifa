"""
Osservatorio Farmaci Innovativi — Regione Campania (Backup UI Streamlit)
Interfaccia di backup con tema Executive Dark-First e Assistente AI fisso in basso
su tutte le schermate tramite st.bottom + @st.dialog.
"""

from datetime import date
import streamlit as st

from db import check_prescrivibilita, oracle_available, run_query
from llm_assistant import ask_assistant, get_llm_status, save_llm_config

st.set_page_config(
    page_title="Osservatorio Farmaci Innovativi — Regione Campania",
    page_icon=":material/local_hospital:",
    layout="wide",
    initial_sidebar_state="expanded",
)


@st.cache_data(ttl=600, show_spinner=False)
def cached_query(sql_oracle: str, sql_sqlite: str | None = None, readonly: bool = False):
    return run_query(sql_oracle, sql_sqlite, readonly=readonly)


@st.dialog("Risposta Assistente SQL (Sola lettura · Zero LIMIT)", width="large")
def show_ai_dialog(question: str, dialect: str):
    st.markdown(f"**Domanda:** {question}")
    try:
        res = ask_assistant(question=question, dialect=dialect, run_query_fn=run_query)
        if not res["ok"]:
            st.error(res.get("error", "Query non valida"), title="Query bloccata dal controllo di sicurezza", icon=":material/gpp_bad:")
        else:
            df_res = res["df"]
            retry_txt = f" · Auto-corretta ({res['retries']} retry)" if res.get("retries") else ""
            st.caption(
                f"Motore: **{res.get('source', 'LLM')}**{retry_txt} · "
                f"Trovate **{len(df_res)}** righe in sola lettura (`{res['engine']}`)."
            )
            if res.get("summary"):
                st.info(res["summary"], icon=":material/auto_awesome:")
            if df_res.empty:
                st.warning("Nessun dato corrisponde alla richiesta.")
            else:
                num_cols = df_res.select_dtypes(include="number").columns.tolist()
                cat_cols = [c for c in df_res.columns if c not in num_cols]
                if num_cols and cat_cols and 1 < len(df_res) <= 30:
                    st.echarts_chart(
                        {
                            "tooltip": {"trigger": "axis"},
                            "grid": {"left": 10, "right": 16, "bottom": 32, "containLabel": True},
                            "dataset": {"source": df_res},
                            "xAxis": {"type": "category", "axisLabel": {"rotate": 20}},
                            "yAxis": {"type": "value", "name": num_cols[0]},
                            "series": [{"type": "bar", "encode": {"x": cat_cols[0], "y": num_cols[0]}}],
                        },
                        height=250,
                        alt=f"Grafico automatico di {num_cols[0]} per {cat_cols[0]}",
                    )
                st.dataframe(df_res, hide_index=True, width="stretch", alt="Risultato tabellare della query generata")
        if res.get("sql"):
            with st.expander("Mostra query SQL generata (conforme: zero LIMIT / FETCH)"):
                st.code(res["sql"], language="sql")
    except Exception as exc:
        st.error(f"Errore durante l'elaborazione: {exc}", title="Errore assistente")


# -----------------------------------------------------------------------------
# Sidebar essenziale: 5 viste + filtro globale + stato DB
# -----------------------------------------------------------------------------
is_oracle = oracle_available()
dialect = "Oracle" if is_oracle else "SQLite"

PAGES = [
    "Panoramica",
    "Filiera e tracciabilità",
    "Spesa e farmaci",
    "Conformità e scadenze",
    "Regolatorio e simulatore",
    "Pazienti e follow-up",
]

llm_st = get_llm_status(autostart_ollama=False)

with st.sidebar:
    st.markdown("## Osservatorio AIFA")
    st.caption("Regione Campania · Rif. 30/09/2026")

    active_page = st.radio(
        "Sezione",
        PAGES,
        key="nav_page",
    )

    st.divider()
    selected_area = st.selectbox(
        "Area terapeutica",
        ["Tutte", "Oncologia", "Ematologia", "Neurologia", "Immunologia"],
        key="area_filter",
    )

    st.divider()
    st.caption(f"Database: **{'Oracle Live' if is_oracle else 'Preview Locale (SQLite)'}**")
    st.caption(f"Motore LLM: **{llm_st['active_engine']}**")
    with st.expander("Configura Motore LLM"):
        prov_sel = st.selectbox("Modalità", ["Auto", "Gemini", "Ollama"], index=["Auto", "Gemini", "Ollama"].index(llm_st["provider"]) if llm_st["provider"] in ("Auto", "Gemini", "Ollama") else 0)
        key_in = st.text_input("Gemini API Key (opzionale)", type="password", placeholder=llm_st["gemini_key_masked"] or "AIzaSy...")
        if st.button("Salva motore LLM", width="stretch"):
            save_llm_config(provider=prov_sel, gemini_api_key=key_in if key_in.strip() else None, persist_env=True)
            st.rerun()
    if st.button("Ricarica dati", icon=":material/refresh:", width="stretch"):
        st.cache_data.clear()
        st.rerun()

area_sql = "" if selected_area == "Tutte" else f"AND area_terapeutica = '{selected_area}'"
area_ind = "" if selected_area == "Tutte" else f"AND ind.area_terapeutica = '{selected_area}'"

# =============================================================================
# 1. PANORAMICA
# =============================================================================
if active_page == "Panoramica":
    st.title("Panoramica regionale", anchor=False)
    st.caption(f"Indicatori per ASL di residenza e strutture prescrittrici · Area: {selected_area}")

    kpi_ora = """
        SELECT
            (SELECT COUNT(DISTINCT codice_paziente) FROM PIANO_TERAPEUTICO) AS pazienti_terapia,
            (SELECT COUNT(*) FROM PIANO_TERAPEUTICO) AS totale_piani,
            (SELECT ROUND(SUM(costo_euro), 2) FROM EROGAZIONE) AS spesa_totale,
            (SELECT COUNT(*) FROM PIANO_TERAPEUTICO WHERE data_scadenza BETWEEN DATE '2026-09-30' AND DATE '2026-10-30') AS piani_scad_30g
        FROM DUAL
    """
    kpi_sq = """
        SELECT
            (SELECT COUNT(DISTINCT codice_paziente) FROM PIANO_TERAPEUTICO) AS pazienti_terapia,
            (SELECT COUNT(*) FROM PIANO_TERAPEUTICO) AS totale_piani,
            (SELECT ROUND(SUM(costo_euro), 2) FROM EROGAZIONE) AS spesa_totale,
            (SELECT COUNT(*) FROM PIANO_TERAPEUTICO WHERE data_scadenza BETWEEN '2026-09-30' AND '2026-10-30') AS piani_scad_30g
    """
    k = cached_query(kpi_ora, kpi_sq)[0].iloc[0]

    with st.grid(4, gap="medium"):
        st.metric("Pazienti in terapia", f"{int(k['pazienti_terapia']):,}", border=True, height="stretch")
        st.metric("Piani terapeutici", f"{int(k['totale_piani']):,}", border=True, height="stretch")
        st.metric("Spesa farmaceutica", f"€ {float(k['spesa_totale']) / 1e6:,.1f} M", border=True, height="stretch")
        st.metric("Piani in scadenza (30 gg)", f"{int(k['piani_scad_30g']):,}", border=True, height="stretch")

    q_asl = f"""
        SELECT pz.asl AS asl_residenza,
               COUNT(DISTINCT pt.codice_paziente) AS pazienti,
               ROUND(COALESCE(SUM(er.costo_euro), 0) / 1000000.0, 2) AS spesa_mln,
               ROUND(COALESCE(SUM(er.costo_euro), 0) / NULLIF(COUNT(DISTINCT pt.codice_paziente), 0), 2) AS spesa_media_paziente
        FROM PAZIENTE pz
        JOIN PIANO_TERAPEUTICO pt ON pt.codice_paziente = pz.codice_paziente
        JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione
        LEFT JOIN PRESCRIZIONE pr ON pr.codice_piano = pt.codice_piano
        LEFT JOIN EROGAZIONE er ON er.codice_prescrizione = pr.codice_prescrizione
        WHERE 1=1 {area_ind}
        GROUP BY pz.asl
        ORDER BY spesa_mln DESC
    """
    df_asl, _ = cached_query(q_asl, q_asl)

    q_str_all = f"""
        SELECT s.denominazione,
               COUNT(DISTINCT pt.codice_paziente) AS pazienti,
               ROUND(COALESCE(SUM(er.costo_euro), 0) / 1000000.0, 2) AS spesa_mln
        FROM STRUTTURA s
        JOIN PIANO_TERAPEUTICO pt ON pt.codice_struttura = s.codice_struttura
        JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione
        LEFT JOIN PRESCRIZIONE pr ON pr.codice_piano = pt.codice_piano
        LEFT JOIN EROGAZIONE er ON er.codice_prescrizione = pr.codice_prescrizione
        WHERE 1=1 {area_ind}
        GROUP BY s.denominazione
        ORDER BY spesa_mln DESC
    """
    df_str, _ = cached_query(q_str_all, q_str_all)
    df_str = df_str.head(10)

    col_l, col_r = st.columns(2, gap="medium")
    with col_l:
        with st.container(border=True):
            st.subheader("Spesa per ASL di residenza (M€)")
            st.echarts_chart(
                {
                    "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}},
                    "grid": {"left": 10, "right": 16, "top": 16, "bottom": 40, "containLabel": True},
                    "dataset": {"source": df_asl},
                    "xAxis": {"type": "category", "axisLabel": {"rotate": 20}},
                    "yAxis": {"type": "value", "name": "Milioni €"},
                    "series": [{"type": "bar", "name": "Spesa (M€)", "encode": {"x": "asl_residenza", "y": "spesa_mln"}}],
                },
                height=310,
                alt="Spesa farmaceutica per ASL di residenza",
            )

    with col_r:
        with st.container(border=True):
            st.subheader("Top 10 strutture prescrittrici (M€)")
            df_str_plot = df_str.sort_values("spesa_mln", ascending=True)
            st.echarts_chart(
                {
                    "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}},
                    "grid": {"left": 10, "right": 24, "top": 16, "bottom": 16, "containLabel": True},
                    "dataset": {"source": df_str_plot},
                    "xAxis": {"type": "value", "name": "Milioni €"},
                    "yAxis": {"type": "category", "axisLabel": {"width": 190, "overflow": "truncate"}},
                    "series": [{"type": "bar", "name": "Spesa (M€)", "encode": {"x": "spesa_mln", "y": "denominazione"}}],
                },
                height=310,
                alt="Prime dieci strutture prescrittrici per spesa",
            )

# =============================================================================
# 1B. FILIERA E TRACCIABILITÀ END-TO-END
# =============================================================================
elif active_page == "Filiera e tracciabilità":
    st.title("Filiera e tracciabilità end-to-end", anchor=False)
    st.caption(f"Percorso completo EMA → AIFA / GU → Regione Campania → Centri → Piani / Erogazioni / Follow-up · Area: {selected_area}")

    df_fil, _ = cached_query(
        f"SELECT * FROM V_FILIERA_FARMACO WHERE 1=1 {area_sql} ORDER BY spesa_totale_euro DESC, principio_attivo ASC",
        f"SELECT * FROM V_FILIERA_FARMACO WHERE 1=1 {area_sql} ORDER BY spesa_totale_euro DESC, principio_attivo ASC",
    )

    with st.grid(4, gap="medium"):
        st.metric("Principi a catalogo", f"{len(df_fil):,}", border=True)
        st.metric("Determinati AIFA", f"{int((df_fil['num_determine_aifa'] > 0).sum()):,}", border=True)
        st.metric("Recepiti in Regione", f"{int((df_fil['num_atti_regionali'] > 0).sum()):,}", border=True)
        st.metric("In uso clinico", f"{int(((df_fil['num_piani'] > 0) | (df_fil['num_erogazioni'] > 0)).sum()):,}", border=True)

    with st.container(border=True):
        st.subheader("Esplora tutti i passaggi di un principio attivo")
        pa_list = df_fil["principio_attivo"].tolist()
        def_idx = pa_list.index("ibrutinib") if "ibrutinib" in pa_list else 0
        sel_pa = st.selectbox("Seleziona principio attivo", pa_list, index=def_idx)
        row_pa = df_fil.loc[df_fil["principio_attivo"] == sel_pa].iloc[0]
        st.markdown(
            f"**Stato filiera:** `{row_pa['stato_filiera']}` · **Medicinale:** `{row_pa['medicinale'] or 'N/D'}` · "
            f"**ATC:** `{row_pa['codice_atc'] or 'N/D'}` · **Spesa erogata:** € {float(row_pa['spesa_totale_euro']):,.2f}"
        )
        tappe_df = [
            {"Tappa": "1. EMA (UE)", "Data": row_pa["data_decisione_ce"] or row_pa["data_parere_chmp"], "Esito / Stato": row_pa["esito_ema"] or "Assente"},
            {"Tappa": "2. AIFA & Gazzetta Ufficiale", "Data": row_pa["prima_gu_data"] or row_pa["prima_data_determina"], "Esito / Stato": row_pa["esito_aifa"] or "Non valutato"},
            {"Tappa": "3. Recepimento Regione Campania", "Data": row_pa["prima_data_atto"], "Esito / Stato": f"{int(row_pa['num_atti_regionali'])} atti regionali"},
            {"Tappa": "4. Confezioni AIC & Registri", "Data": "-", "Esito / Stato": f"{int(row_pa['num_confezioni_aic'])} AIC · {int(row_pa['num_registri_aifa'])} registri"},
            {"Tappa": "5. Centri Ospedalieri Attivi", "Data": "-", "Esito / Stato": f"{int(row_pa['num_strutture_attive'])} strutture attive"},
            {"Tappa": "6. Piani, Prescrizioni & Erogazioni", "Data": "-", "Esito / Stato": f"{int(row_pa['num_piani'])} piani · {int(row_pa['num_erogazioni'])} erogazioni"},
            {"Tappa": "7. Visite di Follow-up", "Data": "-", "Esito / Stato": f"{int(row_pa['num_visite_followup'])} visite"},
        ]
        st.dataframe(tappe_df, hide_index=True, width="stretch")

    with st.container(border=True):
        st.subheader("Matrice completa della filiera (156 principi attivi)")
        st.dataframe(
            df_fil[["principio_attivo", "medicinale", "stato_filiera", "esito_ema", "esito_aifa", "num_atti_regionali", "num_strutture_attive", "num_piani", "num_erogazioni", "spesa_totale_euro"]],
            hide_index=True,
            width="stretch",
        )

# =============================================================================
# 2. SPESA E FARMACI
# =============================================================================
elif active_page == "Spesa e farmaci":
    st.title("Spesa e principi attivi", anchor=False)
    st.caption(f"Ripartizione per area terapeutica, curva di Pareto e andamento mensile · Area: {selected_area}")

    q_area = """
        SELECT COALESCE(area_terapeutica, 'Altro') AS area,
               ROUND(SUM(costo_euro) / 1000000.0, 2) AS spesa_mln
        FROM V_EROGAZIONI_DETTAGLIO
        GROUP BY COALESCE(area_terapeutica, 'Altro')
        ORDER BY spesa_mln DESC
    """
    df_area, _ = cached_query(q_area, q_area)

    q_pa = f"""
        SELECT v.principio_attivo,
               ROUND(SUM(v.costo_euro) / 1000000.0, 2) AS spesa_mln
        FROM V_EROGAZIONI_DETTAGLIO v
        WHERE 1=1 {area_sql}
        GROUP BY v.principio_attivo
        ORDER BY spesa_mln DESC
    """
    df_pa, _ = cached_query(q_pa, q_pa)
    if not df_pa.empty:
        tot = df_pa["spesa_mln"].sum()
        df_pa["quota_cumulativa_pct"] = (100 * df_pa["spesa_mln"].cumsum() / tot).round(1)

    c1, c2 = st.columns([1, 1.5], gap="medium")
    with c1:
        with st.container(border=True):
            st.subheader("Spesa per area terapeutica")
            st.echarts_chart(
                {
                    "tooltip": {"trigger": "item", "formatter": "{b}: {c} M€ ({d}%)"},
                    "legend": {"bottom": 0},
                    "dataset": {"source": df_area},
                    "series": [
                        {
                            "type": "pie",
                            "radius": ["45%", "72%"],
                            "center": ["50%", "44%"],
                            "encode": {"itemName": "area", "value": "spesa_mln"},
                            "label": {"formatter": "{b}: {d}%"},
                        }
                    ],
                },
                height=330,
                alt="Ripartizione della spesa per area terapeutica",
            )
    with c2:
        with st.container(border=True):
            st.subheader("Top 15 principi attivi (Pareto)")
            df_top = df_pa.head(15)
            st.echarts_chart(
                {
                    "tooltip": {"trigger": "axis"},
                    "legend": {"top": 0},
                    "grid": {"left": 10, "right": 16, "bottom": 48, "containLabel": True},
                    "dataset": {"source": df_top},
                    "xAxis": {"type": "category", "axisLabel": {"rotate": 28}},
                    "yAxis": [
                        {"type": "value", "name": "Milioni €"},
                        {"type": "value", "name": "% Cum.", "min": 0, "max": 100},
                    ],
                    "series": [
                        {"type": "bar", "name": "Spesa (M€)", "encode": {"x": "principio_attivo", "y": "spesa_mln"}},
                        {"type": "line", "name": "% Cumulativa", "yAxisIndex": 1, "encode": {"x": "principio_attivo", "y": "quota_cumulativa_pct"}},
                    ],
                },
                height=330,
                alt="Analisi Pareto dei principi attivi più costosi",
            )

# =============================================================================
# 3. CONFORMITÀ E SCADENZE
# =============================================================================
elif active_page == "Conformità e scadenze":
    st.title("Conformità e scadenze", anchor=False)
    st.caption("Piani in scadenza al 30/09/2026 e audit delle anomalie storiche")

    q_scad_ora = """
        SELECT CASE
                   WHEN data_scadenza BETWEEN DATE '2026-09-30' AND DATE '2026-10-30' THEN 'Entro 30 gg'
                   WHEN data_scadenza BETWEEN DATE '2026-10-31' AND DATE '2026-11-29' THEN '31-60 gg'
                   ELSE '61-90 gg'
               END AS fascia,
               COUNT(*) AS piani
        FROM PIANO_TERAPEUTICO
        WHERE data_scadenza BETWEEN DATE '2026-09-30' AND DATE '2026-12-29'
        GROUP BY CASE
                   WHEN data_scadenza BETWEEN DATE '2026-09-30' AND DATE '2026-10-30' THEN 'Entro 30 gg'
                   WHEN data_scadenza BETWEEN DATE '2026-10-31' AND DATE '2026-11-29' THEN '31-60 gg'
                   ELSE '61-90 gg'
               END
    """
    df_scad, _ = cached_query(q_scad_ora, q_scad_ora.replace("DATE '", "'"))

    q_er_nc = """
        SELECT codice_erogazione, codice_prescrizione_raw, data_erogazione, principio_attivo,
               costo_euro, nome_farmacia, stato_conformita
        FROM V_EROGAZIONI_DETTAGLIO
        WHERE stato_conformita <> 'CONFORME'
        ORDER BY data_erogazione DESC
    """
    df_er_nc, _ = cached_query(q_er_nc, q_er_nc)

    with st.container(border=True):
        st.subheader("Piani in scadenza (90 gg)")
        st.echarts_chart(
            {
                "tooltip": {"trigger": "axis"},
                "grid": {"left": 10, "right": 16, "top": 16, "bottom": 20, "containLabel": True},
                "dataset": {"source": df_scad},
                "xAxis": {"type": "category"},
                "yAxis": {"type": "value", "name": "Piani"},
                "series": [{"type": "bar", "name": "Piani", "label": {"show": True, "position": "top"}, "encode": {"x": "fascia", "y": "piani"}}],
            },
            height=260,
            alt="Piani terapeutici in scadenza entro 30, 60 e 90 giorni",
        )

    with st.container(border=True):
        st.subheader(f"Erogazioni storiche non conformi ({len(df_er_nc)})")
        st.dataframe(df_er_nc, hide_index=True, width="stretch", alt="Elenco erogazioni storiche non conformi")

# =============================================================================
# 4. REGOLATORIO E SIMULATORE
# =============================================================================
elif active_page == "Regolatorio e simulatore":
    st.title("Regolatorio, delibere e prescrivibilità", anchor=False)
    st.caption("Verifica prescrivibilità per struttura e visualizzazione del testo integrale degli atti regionali")

    with st.container(border=True):
        st.subheader("La struttura può prescrivere questo farmaco?")
        df_str_list, _ = cached_query(
            "SELECT codice_struttura, denominazione FROM STRUTTURA WHERE flag_territoriale_extra = 'N' ORDER BY denominazione",
            "SELECT codice_struttura, denominazione FROM STRUTTURA WHERE flag_territoriale_extra = 'N' ORDER BY denominazione",
        )
        df_pa_list, _ = cached_query(
            "SELECT principio_attivo FROM PRINCIPIO_ATTIVO ORDER BY principio_attivo",
            "SELECT principio_attivo FROM PRINCIPIO_ATTIVO ORDER BY principio_attivo",
        )
        c1, c2, c3 = st.columns([1.4, 1.1, 0.8], vertical_alignment="bottom")
        with c1:
            str_choice = st.selectbox(
                "Struttura sanitaria",
                df_str_list["codice_struttura"].tolist(),
                format_func=lambda x: f"{x} - {df_str_list.loc[df_str_list['codice_struttura'] == x, 'denominazione'].iloc[0]}",
            )
        with c2:
            pa_choice = st.selectbox("Principio attivo", df_pa_list["principio_attivo"].tolist())
        with c3:
            dt_choice = st.date_input("Data verifica", value=date(2026, 9, 30))

        if st.button("Verifica autorizzazione", type="primary", icon=":material/fact_check:"):
            msg = check_prescrivibilita(str_choice, pa_choice, None, dt_choice.strftime("%Y-%m-%d"))
            if msg.startswith("AUTORIZZATA:"):
                st.success(msg, title="Struttura autorizzata", icon=":material/check_circle:")
            else:
                st.error(msg, title="Prescrizione non consentita", icon=":material/block:")

    with st.container(border=True):
        st.subheader("Visualizzatore testo integrale delibere regionali")
        df_atti, _ = cached_query(
            "SELECT a.id_atto, a.protocollo, a.data_atto, a.oggetto FROM ATTO_REGIONALE a WHERE EXISTS (SELECT 1 FROM TESTO_ATTO t WHERE t.id_atto = a.id_atto) ORDER BY a.data_atto DESC",
            "SELECT a.id_atto, a.protocollo, a.data_atto, a.oggetto FROM ATTO_REGIONALE a WHERE EXISTS (SELECT 1 FROM TESTO_ATTO t WHERE t.id_atto = a.id_atto) ORDER BY a.data_atto DESC",
        )
        if not df_atti.empty:
            sel_atto = st.selectbox(
                "Seleziona atto regionale con testo disponibile",
                df_atti["id_atto"].tolist(),
                format_func=lambda aid: f"{df_atti.loc[df_atti['id_atto'] == aid, 'protocollo'].iloc[0]} — {df_atti.loc[df_atti['id_atto'] == aid, 'oggetto'].iloc[0][:70]}",
            )
            df_pages, _ = run_query(
                "SELECT pagina, testo FROM TESTO_ATTO WHERE id_atto = :1 ORDER BY pagina ASC",
                "SELECT pagina, testo FROM TESTO_ATTO WHERE id_atto = ? ORDER BY pagina ASC",
                params=[int(sel_atto)] if is_oracle else (int(sel_atto),),
            )
            for _, row in df_pages.iterrows():
                with st.expander(f"Pagina {int(row['pagina'])}", expanded=(int(row["pagina"]) == 1)):
                    st.text(row["testo"])

# =============================================================================
# 5. PAZIENTI E FOLLOW-UP
# =============================================================================
elif active_page == "Pazienti e follow-up":
    st.title("Follow-up clinico", anchor=False)
    st.caption(f"Scale cliniche e storico visite paziente · Area: {selected_area}")

    q_scale = f"""
        SELECT vf.scala, COUNT(*) AS num_visite
        FROM VISITA_FOLLOWUP vf
        JOIN PIANO_TERAPEUTICO pt ON pt.codice_piano = vf.codice_piano
        JOIN INDICAZIONE ind ON ind.codice_indicazione = pt.codice_indicazione
        WHERE 1=1 {area_ind}
        GROUP BY vf.scala
        ORDER BY num_visite ASC
    """
    df_scale, _ = cached_query(q_scale, q_scale)

    with st.container(border=True):
        st.subheader("Visite registrate per scala clinica")
        st.echarts_chart(
            {
                "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}},
                "grid": {"left": 10, "right": 24, "top": 12, "bottom": 16, "containLabel": True},
                "dataset": {"source": df_scale},
                "xAxis": {"type": "value", "name": "Visite"},
                "yAxis": {"type": "category"},
                "series": [{"type": "bar", "name": "Visite", "encode": {"x": "num_visite", "y": "scala"}}],
            },
            height=max(280, 50 + 24 * len(df_scale)),
            alt="Visite di follow-up per scala clinica",
        )

    with st.container(border=True):
        st.subheader("Storico visite di un paziente")
        pz_input = st.text_input("Codice paziente", value="PAZ00002", placeholder="Es. PAZ00001")
        q_pz_ora = """
            SELECT vf.codice_visita, vf.codice_piano, pt.principio_attivo, vf.data_visita, vf.scala, vf.valore, nc.testo AS nota_clinica
            FROM VISITA_FOLLOWUP vf
            JOIN PIANO_TERAPEUTICO pt ON pt.codice_piano = vf.codice_piano
            LEFT JOIN NOTA_CLINICA nc ON nc.codice_visita = vf.codice_visita
            WHERE vf.codice_paziente = :1
            ORDER BY vf.data_visita ASC
        """
        df_pz, _ = run_query(q_pz_ora, q_pz_ora.replace(":1", "?"), params=[pz_input] if is_oracle else (pz_input,))
        if df_pz.empty:
            st.info(f"Nessuna visita trovata per `{pz_input}`.", title="Nessun risultato")
        else:
            st.dataframe(df_pz, hide_index=True, width="stretch", alt=f"Storico visite paziente {pz_input}")

# =============================================================================
# BARRA ASSISTENTE AI SEMPRE PRESENTE IN BASSO SU OGNI SCHERMATA (st.bottom)
# =============================================================================
with st.bottom:
    prompt_q = st.chat_input(
        "Chiedi ai dati in italiano (es. Quali piani scadono nei prossimi 30 giorni? · Solo lettura)",
        key="global_bottom_ai_input",
    )

if prompt_q:
    show_ai_dialog(prompt_q.strip(), dialect)
