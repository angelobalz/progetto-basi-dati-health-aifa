import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "app"))

from db import check_prescrivibilita, run_query
from llm_assistant import generate_sql_with_llm, validate_readonly_sql


def test_queries():
    print("--- Test 1: KPI & Viste ---")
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
            (SELECT COUNT(*) FROM V_EROGAZIONI_DETTAGLIO WHERE stato_conformita <> 'CONFORME') AS erogazioni_non_conformi
        """,
    )
    print(f"Engine: {mode}")
    print(df.to_dict(orient="records")[0])
    assert int(df["totale_piani"].iloc[0]) == 3853
    assert int(df["totale_erogazioni"].iloc[0]) == 15937
    assert int(df["piani_non_conformi"].iloc[0]) > 0
    assert int(df["erogazioni_non_conformi"].iloc[0]) > 0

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


def test_text_to_sql_security_and_examples():
    print("\n--- Test 4: Sicurezza Text-to-SQL ---")
    bad_queries = [
        "DROP TABLE PAZIENTE",
        "DELETE FROM PIANO_TERAPEUTICO",
        "INSERT INTO PAZIENTE VALUES ('X','M','2000-01-01','Napoli','ASL')",
        "SELECT * FROM PAZIENTE; DROP TABLE PAZIENTE",
        "UPDATE EROGAZIONE SET costo_euro = 0",
    ]
    for bq in bad_queries:
        ok, reason = validate_readonly_sql(bq)
        assert not ok, f"Query pericolosa non bloccata: {bq}"
    print(f"Tutte le {len(bad_queries)} query pericolose bloccate correttamente.")

    print("\n--- Test 5: Esempi Text-to-SQL della traccia ---")
    examples = [
        ("Quali pazienti stanno assumendo il farmaco ibrutinib?", True),
        ("Quali piani terapeutici scadono nei prossimi 30 giorni?", True),
        ("La nostra struttura è autorizzata a prescrivere ocrelizumab?", False),
        ("La nostra struttura è autorizzata a prescrivere darolutamide?", True),
        ("Il dott. X è abilitato al registro AIFA?", True),
        ("Quanti giorni passano in media tra Gazzetta Ufficiale e atto regionale?", True),
        ("Perché non posso prescrivere donanemab?", True),
    ]
    for q, expect_rows in examples:
        sql, src = generate_sql_with_llm(q, dialect="SQLite")
        ok, reason = validate_readonly_sql(sql)
        assert ok, f"SQL non valida per '{q}': {reason}"
        df, _ = run_query(sql, sql, readonly=True)
        print(f"  Q: {q} -> {len(df)} righe ({src})")
        if expect_rows:
            assert len(df) > 0, f"Nessun risultato per '{q}'"


if __name__ == "__main__":
    test_queries()
    test_text_to_sql_security_and_examples()
    print("\nALL TESTS PASSED!")
