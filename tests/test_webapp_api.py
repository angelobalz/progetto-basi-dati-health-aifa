"""
End-to-end API & Static Assets test suite per webapp/server.py.
Avvia Uvicorn su 127.0.0.1:8055 e verifica tutti gli endpoint e il simulatore.
"""

import os
import subprocess
import sys
import time
import requests

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYTHON = os.path.join(BASE_DIR, ".venv", "Scripts", "python.exe")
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

        # 3. Struttura & Principio drawers
        s1 = requests.get(f"{BASE_URL}/api/struttura/STR001", timeout=5).json()
        assert s1["struttura"]["codice_struttura"] == "STR001"
        assert len(s1["autorizzazioni"]) > 0

        p1 = requests.get(f"{BASE_URL}/api/principio/ibrutinib", timeout=5).json()
        assert p1["principio_attivo"] == "ibrutinib"
        assert len(p1["confezioni_aic"]) > 0
        print("Drawer Struttura & Principio OK")

        # 4. Spending & Compliance
        sp = requests.get(f"{BASE_URL}/api/spending?area=Tutte", timeout=5).json()
        assert len(sp["pareto_principi"]) > 10
        assert len(sp["monthly_trend"]) > 12

        comp = requests.get(f"{BASE_URL}/api/compliance?area=Tutte", timeout=5).json()
        assert len(comp["non_compliant_piani"]) == 20
        assert len(comp["anomalous_erogazioni"]) == 100
        print("Spending & Compliance OK")

        # 5. Regulatory & Atto full-text viewer
        reg = requests.get(f"{BASE_URL}/api/regulatory?area=Tutte", timeout=5).json()
        assert len(reg["reception_times"]) == 4
        atti_with_text = [a for a in reg["atti_regionali"] if a["num_pagine_testo"] > 0]
        assert len(atti_with_text) > 0
        atto_det = requests.get(f"{BASE_URL}/api/atto/{atti_with_text[0]['id_atto']}", timeout=5).json()
        assert len(atto_det["pagine"]) > 0
        print(f"Regulatory & Atto Viewer OK (atto {atto_det['atto']['protocollo']}, {len(atto_det['pagine'])} pagine)")

        # 6. Follow-up & Paziente drawer
        fu = requests.get(f"{BASE_URL}/api/followup?area=Tutte&q=PAZ00002", timeout=5).json()
        assert any(p["codice_paziente"] == "PAZ00002" for p in fu["patients"])
        paz = requests.get(f"{BASE_URL}/api/paziente/PAZ00002", timeout=5).json()
        assert len(paz["visite"]) > 0
        print("Follow-up & Paziente Drawer OK")

        # 7. Simulator all 4 modes
        sim1 = requests.post(f"{BASE_URL}/api/simulate", json={"mode": "prescrivibilita", "codice_struttura": "STR001", "principio_attivo": "donanemab", "data_rif": "2026-09-30"}, timeout=5).json()
        assert sim1["status"] == "blocked"
        sim2 = requests.post(f"{BASE_URL}/api/simulate", json={"mode": "prescrivibilita", "codice_struttura": "STR001", "principio_attivo": "ibrutinib", "codice_indicazione": "IND0055", "data_rif": "2026-09-30"}, timeout=5).json()
        assert sim2["status"] == "ok"

        sim3 = requests.post(f"{BASE_URL}/api/simulate", json={"mode": "trigger_piano", "codice_medico": "MED0001", "codice_struttura": "STR004", "principio_attivo": "ibrutinib", "codice_indicazione": "IND0055", "data_emissione": "2026-09-30"}, timeout=5).json()
        assert sim3["status"] == "blocked" and sim3["oracle_code"] == "ORA-20010"

        sim4 = requests.post(f"{BASE_URL}/api/simulate", json={"mode": "trigger_prescrizione", "codice_piano": "PT000001", "data_prescrizione": "2028-01-01", "codice_aic": "043693100", "data_erogazione": "2028-01-02"}, timeout=5).json()
        assert sim4["status"] == "blocked" and sim4["oracle_code"] == "ORA-20020"

        atti_con_centri = [a for a in reg["atti_regionali"] if a["num_centri_autorizzati"] > 0]
        sim5 = requests.post(f"{BASE_URL}/api/simulate", json={"mode": "trigger_atto_sostitutivo", "id_atto_sostituito": atti_con_centri[0]["id_atto"], "data_nuovo_atto": "2026-09-30"}, timeout=5).json()
        assert sim5["affected_count"] > 0
        print("Simulator 4 modes OK")

        # 8. Assistant Text-to-SQL & Security Guardrail
        for q in (
            "Confronta le ASL per numero di pazienti e spesa media",
            "Quali sono i principi attivi più costosi?",
            "Quali piani terapeutici scadono nei prossimi 30 giorni?",
            "Mostra le erogazioni storiche non conformi",
            "Perché non posso prescrivere donanemab?",
            "Mostra le visite del paziente PAZ00002",
        ):
            ares = requests.post(f"{BASE_URL}/api/assistant", json={"question": q}, timeout=5).json()
            assert ares["ok"] is True and ares["row_count"] > 0, f"Assistant failed on {q}: {ares}"

        bad_res = requests.post(f"{BASE_URL}/api/assistant", json={"question": "DROP TABLE PAZIENTE"}, timeout=5)
        assert bad_res.status_code == 400 and bad_res.json()["ok"] is False
        print("Assistant & Read-Only Guardrail OK")
        print("\nALL WEBAPP API TESTS PASSED!")
    finally:
        proc.terminate()
        out, _ = proc.communicate(timeout=5)
        if out.strip():
            print("--- Uvicorn log ---")
            print(out)


if __name__ == "__main__":
    run_tests()
