"""
End-to-end API & Static Assets test suite per webapp/server.py.
Avvia Uvicorn su 127.0.0.1:8055 e verifica tutti gli endpoint (inclusa Filiera, Audit 7 anelli e Assistente senza LIMIT).
"""

import os
import subprocess
import sys
import time
import requests

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYTHON = sys.executable
PORT = 8055
BASE_URL = f"http://127.0.0.1:{PORT}"


def run_tests():
    env = os.environ.copy()
    env["PYTHONPATH"] = BASE_DIR
    proc = subprocess.Popen(
        [PYTHON, "-m", "uvicorn", "webapp.server:app", "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
        cwd=BASE_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        for _ in range(30):
            try:
                r = requests.get(f"{BASE_URL}/api/meta", timeout=1)
                if r.status_code == 200:
                    break
            except Exception:
                pass
            time.sleep(0.3)
        else:
            raise RuntimeError("Webapp server startup timeout")

        # 1. Static files
        for path in ("/", "/static/styles.css", "/static/app.js", "/static/vendor/echarts.min.js"):
            r = requests.get(f"{BASE_URL}{path}", timeout=5)
            assert r.status_code == 200, f"Static {path} returned {r.status_code}"
        print("Static assets OK")

        # 2. Meta & Overview (Tutte + Oncologia)
        meta = requests.get(f"{BASE_URL}/api/meta", timeout=5).json()
        assert len(meta["strutture"]) >= 85
        assert len(meta["principi_attivi"]) >= 150

        ov_all = requests.get(f"{BASE_URL}/api/overview?area=Tutte", timeout=5).json()
        assert ov_all["kpis"]["totale_piani"] == 3853
        assert ov_all["kpis"]["totale_erogazioni"] == 15937
        assert len(ov_all["asl_summary"]) == 7

        ov_onc = requests.get(f"{BASE_URL}/api/overview?area=Oncologia", timeout=5).json()
        assert 0 < ov_onc["kpis"]["totale_piani"] < 3853
        print("Meta & Overview OK")

        # 3. Filiera end-to-end & Audit 7 anelli
        fil = requests.get(f"{BASE_URL}/api/filiera?area=Tutte", timeout=5).json()
        assert len(fil["funnel"]) == 7
        assert fil["funnel"][0]["count"] == 156
        assert len(fil["drugs"]) == 156
        assert len(fil["sample_cases"]) >= 4

        p_ib = requests.get(f"{BASE_URL}/api/filiera/principio/ibrutinib", timeout=5).json()
        assert p_ib["principio_attivo"] == "ibrutinib"
        assert p_ib["stato_filiera"] == "In uso clinico"
        assert len(p_ib["steps"]) == 7
        assert all(s["status"] == "done" for s in p_ib["steps"])

        # Lookup anche tramite nome commerciale (Imbruvica -> ibrutinib, Kisunla -> donanemab)
        p_brand = requests.get(f"{BASE_URL}/api/filiera/principio/Imbruvica", timeout=5).json()
        assert p_brand["principio_attivo"] == "ibrutinib"

        p_don = requests.get(f"{BASE_URL}/api/filiera/principio/donanemab", timeout=5).json()
        assert "Non rimborsabile" in p_don["stato_filiera"]
        assert p_don["steps"][1]["status"] == "blocked"

        # Audit caso conforme vs casi anomali
        ok_code = next(c["codice"] for c in fil["sample_cases"] if c["kind"] == "ok")
        ca_ok = requests.get(f"{BASE_URL}/api/tracciabilita/caso?codice={ok_code}", timeout=5).json()
        assert ca_ok["audit_status"] == "CONFORME" and len(ca_ok["chain"]) == 7

        err_code = next(c["codice"] for c in fil["sample_cases"] if c["kind"] == "err")
        ca_err = requests.get(f"{BASE_URL}/api/tracciabilita/caso?codice={err_code}", timeout=5).json()
        assert ca_err["audit_status"] == "NON_CONFORME" and len(ca_err["anomalies"]) > 0
        print("Filiera 7-stage & Case Audit 7-ring OK")

        # 4. Struttura, Spending, Compliance, Regulatory, Follow-up, Simulator
        s1 = requests.get(f"{BASE_URL}/api/struttura/STR001", timeout=5).json()
        assert s1["struttura"]["codice_struttura"] == "STR001"

        sp = requests.get(f"{BASE_URL}/api/spending?area=Tutte", timeout=5).json()
        assert len(sp["pareto_principi"]) > 10

        comp = requests.get(f"{BASE_URL}/api/compliance?area=Tutte", timeout=5).json()
        assert len(comp["non_compliant_piani"]) == 20
        assert len(comp["anomalous_erogazioni"]) == 100

        reg = requests.get(f"{BASE_URL}/api/regulatory?area=Tutte", timeout=5).json()
        assert len(reg["reception_times"]) == 4

        fu = requests.get(f"{BASE_URL}/api/followup?area=Tutte&q=PAZ00002", timeout=5).json()
        assert any(p["codice_paziente"] == "PAZ00002" for p in fu["patients"])

        sim1 = requests.post(f"{BASE_URL}/api/simulate", json={"mode": "prescrivibilita", "codice_struttura": "STR001", "principio_attivo": "donanemab", "data_rif": "2026-09-30"}, timeout=5).json()
        assert sim1["status"] == "blocked"
        print("Core views & Simulator OK")

        # 5. Assistant Status, Text-to-SQL senza LIMIT & Guardrail
        st_llm = requests.get(f"{BASE_URL}/api/assistant/status", timeout=5).json()
        assert "active_engine" in st_llm

        for q in (
            "Confronta le ASL per numero di pazienti e spesa media",
            "Perché non posso prescrivere donanemab?",
            "Mostra le visite del paziente PAZ00002",
        ):
            ares = requests.post(f"{BASE_URL}/api/assistant", json={"question": q}, timeout=65).json()
            assert ares["ok"] is True and ares["row_count"] > 0, f"Assistant failed on {q}: {ares}"
            assert "LIMIT" not in ares["sql"].upper(), f"LIMIT found in SQL: {ares['sql']}"
            assert ares.get("summary"), f"Missing summary for {q}"

        bad_res = requests.post(f"{BASE_URL}/api/assistant", json={"question": "DROP TABLE PAZIENTE"}, timeout=5)
        assert bad_res.status_code == 400 and bad_res.json()["ok"] is False
        print("Assistant & Zero-LIMIT Read-Only Guardrail OK")
        print("\nALL WEBAPP API TESTS PASSED!")
    finally:
        proc.terminate()
        out, _ = proc.communicate(timeout=5)
        if out.strip():
            print("--- Uvicorn log ---")
            print(out)


if __name__ == "__main__":
    run_tests()
