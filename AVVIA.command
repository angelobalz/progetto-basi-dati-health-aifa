#!/bin/zsh
cd "$(dirname "$0")" || exit 1

if [ ! -x ".venv/bin/python" ]; then
    echo "Creazione ambiente virtuale Python..."
    python3 -m venv .venv
    echo "Installazione dipendenze..."
    .venv/bin/pip install -r requirements.txt
fi

if lsof -iTCP:8050 -sTCP:LISTEN -t >/dev/null 2>&1; then
    echo "Il server è già attivo su http://127.0.0.1:8050 — apro il browser..."
    open "http://127.0.0.1:8050"
    exit 0
fi

echo "Avvio Osservatorio Farmaci Innovativi su http://127.0.0.1:8050 ..."
(sleep 1.2 && open "http://127.0.0.1:8050") &
.venv/bin/python run_webapp.py
