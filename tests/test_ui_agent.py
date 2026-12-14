import subprocess
import time
import requests

STREAMLIT = r"d:\univerita\base di dati\progetto_health\.venv\Scripts\streamlit.exe"
APP = r"d:\univerita\base di dati\progetto_health\app\app.py"

proc = subprocess.Popen(
    [
        STREAMLIT,
        "run",
        APP,
        "--server.headless=true",
        "--server.address=127.0.0.1",
        "--server.port=8765",
        "--server.enableAgentApi=true",
    ],
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
    text=True,
)

try:
    for _ in range(30):
        try:
            r = requests.get("http://127.0.0.1:8765/_stcore/health", timeout=1)
            if r.text.strip() == "ok":
                break
        except Exception:
            pass
        time.sleep(0.5)
    else:
        raise RuntimeError("Streamlit healthcheck timeout")

    res = requests.post("http://127.0.0.1:8765/_stcore/agent/interact", json={}, timeout=15).json()
    print("Initial:", res.get("status"))
    assert res.get("status") == "ready", res
    sid = res["session_id"]

    pages = [
        "Spesa e farmaci",
        "Conformità e scadenze",
        "Regolatorio e simulatore",
        "Pazienti e follow-up",
    ]
    for p in pages:
        res = requests.post(
            "http://127.0.0.1:8765/_stcore/agent/interact",
            json={"session_id": sid, "widget_state": {"nav_page": p}},
            timeout=15,
        ).json()
        print(f"Page '{p}': {res.get('status')}")
        assert res.get("status") == "ready", f"Error on {p}: {res}"

    # Verifica st.bottom AI input su ogni schermata
    res_ai = requests.post(
        "http://127.0.0.1:8765/_stcore/agent/interact",
        json={"session_id": sid, "trigger": {"key": "global_bottom_ai_input", "value": "Perché non posso prescrivere donanemab?"}},
        timeout=15,
    ).json()
    print("Bottom AI dialog:", res_ai.get("status"))
    assert res_ai.get("status") == "ready", f"Bottom AI dialog error: {res_ai}"

    print("ALL 5 STREAMLIT PAGES + BOTTOM AI BAR VERIFIED!")
finally:
    proc.terminate()
    out, _ = proc.communicate(timeout=5)
    print("--- Server output ---")
    print(out)
