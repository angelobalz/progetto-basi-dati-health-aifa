"""
Launcher unificato per la Web App principale (Starlette + Uvicorn).
"""

import os
import sys
import uvicorn

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

if __name__ == "__main__":
    host = os.getenv("WEBAPP_HOST", "0.0.0.0" if os.getenv("PORT") else "127.0.0.1")
    port = int(os.getenv("PORT") or os.getenv("WEBAPP_PORT", "8050"))
    print(f"Avvio Osservatorio Farmaci Innovativi su http://{host}:{port}")
    uvicorn.run("webapp.server:app", host=host, port=port, log_level="info")
