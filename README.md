# Progetto Basi di Dati 2026/2027 — Traccia Health (Farmaci Innovativi)

Piattaforma informativa Oracle per la gestione del percorso regolatorio (EMA → AIFA → Regione Campania) e clinico (Piani Terapeutici, Prescrizioni, Erogazioni, Follow-up) dei farmaci innovativi e ad alto costo.

## Struttura del Repository

- `docker-compose.yml`: configurazione container Oracle Database Free (`23-slim`).
- `sql/`: deliverable SQL/PLSQL completi per la ricostruzione del DB su Oracle:
  - `01_ddl.sql`: schema relazionale normalizzato (23 tabelle, PK, FK, CHECK, 18 indici B-Tree, utente `health_readonly`).
  - `02_caricamento.sql`: popolamento completo dai 17 CSV puliti (da eseguire **prima** dei trigger per preservare le anomalie storiche).
  - `03_trigger.sql`: trigger operativi (chiusura automatica atti sostituiti, blocco piani/prescrizioni non autorizzate o scadute, controlli erogazioni e follow-up).
  - `04_procedure.sql`: funzioni e stored procedure (`FN_VERIFICA_PRESCRIVIBILITA`, `SP_AUDIT_ANOMALIE_STORICHE`, `SP_EMETTI_PIANO_TERAPEUTICO`, `SP_SOSTITUISCI_ATTO_REGIONALE`).
  - `05_query.sql`: viste analitiche e query statistiche richieste.
- `etl/`: pipeline Python di pulizia, normalizzazione e caricamento (`build_etl.py`, `load_oracle.py`, `etl_report.json`).
- `webapp/`: **Interfaccia Web Principale** (Starlette REST API + SPA Executive Dark-First con toggle Light, ECharts, Drawer dettagli, lettore integrale delibere regionali, Simulatore Trigger Dry-Run e Spotlight AI Dock fissa in basso su ogni schermata).
- `app/`: Data access layer condiviso (`db.py`), assistente Text-to-SQL automatico (`llm_assistant.py`) e **Dashboard Streamlit di backup** (`app.py` con barra AI fissa in basso `st.bottom`).
- `docs/`: documentazione concettuale/logica (`schema_concettuale_logico.md`) e relazione tecnica (`Relazione_Progetto_Health.pdf`).
- `tests/`: suite di verifica automatizzata (`verify_all.py`, `test_webapp_api.py`, `test_ui_agent.py`).

## Avvio Rapido

### 1. Web App Principale (Consigliata)
Su Windows puoi fare doppio click su `AVVIA.bat` oppure eseguire:
```powershell
& ".\.venv\Scripts\python.exe" ".\run_webapp.py"
```
Apri nel browser: `http://127.0.0.1:8050` (usa `Ctrl+K` o la barra fissa in basso per l'Assistente AI su qualunque schermata).

### 2. Condivisione e Deploy Online (Render / Streamlit Cloud)
- **Per chi clona il repository su Windows**: fai doppio click su `AVVIA.bat` — crea automaticamente `.venv`, installa `requirements.txt` e apre `http://127.0.0.1:8050` usando `app/preview_health.db` senza richiedere Oracle in locale.
- **Link pubblico gratuito su Render.com (Web App principale)**: connetti questo repository GitHub su Render (`New -> Blueprint`), che utilizza `render.yaml` (`uvicorn webapp.server:app --host 0.0.0.0 --port $PORT`).
- **Link pubblico gratuito su Streamlit Community Cloud (Interfaccia backup)**: punta al file `app/app.py`.

### 3. Dashboard Streamlit di Backup
```powershell
& ".\.venv\Scripts\streamlit.exe" run ".\app\app.py"
```
Apri nel browser: `http://127.0.0.1:8501`.

### 4. Modalità Oracle Live (Docker)
1. Avvia il database Oracle:
   ```powershell
   docker compose up -d
   ```
2. Attendi che il container sia `healthy` (`docker ps`) e carica schema, dati, trigger, procedure e viste:
   ```powershell
   & ".\.venv\Scripts\python.exe" ".\etl\load_oracle.py"
   ```
3. (Per l'assistente Text-to-SQL in sola lettura su Oracle) esegui come `SYS`/`SYSTEM` il blocco di creazione utente `health_readonly` riportato in fondo a `sql/01_ddl.sql`.
4. Avvia `run_webapp.py` (o `app/app.py`): rileveranno automaticamente Oracle Live!

## Consegna Finale
Per preparare il pacchetto richiesto dalla traccia (`gruppo_[NOME_GRUPPO]_Health/`):
- `sql/` (`01_ddl.sql` .. `05_query.sql`)
- `dashboard/` (`webapp/`, `run_webapp.py`, `app/app.py`, `app/db.py`, `app/requirements.txt`)
- `assistente/` (`app/llm_assistant.py`)
- `Relazione_Progetto_Health.pdf` (da `docs/`)
