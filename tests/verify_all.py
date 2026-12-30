import os
import re
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE_DIR, "app"))

from db import check_prescrivibilita, run_query
from llm_assistant import ask_assistant, build_entity_grounding, validate_readonly_sql


def test_queries_and_filiera():
    print("--- Test 1: KPI & Viste (inclusa V_FILIERA_FARMACO) ---")
    df, mode = run_query(
        "",
        """
        SELECT
            (SELECT COUNT(DISTINCT codice_paziente) FROM PIANO_TERAPEUTICO) AS pazienti_terapia,
            (SELECT COUNT(*) FROM PIANO_TERAPEUTICO) AS totale_piani,
            (SELECT COUNT(*) FROM EROGAZIONE) AS totale_erogazioni,
            (SELECT ROUND(SUM(costo_euro), 2) FROM EROGAZIONE) AS spesa_totale,
            (SELECT COUNT(*) FROM PIANO_TERAPEUTICO WHERE data_scadenza BETWEEN '2026-09-30' AND '2026-10-30') AS piani_scad_30g,
            (SELECT COUNT(*) FROM V_PIANI_CONFORMITA WHERE stato_conformita <> 'CONFORME') AS piani_non_conformi,
            (SELECT COUNT(*) FROM V_EROGAZIONI_DETTAGLIO WHERE stato_conformita <> 'CONFORME') AS erogazioni_non_conformi,
            (SELECT COUNT(*) FROM V_FILIERA_FARMACO) AS principi_filiera
        """,
    )
    print(f"Engine: {mode}")
    row = df.to_dict(orient="records")[0]
    print(row)
    assert int(row["totale_piani"]) == 3853
    assert int(row["totale_erogazioni"]) == 15937
    assert int(row["principi_filiera"]) == 156
    assert int(row["piani_non_conformi"]) > 0
    assert int(row["erogazioni_non_conformi"]) > 0

    df_fil, _ = run_query(
        "SELECT stato_filiera, COUNT(*) AS cnt FROM V_FILIERA_FARMACO GROUP BY stato_filiera ORDER BY cnt DESC",
        "SELECT stato_filiera, COUNT(*) AS cnt FROM V_FILIERA_FARMACO GROUP BY stato_filiera ORDER BY cnt DESC",
    )
    print("\nDistribuzione V_FILIERA_FARMACO:")
    print(df_fil.to_string(index=False))
    assert int(df_fil["cnt"].sum()) == 156

    print("\n--- Test 2: Tempi medi GU -> Atto Regionale ---")
    df_t, _ = run_query(
        "",
        """
        SELECT COALESCE(area_terapeutica, 'Non specificata') AS area_terapeutica,
               COUNT(DISTINCT id_atto) AS atti_analizzati,
               ROUND(AVG(giorni_gu_atto), 1) AS media_giorni
        FROM V_TEMPI_RECEPIMENTO
        WHERE giorni_gu_atto >= 0
        GROUP BY COALESCE(area_terapeutica, 'Non specificata')
        ORDER BY media_giorni DESC
        """,
    )
    print(df_t.to_string(index=False))
    assert not df_t.empty

    print("\n--- Test 3: Verifica Prescrivibilità ---")
    msg_don = check_prescrivibilita("STR001", "donanemab", None, "2026-09-30")
    print("donanemab STR001:", msg_don)
    assert msg_don.startswith("NON PRESCRIVIBILE")

    msg_ib = check_prescrivibilita("STR001", "ibrutinib", "IND0055", "2026-09-30")
    print("ibrutinib STR001 IND0055:", msg_ib)
    assert msg_ib.startswith("AUTORIZZATA") or msg_ib.startswith("AUTORIZZAZIONE")


def test_no_limit_in_codebase():
    print("\n--- Test 4: Verifica assenza clausola SQL LIMIT nel codice sorgente ---")
    checked_files = [
        os.path.join(BASE_DIR, "sql", "05_query.sql"),
        os.path.join(BASE_DIR, "app", "db.py"),
        os.path.join(BASE_DIR, "app", "app.py"),
        os.path.join(BASE_DIR, "webapp", "server.py"),
    ]
    for path in checked_files:
        with open(path, "r", encoding="utf-8") as f:
            txt = f.read()
        m = re.search(r"\bLIMIT\s+\d+\b", txt, flags=re.I)
        assert m is None, f"Trovata clausola SQL LIMIT vietata in {path}: {m.group(0)}"
    print("Zero clausole SQL LIMIT in sql/05_query.sql, app/db.py, app/app.py e webapp/server.py.")


def test_text_to_sql_security_and_examples():
    print("\n--- Test 5: Sicurezza Text-to-SQL & Blocco LIMIT / FETCH / ROWNUM ---")
    bad_queries = [
        "DROP TABLE PAZIENTE",
        "DELETE FROM PIANO_TERAPEUTICO",
        "INSERT INTO PAZIENTE VALUES ('X','M','2000-01-01','Napoli','ASL')",
        "SELECT * FROM PAZIENTE; DROP TABLE PAZIENTE",
        "UPDATE EROGAZIONE SET costo_euro = 0",
        "SELECT * FROM PAZIENTE LIMIT 10",
        "SELECT * FROM PAZIENTE FETCH FIRST 10 ROWS ONLY",
        "SELECT * FROM PAZIENTE WHERE ROWNUM <= 10",
    ]
    for bq in bad_queries:
        ok, _ = validate_readonly_sql(bq)
        assert not ok, f"Query vietata non bloccata: {bq}"
    print(f"Tutte le {len(bad_queries)} query vietate (DML/DDL + LIMIT/FETCH/ROWNUM) bloccate correttamente.")

    print("\n--- Test 6: Entity Grounding (nomi commerciali e ospedali) ---")
    gr = build_entity_grounding("Quanti pazienti sono in cura al Cardarelli con Imbruvica?")
    print("Grounding hints:", gr["hints"])
    assert "ibrutinib" in gr["principi"]
    assert any(s["codice_struttura"] == "STR001" for s in gr["strutture"])

    print("\n--- Test 7: Pipeline completa Text-to-SQL senza LIMIT ---")
    examples = [
        ("Quanti pazienti sono in cura al Cardarelli con Imbruvica?", True),
        ("Qual è la struttura ospedaliera con la spesa più alta?", True),
        ("Quali piani terapeutici scadono nei prossimi 30 giorni?", True),
        ("Mostrami tutti i passaggi della filiera del farmaco ibrutinib", True),
        ("Perché non posso prescrivere donanemab?", True),
    ]
    for q, expect_rows in examples:
        res = ask_assistant(q, dialect="SQLite", run_query_fn=run_query)
        assert res["ok"], f"Pipeline fallita per '{q}': {res}"
        sql = res["sql"]
        assert "LIMIT" not in sql.upper(), f"LIMIT presente nella query generata per '{q}': {sql}"
        df = res["df"]
        print(f"  Q: {q} -> {len(df)} righe | {res['source']} | Sintesi: {res['summary'][:90]}")
        if expect_rows:
            assert len(df) > 0, f"Nessun risultato per '{q}'"


if __name__ == "__main__":
    test_queries_and_filiera()
    test_no_limit_in_codebase()
    test_text_to_sql_security_and_examples()
    print("\nALL TESTS PASSED!")
