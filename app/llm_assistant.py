"""
Assistente Text-to-SQL per la piattaforma Health (AIFA - Regione Campania).
Caratteristiche principali:
- Catena LLM ibrida: Gemini API (.env o chiave runtime) -> Auto-fallback Ollama locale -> Template deterministico di emergenza.
- Entity Grounding automatico sul DB reale (principi attivi, nomi commerciali/medicinali, strutture, ASL, medici, codici PT/PR/ER/PAZ).
- Conformità SQL accademica rigorosa: SOLO SELECT/WITH in sola lettura e DIVIETO ASSOLUTO di LIMIT / FETCH FIRST / ROWNUM
  (massimi/minimi con subquery MAX/MIN, classifiche top-N con DENSE_RANK()/RANK() OVER).
- Auto-correzione automatica (fino a 2 tentativi) in caso di errore di validazione o errore SQL del DBMS.
- Sintesi testuale concisa in italiano basata sui dati realmente estratti.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from typing import Callable

import requests
import sqlparse

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_PATH = os.path.join(BASE_DIR, ".env")

# Configurazione runtime aggiornabile via .env o via UI
_RUNTIME_CFG = {
    "provider": "Auto",  # "Auto" | "Gemini" | "Ollama" | "OpenAI"
    "gemini_api_key": "",
    "gemini_model": "gemini-2.5-flash",
    "ollama_url": "http://127.0.0.1:11434",
    "ollama_model": "",
    "openai_api_key": "",
    "openai_base_url": "https://api.openai.com/v1",
    "openai_model": "gpt-4o-mini",
}
_ENV_LOADED = False
_OLLAMA_AUTOSTART_TRIED = False
_ENTITY_CACHE: dict | None = None


def _load_dotenv(force: bool = False) -> None:
    global _ENV_LOADED
    if _ENV_LOADED and not force:
        return
    _ENV_LOADED = True
    env_vals: dict[str, str] = {}
    if os.path.exists(ENV_PATH):
        try:
            with open(ENV_PATH, "r", encoding="utf-8") as f:
                for raw in f:
                    line = raw.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    env_vals[k] = v
        except Exception:
            pass

    def _pick(key: str, default: str = "") -> str:
        return env_vals.get(key) or os.getenv(key, default)

    if _pick("LLM_PROVIDER"):
        _RUNTIME_CFG["provider"] = _pick("LLM_PROVIDER", "Auto")
    if _pick("GEMINI_API_KEY"):
        _RUNTIME_CFG["gemini_api_key"] = _pick("GEMINI_API_KEY")
    if _pick("GEMINI_MODEL"):
        _RUNTIME_CFG["gemini_model"] = _pick("GEMINI_MODEL", "gemini-2.5-flash")
    if _pick("OLLAMA_URL"):
        _RUNTIME_CFG["ollama_url"] = _pick("OLLAMA_URL", "http://127.0.0.1:11434")
    if _pick("OLLAMA_MODEL"):
        _RUNTIME_CFG["ollama_model"] = _pick("OLLAMA_MODEL")
    if _pick("OPENAI_API_KEY"):
        _RUNTIME_CFG["openai_api_key"] = _pick("OPENAI_API_KEY")
    if _pick("OPENAI_BASE_URL"):
        _RUNTIME_CFG["openai_base_url"] = _pick("OPENAI_BASE_URL", "https://api.openai.com/v1")
    if _pick("OPENAI_MODEL"):
        _RUNTIME_CFG["openai_model"] = _pick("OPENAI_MODEL", "gpt-4o-mini")


def save_llm_config(
    provider: str | None = None,
    gemini_api_key: str | None = None,
    gemini_model: str | None = None,
    ollama_url: str | None = None,
    ollama_model: str | None = None,
    persist_env: bool = True,
) -> dict:
    """Aggiorna la configurazione LLM a runtime e opzionalmente nel file locale .env (ignorato da git)."""
    _load_dotenv()
    if provider in ("Auto", "Gemini", "Ollama", "OpenAI"):
        _RUNTIME_CFG["provider"] = provider
    if gemini_api_key is not None:
        clean_k = gemini_api_key.strip()
        # Se arriva mascherata non sovrascriviamo
        if "..." not in clean_k:
            _RUNTIME_CFG["gemini_api_key"] = clean_k
    if gemini_model:
        _RUNTIME_CFG["gemini_model"] = gemini_model.strip()
    if ollama_url:
        _RUNTIME_CFG["ollama_url"] = ollama_url.strip().rstrip("/")
    if ollama_model is not None:
        _RUNTIME_CFG["ollama_model"] = ollama_model.strip()

    if persist_env:
        existing: dict[str, str] = {}
        if os.path.exists(ENV_PATH):
            try:
                with open(ENV_PATH, "r", encoding="utf-8") as f:
                    for raw in f:
                        line = raw.strip()
                        if line and not line.startswith("#") and "=" in line:
                            k, v = line.split("=", 1)
                            existing[k.strip()] = v.strip()
            except Exception:
                pass
        existing["LLM_PROVIDER"] = _RUNTIME_CFG["provider"]
        existing["GEMINI_API_KEY"] = _RUNTIME_CFG["gemini_api_key"]
        existing["GEMINI_MODEL"] = _RUNTIME_CFG["gemini_model"]
        existing["OLLAMA_URL"] = _RUNTIME_CFG["ollama_url"]
        if _RUNTIME_CFG["ollama_model"]:
            existing["OLLAMA_MODEL"] = _RUNTIME_CFG["ollama_model"]
        try:
            with open(ENV_PATH, "w", encoding="utf-8") as f:
                for k, v in existing.items():
                    f.write(f'{k}="{v}"\n')
        except Exception:
            pass

    return get_llm_status()


def _mask_key(k: str) -> str:
    if not k:
        return ""
    if len(k) <= 8:
        return "****"
    return f"{k[:4]}...{k[-4:]}"


def _probe_ollama(autostart: bool = False) -> tuple[bool, list[str]]:
    """Verifica se Ollama è attivo localmente e restituisce i modelli locali installati."""
    global _OLLAMA_AUTOSTART_TRIED
    _load_dotenv()
    base = _RUNTIME_CFG["ollama_url"].rstrip("/")

    def _fetch_tags() -> tuple[bool, list[str]]:
        try:
            r = requests.get(f"{base}/api/tags", timeout=1.2)
            if r.status_code == 200:
                models = [m.get("name", "") for m in r.json().get("models", []) if m.get("name")]
                # Escludiamo i tag :cloud di default se ci sono modelli locali GGUF scaricati
                local_models = [m for m in models if ":cloud" not in m.lower()]
                return True, (local_models or models)
        except Exception:
            pass
        return False, []

    ok, models = _fetch_tags()
    if ok:
        return True, models

    if autostart and not _OLLAMA_AUTOSTART_TRIED and os.getenv("OLLAMA_AUTOSTART", "1") != "0":
        _OLLAMA_AUTOSTART_TRIED = True
        ollama_bin = shutil.which("ollama") or ("/usr/local/bin/ollama" if os.path.exists("/usr/local/bin/ollama") else None)
        if ollama_bin and ("127.0.0.1" in base or "localhost" in base):
            try:
                subprocess.Popen(
                    [ollama_bin, "serve"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                for _ in range(8):
                    time.sleep(0.3)
                    ok, models = _fetch_tags()
                    if ok:
                        return True, models
            except Exception:
                pass

    return False, []


def _choose_best_ollama_model(models: list[str]) -> str:
    if not models:
        return ""
    pref = _RUNTIME_CFG.get("ollama_model", "")
    if pref and pref in models:
        return pref
    # Priorità a modelli specializzati in codice / SQL
    priority_keywords = ("qwen2.5-coder", "coder", "sql", "qwen", "deepseek", "llama3", "mistral", "gemma")
    for kw in priority_keywords:
        for m in models:
            if kw in m.lower() and ":cloud" not in m.lower():
                return m
    return models[0]


def get_llm_status(autostart_ollama: bool = False) -> dict:
    """Restituisce lo stato completo dei motori LLM configurati per il badge in UI."""
    _load_dotenv()
    provider = _RUNTIME_CFG["provider"]
    gem_key = _RUNTIME_CFG["gemini_api_key"] or os.getenv("GEMINI_API_KEY", "")
    oai_key = _RUNTIME_CFG["openai_api_key"] or os.getenv("OPENAI_API_KEY", "")

    need_ollama = provider == "Ollama" or (provider == "Auto" and not gem_key)
    ollama_ok, ollama_models = _probe_ollama(autostart=autostart_ollama and need_ollama)
    best_ollama = _choose_best_ollama_model(ollama_models)

    if provider == "Gemini" or (provider == "Auto" and gem_key):
        if gem_key:
            active = f"Gemini ({_RUNTIME_CFG['gemini_model']})"
            ready = True
        else:
            active = "Gemini selezionato (API Key mancante)"
            ready = False
    elif provider == "Ollama" or (provider == "Auto" and ollama_ok and best_ollama):
        if ollama_ok and best_ollama:
            short_m = best_ollama.split("/")[-1].split(":")[0]
            active = f"Ollama locale ({short_m})"
            ready = True
        else:
            active = "Ollama selezionato (servizio non raggiungibile)"
            ready = False
    elif oai_key:
        active = f"OpenAI API ({_RUNTIME_CFG['openai_model']})"
        ready = True
    else:
        active = "Modalità Offline (configura Gemini o avvia Ollama)"
        ready = False

    return {
        "provider": provider,
        "ready": ready,
        "active_engine": active,
        "has_gemini_key": bool(gem_key),
        "gemini_key_masked": _mask_key(gem_key),
        "gemini_model": _RUNTIME_CFG["gemini_model"],
        "ollama_url": _RUNTIME_CFG["ollama_url"],
        "ollama_available": ollama_ok,
        "ollama_models": ollama_models,
        "selected_ollama_model": best_ollama,
    }


# -----------------------------------------------------------------------------
# Schema, Mappa JOIN ed Esempi Few-Shot (Zero LIMIT)
# -----------------------------------------------------------------------------

SCHEMA_DESCRIPTION = """
Schema relazionale della piattaforma Farmaci Innovativi (EMA -> AIFA -> Regione Campania):
Data di riferimento operativo per piani attivi e scadenze: '2026-09-30'.

TABELLE:
1. PRINCIPIO_ATTIVO(principio_attivo PK, codice_atc)
2. AUTORIZZAZIONE_UE(numero_procedura_ema PK, principio_attivo FK, medicinale, data_parere_chmp, esito_parere, data_decisione_ce, indicazione_approvata)
   - esito_parere valori: 'Positivo', 'Negativo', 'Domanda ritirata', 'Positivo (autorizzazione ritirata)', 'Positivo (autorizzazione revocata)'
3. DETERMINA_AIFA(id_determina PK, numero_determina, data_determina, tipo_provvedimento, esito, classe, regime_fornitura, flag_registro_monitoraggio, gu_serie, gu_numero, gu_data)
   - esito valori: 'Ammesso alla rimborsabilità', 'Non ammesso alla rimborsabilità'
   - flag_registro_monitoraggio valori: 'SI', 'NO'
4. DETERMINA_PRINCIPIO(id_determina FK, principio_attivo FK, medicinale)
   - NOTA JOIN: per collegare DETERMINA_AIFA a un principio attivo DEVI SEMPRE fare JOIN con DETERMINA_PRINCIPIO su id_determina!
5. ATTO_REGIONALE(id_atto PK, protocollo, data_atto, tipo_atto, oggetto, id_determina_recepita FK->DETERMINA_AIFA, id_atto_sostituito FK->ATTO_REGIONALE, id_atto_richiamato FK->ATTO_REGIONALE, file_origine)
6. TESTO_ATTO(id_atto FK, pagina, testo)
7. FARMACO(codice_aic PK, principio_attivo FK, medicinale, confezione, codice_atc, classe, regime_fornitura, modalita_erogazione, canale_rendicontazione)
8. REGISTRO_AIFA(codice_registro PK, nome_registro)
9. INDICAZIONE(codice_indicazione PK, principio_attivo FK, descrizione, area_terapeutica, codice_registro FK)
   - area_terapeutica valori esatti: 'Oncologia', 'Ematologia', 'Neurologia', 'Immunologia'
10. STRUTTURA(codice_struttura PK, denominazione, azienda_sanitaria, tipo_struttura, comune, provincia, flag_territoriale_extra)
    - provincia valori: 'NA', 'SA', 'CE', 'AV', 'BN'
11. ABILITAZIONE_REGISTRO(id_abilitazione PK, codice_registro FK, codice_struttura FK, data_abilitazione, denominazione_raw)
    - Indica quali STRUTTURE sono abilitate a un REGISTRO_AIFA nazionale.
12. AUTORIZZAZIONE_REGIONALE(id_autorizzazione PK, id_atto FK, codice_struttura FK, denominazione_raw, principio_attivo FK, codice_indicazione FK, data_inizio, data_fine, stato)
    - Indica quali STRUTTURE sono autorizzate dalla REGIONE CAMPANIA a prescrivere un principio_attivo per una codice_indicazione.
    - stato valori: 'ATTIVA', 'CHIUSA', 'SOSPESA'
13. MEDICO(codice_medico PK, cognome, nome, specializzazione, codice_struttura FK)
14. ABILITAZIONE_MEDICO_REGISTRO(codice_medico FK, codice_registro FK)
15. PAZIENTE(codice_paziente PK, sesso, data_nascita, comune_residenza, asl)
    - sesso valori: 'M', 'F'
    - asl valori esatti: 'ASL Napoli 1 Centro', 'ASL Napoli 2 Nord', 'ASL Napoli 3 Sud', 'ASL Salerno', 'ASL Caserta', 'ASL Avellino', 'ASL Benevento'
16. DIAGNOSI(id_diagnosi PK, codice_paziente FK, data_diagnosi, codice_icd, descrizione, area_terapeutica)
17. PIANO_TERAPEUTICO(codice_piano PK, codice_paziente FK, codice_medico FK, codice_struttura FK, principio_attivo FK, codice_indicazione FK, posologia, data_emissione, data_scadenza)
18. PRESCRIZIONE(codice_prescrizione PK, codice_piano FK, data_prescrizione, confezioni)
19. FARMACIA(id_farmacia PK, nome_farmacia)
20. EROGAZIONE(codice_erogazione PK, codice_prescrizione FK, codice_prescrizione_raw, data_erogazione, codice_aic FK->FARMACO, confezioni, canale, costo_euro, id_farmacia FK)
    - canale valori: 'Distribuzione diretta', 'Distribuzione per conto'
    - NOTA JOIN: EROGAZIONE si collega a PIANO_TERAPEUTICO passando per PRESCRIZIONE (er.codice_prescrizione = pr.codice_prescrizione AND pr.codice_piano = pt.codice_piano), oppure direttamente usa la vista V_EROGAZIONI_DETTAGLIO!
21. VISITA_FOLLOWUP(codice_visita PK, codice_paziente FK, codice_piano FK, data_visita, scala, valore)
22. NOTA_CLINICA(codice_visita PK/FK->VISITA_FOLLOWUP, testo)

VISTE ANALITICHE PRONTE (PREFERISCILE QUANDO PERTINENTI PER EVITARE ERRORI DI JOIN):
- V_FILIERA_FARMACO(principio_attivo, codice_atc, medicinale, area_terapeutica, num_procedure_ema, data_parere_chmp, esito_ema, data_decisione_ce, num_determine_aifa, esito_aifa, prima_data_determina, prima_gu_data, num_atti_regionali, prima_data_atto, num_indicazioni, num_registri_aifa, num_confezioni_aic, num_strutture_attive, num_piani, num_pazienti, num_prescrizioni, num_erogazioni, spesa_totale_euro, num_visite_followup, stato_filiera)
  * stato_filiera valori: 'In uso clinico', 'Centri autorizzati (nessun piano)', 'Recepito in Regione (senza centri attivi)', 'Ammesso AIFA (attesa recepimento)', 'Non rimborsabile SSN (bocciato AIFA)', 'Solo valutazione EMA', 'Censito (senza iter EMA/AIFA)'
- V_PIANI_CONFORMITA(codice_piano, codice_paziente, asl_residenza, codice_medico, codice_struttura, struttura_denominazione, principio_attivo, codice_indicazione, area_terapeutica, codice_registro, data_emissione, data_scadenza, stato_conformita)
  * stato_conformita valori: 'CONFORME', 'NON_CONFORME_STRUTTURA'
- V_EROGAZIONI_DETTAGLIO(codice_erogazione, codice_prescrizione, codice_prescrizione_raw, data_erogazione, codice_aic, principio_attivo, medicinale, confezioni, canale, costo_euro, nome_farmacia, codice_piano, codice_paziente, asl_residenza, codice_struttura, struttura_denominazione, area_terapeutica, stato_conformita)
  * stato_conformita valori: 'CONFORME', 'NON_CONFORME_SENZA_PRESCRIZIONE', 'NON_CONFORME_PIANO_SCADUTO', 'NON_CONFORME_STRUTTURA'
- V_TEMPI_RECEPIMENTO(id_atto, protocollo, data_atto, numero_determina, data_determina, gu_numero, gu_data, principio_attivo, area_terapeutica, giorni_gu_atto)
"""


def _few_shot_examples(dialect: str) -> str:
    dt_ref = "DATE '2026-09-30'" if dialect == "Oracle" else "'2026-09-30'"
    dt_30 = "DATE '2026-10-30'" if dialect == "Oracle" else "'2026-10-30'"
    return f"""
ESEMPI CERTIFICATI (NOTA: VIETATO USARE LIMIT O FETCH FIRST!):

Esempio 1 — Massimo assoluto (SENZA LIMIT 1, usando subquery MAX che gestisce eventuali ex-aequo):
Domanda: "Qual è la struttura con la spesa più alta?"
```sql
WITH spesa_strutture AS (
    SELECT codice_struttura,
           struttura_denominazione,
           COUNT(DISTINCT codice_paziente) AS pazienti,
           ROUND(SUM(costo_euro), 2) AS spesa_totale_euro
    FROM V_EROGAZIONI_DETTAGLIO
    WHERE codice_struttura IS NOT NULL
    GROUP BY codice_struttura, struttura_denominazione
)
SELECT codice_struttura, struttura_denominazione, pazienti, spesa_totale_euro
FROM spesa_strutture
WHERE spesa_totale_euro = (SELECT MAX(spesa_totale_euro) FROM spesa_strutture)
```

Esempio 2 — Classifica Top-N esplicita (SENZA LIMIT, usando DENSE_RANK()):
Domanda: "Quali sono i 5 principi attivi più costosi?"
```sql
WITH classifica AS (
    SELECT principio_attivo,
           COUNT(*) AS num_erogazioni,
           ROUND(SUM(costo_euro), 2) AS spesa_totale_euro,
           DENSE_RANK() OVER (ORDER BY SUM(costo_euro) DESC) AS posizione
    FROM V_EROGAZIONI_DETTAGLIO
    GROUP BY principio_attivo
)
SELECT posizione, principio_attivo, num_erogazioni, spesa_totale_euro
FROM classifica
WHERE posizione <= 5
ORDER BY posizione, principio_attivo
```

Esempio 3 — Tracciabilità completa di un farmaco:
Domanda: "Mostrami tutti i passaggi della filiera del farmaco ibrutinib"
```sql
SELECT principio_attivo, medicinale, stato_filiera,
       data_parere_chmp, esito_ema, data_decisione_ce,
       esito_aifa, prima_data_determina, prima_gu_data,
       num_atti_regionali, prima_data_atto,
       num_strutture_attive, num_piani, num_erogazioni, spesa_totale_euro, num_visite_followup
FROM V_FILIERA_FARMACO
WHERE LOWER(principio_attivo) = 'ibrutinib'
```

Esempio 4 — Scadenze piani terapeutici (data riferimento 2026-09-30, SENZA LIMIT):
Domanda: "Quali piani terapeutici scadono nei prossimi 30 giorni?"
```sql
SELECT pt.codice_piano, pt.codice_paziente, pt.principio_attivo,
       s.denominazione AS struttura, pt.data_emissione, pt.data_scadenza
FROM PIANO_TERAPEUTICO pt
JOIN STRUTTURA s ON s.codice_struttura = pt.codice_struttura
WHERE pt.data_scadenza BETWEEN {dt_ref} AND {dt_30}
ORDER BY pt.data_scadenza ASC
```

Esempio 5 — Motivo non prescrivibilità / farmaci bocciati da AIFA:
Domanda: "Perché non posso prescrivere donanemab?"
```sql
SELECT dp.principio_attivo, dp.medicinale, d.tipo_provvedimento, d.esito, d.data_determina,
       ue.esito_parere AS esito_ema, ue.data_decisione_ce
FROM DETERMINA_AIFA d
JOIN DETERMINA_PRINCIPIO dp ON dp.id_determina = d.id_determina
LEFT JOIN AUTORIZZAZIONE_UE ue ON LOWER(ue.principio_attivo) = LOWER(dp.principio_attivo)
WHERE LOWER(dp.principio_attivo) = 'donanemab'
ORDER BY d.data_determina DESC
```
"""


# -----------------------------------------------------------------------------
# Entity Grounding sul DB Reale
# -----------------------------------------------------------------------------

_STOPWORDS = {
    "quali", "quale", "quanti", "quante", "quanto", "mostra", "mostrami", "dammi", "elenca",
    "tutti", "tutte", "sono", "hanno", "nella", "nelle", "dello", "della", "delle", "degli",
    "farmaco", "farmaci", "principio", "principi", "attivo", "attivi", "struttura", "strutture",
    "ospedale", "centro", "centri", "paziente", "pazienti", "piano", "piani", "terapeutico",
    "terapeutici", "spesa", "costo", "totale", "media", "medio", "regione", "regionale",
    "regionali", "campania", "aifa", "registro", "registri", "medico", "medici", "dott",
    "dottor", "dottoressa", "prescrivere", "autorizzata", "autorizzato", "autorizzati",
    "giorni", "mesi", "anno", "anni", "scadenza", "scadono", "assumendo", "terapia", "cura",
    "confronta", "numero", "perche", "perché", "posso", "nostra", "passaggi", "filiera",
    "erogazione", "erogazioni", "visita", "visite", "ricetta", "prescrizione", "prescrizioni",
}


def _get_entity_catalog() -> dict:
    global _ENTITY_CACHE
    if _ENTITY_CACHE is not None:
        return _ENTITY_CACHE
    try:
        from db import run_query

        df_pa, _ = run_query("SELECT principio_attivo, codice_atc FROM PRINCIPIO_ATTIVO", "SELECT principio_attivo, codice_atc FROM PRINCIPIO_ATTIVO", readonly=True)
        df_med_names, _ = run_query(
            "SELECT DISTINCT medicinale, principio_attivo FROM (SELECT medicinale, principio_attivo FROM FARMACO UNION SELECT medicinale, principio_attivo FROM AUTORIZZAZIONE_UE UNION SELECT medicinale, principio_attivo FROM DETERMINA_PRINCIPIO) WHERE medicinale IS NOT NULL",
            "SELECT DISTINCT medicinale, principio_attivo FROM (SELECT medicinale, principio_attivo FROM FARMACO UNION SELECT medicinale, principio_attivo FROM AUTORIZZAZIONE_UE UNION SELECT medicinale, principio_attivo FROM DETERMINA_PRINCIPIO) WHERE medicinale IS NOT NULL",
            readonly=True,
        )
        df_str, _ = run_query(
            "SELECT codice_struttura, denominazione, comune FROM STRUTTURA",
            "SELECT codice_struttura, denominazione, comune FROM STRUTTURA",
            readonly=True,
        )
        df_doc, _ = run_query(
            "SELECT codice_medico, cognome, nome, specializzazione, codice_struttura FROM MEDICO",
            "SELECT codice_medico, cognome, nome, specializzazione, codice_struttura FROM MEDICO",
            readonly=True,
        )
        _ENTITY_CACHE = {
            "principi": df_pa.to_dict(orient="records"),
            "medicinali": df_med_names.to_dict(orient="records"),
            "strutture": df_str.to_dict(orient="records"),
            "medici": df_doc.to_dict(orient="records"),
        }
        return _ENTITY_CACHE
    except Exception:
        return {"principi": [], "medicinali": [], "strutture": [], "medici": []}


def build_entity_grounding(question: str) -> dict:
    """
    Rileva codici esatti, principi attivi, nomi commerciali (medicinali), strutture e medici
    menzionati nella domanda dell'utente per ancorare il prompt ai valori reali del DB.
    """
    cat = _get_entity_catalog()
    q_low = question.lower()
    tokens = [t for t in re.findall(r"[a-zA-ZÀ-ÿ0-9/\-]{3,}", q_low) if t not in _STOPWORDS]

    hints: list[str] = []
    matched_pa: list[str] = []
    matched_str: list[dict] = []
    matched_doc: list[dict] = []

    # 1. Codici espliciti (PAZ, PT, PR, ER, STR, MED, IND, REG)
    for label, pat in (
        ("codice_paziente", r"\b(PAZ\d{4,6})\b"),
        ("codice_piano", r"\b(PT\d{5,7})\b"),
        ("codice_prescrizione", r"\b(PR\d{5,7})\b"),
        ("codice_erogazione", r"\b(ER\d{5,7})\b"),
        ("codice_struttura", r"\b(STR\d{3,4})\b"),
        ("codice_medico", r"\b(MED\d{3,5})\b"),
        ("codice_indicazione", r"\b(IND\d{3,5})\b"),
        ("codice_registro", r"\b(REG\d{3,5})\b"),
    ):
        for m in re.findall(pat, question, flags=re.I):
            hints.append(f"- Codice rilevato: {label} = '{m.upper()}'")

    # 2. Principi attivi
    for row in cat["principi"]:
        pa = str(row["principio_attivo"])
        pa_l = pa.lower()
        if pa_l in q_low or any(len(tok) >= 5 and tok in pa_l for tok in tokens):
            if pa not in matched_pa:
                matched_pa.append(pa)
                hints.append(f"- Principio attivo nel DB: principio_attivo = '{pa}' (ATC: {row.get('codice_atc')})")

    # 3. Nomi commerciali (Medicinale -> Principio attivo)
    for row in cat["medicinali"]:
        med = str(row["medicinale"] or "").strip()
        pa = str(row["principio_attivo"] or "").strip()
        if not med:
            continue
        med_base = med.lower().split()[0].strip(",;()")
        if len(med_base) >= 4 and med_base in tokens:
            if pa and pa not in matched_pa:
                matched_pa.append(pa)
            hints.append(f"- Nome commerciale '{med}' corrisponde nel DB a principio_attivo = '{pa}'")

    # 4. Strutture sanitarie (es. "Cardarelli", "Pascale", "Monaldi", "Federico II", "Ruggi", "Moscati")
    for row in cat["strutture"]:
        den = str(row["denominazione"] or "")
        den_l = den.lower()
        str_words = [w for w in re.findall(r"[a-zA-ZÀ-ÿ]{5,}", den_l) if w not in ("ospedaliera", "azienda", "ospedale", "universitaria", "istituto", "presidio", "clinica", "sanitaria", "napoli", "salerno", "caserta", "avellino", "benevento")]
        if any(w in q_low for w in str_words):
            matched_str.append(row)
            hints.append(f"- Struttura nel DB: codice_struttura = '{row['codice_struttura']}', denominazione = '{den}'")
            if len(matched_str) >= 4:
                break

    # 5. Medici per cognome (se la domanda parla di medico / dott.)
    if any(k in q_low for k in ("dott", "medico", "dr.", "prof")):
        for row in cat["medici"]:
            cog = str(row["cognome"] or "")
            if len(cog) >= 4 and re.search(rf"\b{re.escape(cog.lower())}\b", q_low):
                matched_doc.append(row)
                hints.append(
                    f"- Medico nel DB: codice_medico = '{row['codice_medico']}', cognome = '{cog}', nome = '{row['nome']}', codice_struttura = '{row['codice_struttura']}'"
                )

    return {
        "hints": hints[:12],
        "principi": matched_pa,
        "strutture": matched_str,
        "medici": matched_doc,
    }


# -----------------------------------------------------------------------------
# Validazione Rigorosa Sola Lettura & Anti-LIMIT
# -----------------------------------------------------------------------------

FORBIDDEN_KEYWORDS = {
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "CREATE",
    "REPLACE", "GRANT", "REVOKE", "MERGE", "EXEC", "EXECUTE", "CALL",
    "COMMIT", "ROLLBACK", "ATTACH", "PRAGMA",
}


def validate_readonly_sql(sql: str) -> tuple[bool, str]:
    """
    Verifica rigorosa che la query sia:
    1) Un singolo statement SELECT / WITH in sola lettura (nessuna DML/DDL).
    2) Priva di clausole LIMIT / FETCH FIRST / ROWNUM (vincolo accademico del corso).
    """
    if not sql or not sql.strip():
        return False, "Query SQL vuota."
    cleaned = sql.strip().rstrip(";")
    parsed = sqlparse.parse(cleaned)
    if len(parsed) != 1:
        return False, "È consentita l'esecuzione di una sola istruzione SELECT per volta."

    stmt = parsed[0]
    first_token = None
    non_string_words: list[str] = []

    for tok in stmt.flatten():
        if tok.ttype in (
            sqlparse.tokens.Whitespace,
            sqlparse.tokens.Newline,
            sqlparse.tokens.Comment.Single,
            sqlparse.tokens.Comment.Multiline,
        ) or tok.is_whitespace:
            continue
        if first_token is None:
            first_token = tok.value.upper()
        # Ignora il contenuto delle stringhe letterali '...'
        if tok.ttype not in (sqlparse.tokens.Literal.String.Single, sqlparse.tokens.Literal.String.Symbol):
            non_string_words.append(tok.value.upper())

    if first_token not in ("SELECT", "WITH"):
        return False, f"Operazione non consentita ({first_token}): consentite solo interrogazioni SELECT/WITH in sola lettura."

    tokens_upper = {
        tok.value.upper()
        for tok in stmt.flatten()
        if tok.ttype in (sqlparse.tokens.Keyword, sqlparse.tokens.Keyword.DML, sqlparse.tokens.Keyword.DDL)
    }
    bad = tokens_upper & FORBIDDEN_KEYWORDS
    if bad:
        return False, f"Parole chiave vietate rilevate nella query: {', '.join(sorted(bad))}."

    # Controllo rigoroso anti-LIMIT / FETCH FIRST / ROWNUM fuori dalle stringhe letterali
    word_set = set(non_string_words)
    if "LIMIT" in word_set:
        return (
            False,
            "Clausola LIMIT vietata: per massimi/minimi usa una subquery (WHERE col = (SELECT MAX(col) ...)), "
            "per classifiche top-N usa DENSE_RANK() OVER (ORDER BY ...) <= N, per gli elenchi non troncare l'SQL.",
        )
    if "ROWNUM" in word_set or ("FETCH" in word_set and ("ROWS" in word_set or "ROW" in word_set)):
        return (
            False,
            "Clausole FETCH FIRST / ROWNUM vietate: usa subquery con MAX/MIN per gli estremi oppure "
            "DENSE_RANK() OVER (ORDER BY ...) <= N in una CTE per le classifiche top-N.",
        )

    return True, "OK"


def extract_sql_from_response(text: str) -> str:
    if not text:
        return ""
    # Rimuove eventuali blocchi <think>...</think> di modelli locali
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I).strip()
    m = re.search(r"```(?:sql)?\s*(.*?)```", cleaned, flags=re.S | re.I)
    if m:
        return m.group(1).strip().rstrip(";")
    # Se il modello ha risposto direttamente con SELECT / WITH senza backtick
    m2 = re.search(r"((?:WITH|SELECT)\b.*)", cleaned, flags=re.S | re.I)
    if m2:
        return m2.group(1).strip().rstrip(";")
    return cleaned.strip().rstrip(";")


# -----------------------------------------------------------------------------
# Chiamata LLM & Prompt Builder
# -----------------------------------------------------------------------------

def _build_sql_prompt(
    question: str,
    dialect: str,
    grounding_hints: list[str],
    previous_sql: str = "",
    error_feedback: str = "",
) -> str:
    if dialect == "Oracle":
        dialect_rules = (
            "DIALETTO TARGET: Oracle SQL.\n"
            "- Per date letterali usa DATE 'YYYY-MM-DD' (es. DATE '2026-09-30').\n"
            "- Per formattare anno-mese usa TO_CHAR(colonna_data, 'YYYY-MM').\n"
            "- Usa COALESCE(col, default) oppure NVL(col, default)."
        )
    else:
        dialect_rules = (
            "DIALETTO TARGET: SQLite (compatibile ANSI SQL).\n"
            "- Per date letterali usa stringhe ISO 'YYYY-MM-DD' (es. '2026-09-30'), MAI la keyword DATE prima della stringa.\n"
            "- Per formattare anno-mese usa strftime('%Y-%m', colonna_data) (MAI TO_CHAR).\n"
            "- Usa COALESCE(col, default) (MAI NVL) e NON usare FULL OUTER JOIN o quantificatori >= ALL."
        )

    grounding_block = ""
    if grounding_hints:
        grounding_block = (
            "\nENTITÀ REALI RILEVATE NEL DATABASE PER QUESTA DOMANDA (USALE NELLA CLAUSOLA WHERE):\n"
            + "\n".join(grounding_hints)
            + "\n"
        )

    correction_block = ""
    if previous_sql or error_feedback:
        correction_block = f"""
ATTENZIONE — IL TENTATIVO PRECEDENTE HA FALLITO. CORREGGI LA QUERY!
Query precedente errata:
```sql
{previous_sql}
```
Errore rilevato: {error_feedback}
Genera ora una nuova query SELECT/WITH corretta che risolva esattamente l'errore sopra e NON usi LIMIT, FETCH FIRST o ROWNUM.
"""

    return f"""Sei un professore universitario di Basi di Dati ed esperto SQL sanitario.
Traduci la domanda dell'utente in una SINGOLA query SQL SELECT (o WITH ... SELECT) esatta, completa e in sola lettura.

{dialect_rules}

REGOLE OBBLIGATORIE (PENALITÀ GRAVE SE VIOLATE):
1. DIVIETO ASSOLUTO DI USARE `LIMIT`, `FETCH FIRST ... ROWS ONLY` o `ROWNUM`!
   - Se la domanda chiede un elenco ("quali piani...", "mostra le strutture...", "quali pazienti..."), restituisci TUTTE le tuple pertinenti ordinate con ORDER BY, SENZA alcun LIMIT.
   - Se la domanda chiede il massimo o il minimo ("quale struttura spende di più", "il farmaco più costoso"), usa una CTE `WITH ...` e filtra con `WHERE valore = (SELECT MAX(valore) FROM cte)` così da gestire correttamente anche eventuali pari merito.
   - Se la domanda chiede esplicitamente i "primi N" / "top N" (es. "i 5 farmaci più costosi"), usa una CTE con `DENSE_RANK() OVER (ORDER BY ... DESC) AS posizione` e filtra esternamente `WHERE posizione <= N`.
2. Rispondi ESCLUSIVAMENTE con un singolo blocco ```sql ... ``` senza testo aggiuntivo prima o dopo.
3. Usa SOLO tabelle, viste e colonne realmente esistenti nello schema sottostante. Preferisci `V_FILIERA_FARMACO` per domande sul percorso/stato regolatorio-clinico di un farmaco, `V_EROGAZIONI_DETTAGLIO` per domande su spesa ed erogazioni, `V_PIANI_CONFORMITA` per conformità dei piani e `V_TEMPI_RECEPIMENTO` per i tempi Gazzetta Ufficiale -> Atto Regionale.
4. Per confronti testuali su nomi/principi usa `LOWER(colonna) LIKE LOWER('%valore%')` oppure il valore esatto indicato nelle entità rilevate.
5. La data operativa corrente del sistema (per verificare piani attivi o scadenze nei prossimi 30/60/90 giorni) è '2026-09-30'.

{SCHEMA_DESCRIPTION}
{_few_shot_examples(dialect)}
{grounding_block}
{correction_block}
Domanda utente: {question}
"""


def _call_llm_text(
    prompt: str,
    provider: str = "Auto",
    api_key: str = "",
    model: str = "",
    timeout: int = 65,
) -> tuple[str | None, str]:
    """Invoca il primo motore LLM disponibile secondo la catena Gemini -> Ollama -> OpenAI."""
    _load_dotenv()
    eff_provider = provider if provider and provider != "Auto" else _RUNTIME_CFG["provider"]
    gem_key = api_key or _RUNTIME_CFG["gemini_api_key"] or os.getenv("GEMINI_API_KEY", "")
    gem_model = model or _RUNTIME_CFG["gemini_model"] or "gemini-2.5-flash"

    # 1. Gemini API
    if eff_provider in ("Gemini", "Auto") and gem_key:
        try:
            from google import genai

            client = genai.Client(api_key=gem_key)
            resp = client.models.generate_content(
                model=gem_model,
                contents=prompt,
            )
            if resp and resp.text:
                return resp.text, f"Gemini ({gem_model})"
        except Exception as e:
            if eff_provider == "Gemini":
                raise RuntimeError(f"Errore chiamata Gemini: {e}")

    # 2. Ollama locale (auto-detect + auto-start se installato)
    if eff_provider in ("Ollama", "OpenAI / Ollama", "Auto"):
        ollama_ok, ollama_models = _probe_ollama(autostart=True)
        chosen_ollama = (model if (model and model in ollama_models) else "") or _choose_best_ollama_model(ollama_models)
        if ollama_ok and chosen_ollama:
            try:
                base = _RUNTIME_CFG["ollama_url"].rstrip("/")
                r = requests.post(
                    f"{base}/api/chat",
                    json={
                        "model": chosen_ollama,
                        "messages": [{"role": "user", "content": prompt}],
                        "stream": False,
                        "options": {"temperature": 0, "num_predict": 550},
                    },
                    timeout=timeout,
                )
                r.raise_for_status()
                content = r.json().get("message", {}).get("content", "")
                if content:
                    short_m = chosen_ollama.split("/")[-1].split(":")[0]
                    return content, f"Ollama ({short_m})"
            except Exception as e:
                if eff_provider == "Ollama":
                    raise RuntimeError(f"Errore chiamata Ollama ({chosen_ollama}): {e}")

    # 3. OpenAI-compatible API
    oai_key = api_key or _RUNTIME_CFG["openai_api_key"] or os.getenv("OPENAI_API_KEY", "")
    oai_base = _RUNTIME_CFG["openai_base_url"] or os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
    oai_model = model or _RUNTIME_CFG["openai_model"] or "gpt-4o-mini"
    if eff_provider in ("OpenAI", "OpenAI / Ollama", "Auto") and oai_key:
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {oai_key}"}
        r = requests.post(
            f"{oai_base.rstrip('/')}/chat/completions",
            headers=headers,
            json={
                "model": oai_model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0,
            },
            timeout=timeout,
        )
        r.raise_for_status()
        content = r.json()["choices"][0]["message"]["content"]
        return content, f"OpenAI API ({oai_model})"

    return None, "Modalità Demo Offline"


def generate_sql_with_llm(
    question: str,
    dialect: str = "Oracle",
    provider: str = "Auto",
    api_key: str = "",
    model: str = "",
    previous_sql: str = "",
    error_feedback: str = "",
) -> tuple[str, str]:
    """
    Traduce la domanda in linguaggio naturale in SQL puro (senza LIMIT).
    Restituisce (sql_generato, fonte_usata).
    """
    grounding = build_entity_grounding(question)
    prompt = _build_sql_prompt(
        question=question,
        dialect=dialect,
        grounding_hints=grounding["hints"],
        previous_sql=previous_sql,
        error_feedback=error_feedback,
    )

    raw_text, source = _call_llm_text(prompt, provider=provider, api_key=api_key, model=model)
    if raw_text:
        sql = extract_sql_from_response(raw_text)
        return sql, source

    return _fallback_demo_sql(question, dialect, grounding), "Template Offline (configura Gemini o avvia Ollama)"


# -----------------------------------------------------------------------------
# Sintesi Testuale in Italiano dei Risultati
# -----------------------------------------------------------------------------

def summarize_sql_results(
    question: str,
    df,
    source: str,
    provider: str = "Auto",
    api_key: str = "",
) -> str:
    """
    Costruisce una risposta sintetica e fedele ai numeri estratti dal DB.
    Se Gemini è attivo usa una generazione rapida ancorata ai dati; altrimenti sintesi deterministica istantanea.
    """
    if df is None or df.empty:
        return "L'interrogazione è stata eseguita correttamente ma non ha restituito alcun record per i criteri richiesti."

    n_rows = len(df)
    cols = list(df.columns)
    preview_rows = df.head(8).to_dict(orient="records")

    _load_dotenv()
    eff_provider = provider if provider and provider != "Auto" else _RUNTIME_CFG["provider"]
    gem_key = api_key or _RUNTIME_CFG["gemini_api_key"] or os.getenv("GEMINI_API_KEY", "")

    if "Gemini" in source and gem_key and eff_provider in ("Auto", "Gemini"):
        try:
            from google import genai

            client = genai.Client(api_key=gem_key)
            sum_prompt = (
                "Rispondi in italiano in massimo 2 frasi chiare e concise alla domanda dell'utente, "
                "basandoti ESCLUSIVAMENTE sui dati SQL estratti qui sotto (non inventare nulla e cita le cifre principali).\n"
                f"Domanda: {question}\n"
                f"Totale righe estratte: {n_rows}\n"
                f"Prime righe risultato: {preview_rows}\n"
            )
            resp = client.models.generate_content(
                model=_RUNTIME_CFG["gemini_model"] or "gemini-2.5-flash",
                contents=sum_prompt,
            )
            if resp and resp.text:
                return resp.text.strip()
        except Exception:
            pass

    # Sintesi deterministica istantanea e fedele ai dati (0 latenza aggiuntiva per Ollama / Offline)
    first = preview_rows[0]
    if n_rows == 1:
        parts = []
        for k, v in list(first.items())[:6]:
            if v is not None and v != "":
                label = k.replace("_", " ")
                if isinstance(v, float) and ("euro" in k or "spesa" in k or "costo" in k):
                    parts.append(f"{label}: € {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", "."))
                else:
                    parts.append(f"{label}: {v}")
        return "Risultato puntuale — " + " · ".join(parts) + "."

    num_cols = df.select_dtypes(include="number").columns.tolist()
    cat_cols = [c for c in cols if c not in num_cols]
    lead_cat = cat_cols[0] if cat_cols else cols[0]
    top_label = first.get(lead_cat, "")

    if num_cols:
        main_num = num_cols[0]
        for pref in ("spesa", "costo", "euro", "media", "giorni", "piani", "pazienti", "num_", "totale"):
            hit = next((c for c in num_cols if pref in c), None)
            if hit:
                main_num = hit
                break
        top_val = first.get(main_num)
        if isinstance(top_val, (int, float)) and any(w in main_num for w in ("spesa", "costo", "euro")):
            tot_sum = float(df[main_num].sum())
            fmt_top = f"€ {float(top_val):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
            fmt_tot = f"€ {tot_sum:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
            return (
                f"Estratti {n_rows} record. Al primo posto figura «{top_label}» ({main_num.replace('_', ' ')}: {fmt_top}), "
                f"su un totale complessivo estratto di {fmt_tot}."
            )
        return (
            f"Estratti {n_rows} record. Il primo valore in elenco è «{top_label}» "
            f"con {main_num.replace('_', ' ')} pari a {top_val}."
        )

    sample_vals = ", ".join(str(r.get(lead_cat, "")) for r in preview_rows[:4] if r.get(lead_cat))
    extra = f" (tra cui: {sample_vals})" if sample_vals else ""
    return f"L'interrogazione ha individuato {n_rows} record corrispondenti{extra}."


# -----------------------------------------------------------------------------
# Pipeline Completa con Auto-Correzione (Retry su Errore di Validazione o SQL)
# -----------------------------------------------------------------------------

def ask_assistant(
    question: str,
    dialect: str,
    run_query_fn: Callable,
    provider: str = "Auto",
    api_key: str = "",
    model: str = "",
    max_retries: int = 2,
) -> dict:
    """
    Esegue l'intera pipeline Text-to-SQL:
    1. Blocco immediato se l'utente incolla direttamente comandi DML/DDL o query con LIMIT.
    2. Generazione SQL con Entity Grounding.
    3. Validazione AST (sola lettura + zero LIMIT/FETCH/ROWNUM).
    4. Esecuzione sul DB in sola lettura con auto-correzione (fino a max_retries) se fallisce.
    5. Sintesi testuale in italiano sui dati reali.
    """
    clean_q = (question or "").strip()
    if not clean_q:
        return {"ok": False, "error": "Inserisci una domanda in linguaggio naturale."}

    # Se l'utente sta testando direttamente un comando SQL vietato (es. DROP TABLE...), validiamo subito
    upper_q = clean_q.upper()
    if any(upper_q.startswith(kw) for kw in ("DROP ", "DELETE ", "INSERT ", "UPDATE ", "ALTER ", "TRUNCATE ", "CREATE ", "GRANT ")):
        ok, reason = validate_readonly_sql(clean_q)
        return {"ok": False, "sql": clean_q, "error": reason, "source": "Guardrail AST"}

    prev_sql = ""
    err_feedback = ""
    last_source = ""
    retries_used = 0

    for attempt in range(max_retries + 1):
        sql_gen, source = generate_sql_with_llm(
            question=clean_q,
            dialect=dialect,
            provider=provider,
            api_key=api_key,
            model=model,
            previous_sql=prev_sql,
            error_feedback=err_feedback,
        )
        last_source = source

        ok, reason = validate_readonly_sql(sql_gen)
        if not ok:
            if attempt < max_retries and not source.startswith("Template Offline"):
                prev_sql = sql_gen
                err_feedback = reason
                retries_used += 1
                continue
            return {
                "ok": False,
                "sql": sql_gen,
                "source": last_source,
                "retries": retries_used,
                "error": reason,
            }

        try:
            df_res, engine_used = run_query_fn(sql_gen, sql_gen, readonly=True)
            summary = summarize_sql_results(clean_q, df_res, last_source, provider=provider, api_key=api_key)
            return {
                "ok": True,
                "sql": sql_gen,
                "source": last_source,
                "engine": engine_used,
                "retries": retries_used,
                "summary": summary,
                "df": df_res,
            }
        except Exception as db_exc:
            err_msg = str(db_exc)
            if attempt < max_retries and not source.startswith("Template Offline"):
                prev_sql = sql_gen
                err_feedback = f"Errore esecuzione DBMS ({dialect}): {err_msg}"
                retries_used += 1
                continue
            return {
                "ok": False,
                "sql": sql_gen,
                "source": last_source,
                "retries": retries_used,
                "error": f"Errore nell'esecuzione della query generata: {err_msg}",
            }

    return {"ok": False, "sql": prev_sql, "source": last_source, "error": err_feedback or "Impossibile generare una query valida."}


# -----------------------------------------------------------------------------
# Fallback Offline Deterministico (Zero LIMIT, Grounding-Aware)
# -----------------------------------------------------------------------------

def _fallback_demo_sql(question: str, dialect: str, grounding: dict | None = None) -> str:
    """Fallback deterministico privo di qualsiasi clausola LIMIT / FETCH FIRST."""
    q = question.lower()
    gr = grounding or build_entity_grounding(question)
    dt_ref = "DATE '2026-09-30'" if dialect == "Oracle" else "'2026-09-30'"
    dt_plus30 = "DATE '2026-10-30'" if dialect == "Oracle" else "'2026-10-30'"
    dt_plus60 = "DATE '2026-11-29'" if dialect == "Oracle" else "'2026-11-29'"
    dt_plus90 = "DATE '2026-12-29'" if dialect == "Oracle" else "'2026-12-29'"

    matched_pa = gr["principi"][0] if gr.get("principi") else None
    matched_str = gr["strutture"][0]["codice_struttura"] if gr.get("strutture") else None

    # 0. Domande sulla filiera / passaggi di un farmaco
    if any(w in q for w in ("filiera", "passaggi", "percorso", "iter", "blocc", "tappe")):
        if matched_pa:
            return (
                "SELECT principio_attivo, medicinale, stato_filiera, data_parere_chmp, esito_ema, data_decisione_ce,\n"
                "       esito_aifa, prima_data_determina, prima_gu_data, num_atti_regionali, prima_data_atto,\n"
                "       num_strutture_attive, num_piani, num_erogazioni, spesa_totale_euro, num_visite_followup\n"
                "FROM V_FILIERA_FARMACO\n"
                f"WHERE LOWER(principio_attivo) = LOWER('{matched_pa}')"
            )
        return (
            "SELECT stato_filiera, COUNT(*) AS num_principi_attivi,\n"
            "       SUM(num_piani) AS totale_piani, ROUND(SUM(spesa_totale_euro), 2) AS spesa_totale_euro\n"
            "FROM V_FILIERA_FARMACO\n"
            "GROUP BY stato_filiera\n"
            "ORDER BY num_principi_attivi DESC"
        )

    # 1. Motivi di non prescrivibilità / farmaci non rimborsati
    if "donanemab" in q or "lecanemab" in q or "non ammesso" in q or "perché non posso" in q or "perche non posso" in q or "bocciat" in q:
        target = matched_pa or ("lecanemab" if "lecanemab" in q else ("donanemab" if "donanemab" in q else None))
        where_extra = (
            f"WHERE LOWER(dp.principio_attivo) = LOWER('{target}')"
            if target
            else "WHERE d.esito = 'Non ammesso alla rimborsabilità'"
        )
        return (
            "SELECT dp.principio_attivo, dp.medicinale, d.tipo_provvedimento, d.esito, d.data_determina\n"
            "FROM DETERMINA_AIFA d\n"
            "JOIN DETERMINA_PRINCIPIO dp ON dp.id_determina = d.id_determina\n"
            f"{where_extra}\n"
            "ORDER BY d.data_determina DESC"
        )

    # 2. Piani terapeutici in scadenza
    if "scadono" in q or "scadenza" in q or "30 giorni" in q or "60 giorni" in q or "90 giorni" in q:
        dt_end = dt_plus90 if "90" in q else (dt_plus60 if "60" in q else dt_plus30)
        return (
            "SELECT pt.codice_piano, pt.codice_paziente, pt.principio_attivo, s.denominazione AS struttura, pt.data_emissione, pt.data_scadenza\n"
            "FROM PIANO_TERAPEUTICO pt\n"
            "JOIN STRUTTURA s ON s.codice_struttura = pt.codice_struttura\n"
            f"WHERE pt.data_scadenza BETWEEN {dt_ref} AND {dt_end}\n"
            "ORDER BY pt.data_scadenza ASC"
        )

    # 3. Strutture / centri autorizzati per un farmaco
    if "autorizzata a prescrivere" in q or "quali strutture" in q or "centri autorizzati" in q or "ocrelizumab" in q:
        drug = matched_pa
        if not drug:
            m = re.search(r"(?:prescrivere|per)\s+([a-zA-Z0-9\-/]+)", q)
            drug = m.group(1) if (m and m.group(1) not in ("il", "la", "un", "una", "questo")) else "ocrelizumab"
        str_filter = f"\n  AND ar.codice_struttura = '{matched_str}'" if matched_str else ""
        return (
            "SELECT s.codice_struttura, s.denominazione, ar.principio_attivo, ar.codice_indicazione, ar.data_inizio, ar.data_fine, ar.stato\n"
            "FROM AUTORIZZAZIONE_REGIONALE ar\n"
            "JOIN STRUTTURA s ON s.codice_struttura = ar.codice_struttura\n"
            f"WHERE LOWER(ar.principio_attivo) LIKE LOWER('%{drug}%')\n"
            f"  AND ar.stato = 'ATTIVA'{str_filter}\n"
            "ORDER BY s.denominazione"
        )

    # 4. Abilitazioni medici / strutture ai registri AIFA
    if "abilitato al registro" in q or "dott" in q or "medico" in q or "registri aifa" in q:
        doc_filter = ""
        if gr.get("medici"):
            cod_m = gr["medici"][0]["codice_medico"]
            doc_filter = f"\nWHERE m.codice_medico = '{cod_m}'"
        return (
            "SELECT m.codice_medico, m.cognome, m.nome, s.denominazione AS struttura, ra.codice_registro, ra.nome_registro\n"
            "FROM MEDICO m\n"
            "JOIN STRUTTURA s ON s.codice_struttura = m.codice_struttura\n"
            "JOIN ABILITAZIONE_MEDICO_REGISTRO amr ON amr.codice_medico = m.codice_medico\n"
            "JOIN REGISTRO_AIFA ra ON ra.codice_registro = amr.codice_registro"
            f"{doc_filter}\n"
            "ORDER BY m.cognome, ra.codice_registro"
        )

    # 5. Tempi di recepimento GU -> Atto Regionale
    if "gazzetta" in q or "giorni passano" in q or "recepimento" in q:
        return (
            "SELECT COALESCE(area_terapeutica, 'Non specificata') AS area_terapeutica,\n"
            "       COUNT(DISTINCT id_atto) AS atti_analizzati,\n"
            "       ROUND(AVG(giorni_gu_atto), 1) AS media_giorni\n"
            "FROM V_TEMPI_RECEPIMENTO\n"
            "WHERE giorni_gu_atto >= 0\n"
            "GROUP BY COALESCE(area_terapeutica, 'Non specificata')\n"
            "ORDER BY media_giorni DESC"
        )

    # 6. Spesa per ASL o per Struttura (massimo con subquery MAX o classifica completa senza LIMIT)
    if "asl" in q and ("spesa" in q or "pazient" in q or "confront" in q):
        return (
            "SELECT pz.asl AS asl_residenza,\n"
            "       COUNT(DISTINCT pt.codice_paziente) AS pazienti_in_terapia,\n"
            "       ROUND(COALESCE(SUM(er.costo_euro), 0), 2) AS spesa_totale_euro,\n"
            "       ROUND(COALESCE(SUM(er.costo_euro), 0) / NULLIF(COUNT(DISTINCT pt.codice_paziente), 0), 2) AS spesa_media_paziente\n"
            "FROM PAZIENTE pz\n"
            "JOIN PIANO_TERAPEUTICO pt ON pt.codice_paziente = pz.codice_paziente\n"
            "LEFT JOIN PRESCRIZIONE pr ON pr.codice_piano = pt.codice_piano\n"
            "LEFT JOIN EROGAZIONE er ON er.codice_prescrizione = pr.codice_prescrizione\n"
            "GROUP BY pz.asl\n"
            "ORDER BY spesa_totale_euro DESC"
        )

    if ("struttur" in q or "ospedal" in q) and ("spesa" in q or "cost" in q or "pazient" in q):
        if any(s in q for s in ("qual è la struttura", "quale struttura", "ospedale più costoso", "spesa massima")):
            return (
                "WITH spesa_str AS (\n"
                "    SELECT s.codice_struttura, s.denominazione,\n"
                "           COUNT(DISTINCT pt.codice_paziente) AS pazienti_in_terapia,\n"
                "           ROUND(COALESCE(SUM(er.costo_euro), 0), 2) AS spesa_totale_euro\n"
                "    FROM STRUTTURA s\n"
                "    JOIN PIANO_TERAPEUTICO pt ON pt.codice_struttura = s.codice_struttura\n"
                "    LEFT JOIN PRESCRIZIONE pr ON pr.codice_piano = pt.codice_piano\n"
                "    LEFT JOIN EROGAZIONE er ON er.codice_prescrizione = pr.codice_prescrizione\n"
                "    GROUP BY s.codice_struttura, s.denominazione\n"
                ")\n"
                "SELECT codice_struttura, denominazione, pazienti_in_terapia, spesa_totale_euro\n"
                "FROM spesa_str\n"
                "WHERE spesa_totale_euro = (SELECT MAX(spesa_totale_euro) FROM spesa_str)"
            )
        return (
            "SELECT s.codice_struttura, s.denominazione,\n"
            "       COUNT(DISTINCT pt.codice_paziente) AS pazienti_in_terapia,\n"
            "       ROUND(COALESCE(SUM(er.costo_euro), 0), 2) AS spesa_totale_euro\n"
            "FROM STRUTTURA s\n"
            "JOIN PIANO_TERAPEUTICO pt ON pt.codice_struttura = s.codice_struttura\n"
            "LEFT JOIN PRESCRIZIONE pr ON pr.codice_piano = pt.codice_piano\n"
            "LEFT JOIN EROGAZIONE er ON er.codice_prescrizione = pr.codice_prescrizione\n"
            "GROUP BY s.codice_struttura, s.denominazione\n"
            "ORDER BY spesa_totale_euro DESC"
        )

    # 7. Principi attivi / aree terapeutiche più costose (con DENSE_RANK invece di LIMIT)
    if "area terapeutica" in q or "aree terapeutiche" in q:
        return (
            "SELECT COALESCE(area_terapeutica, 'Non associata') AS area_terapeutica,\n"
            "       COUNT(*) AS num_erogazioni,\n"
            "       ROUND(SUM(costo_euro), 2) AS spesa_totale_euro\n"
            "FROM V_EROGAZIONI_DETTAGLIO\n"
            "GROUP BY COALESCE(area_terapeutica, 'Non associata')\n"
            "ORDER BY spesa_totale_euro DESC"
        )

    if "più costosi" in q or "piu costosi" in q or "spesa più alta" in q or "pareto" in q or "principi attivi" in q:
        return (
            "WITH classifica_pa AS (\n"
            "    SELECT principio_attivo,\n"
            "           COUNT(*) AS num_erogazioni,\n"
            "           ROUND(SUM(costo_euro), 2) AS spesa_totale_euro,\n"
            "           DENSE_RANK() OVER (ORDER BY SUM(costo_euro) DESC) AS posizione\n"
            "    FROM V_EROGAZIONI_DETTAGLIO\n"
            "    GROUP BY principio_attivo\n"
            ")\n"
            "SELECT posizione, principio_attivo, num_erogazioni, spesa_totale_euro\n"
            "FROM classifica_pa\n"
            "WHERE posizione <= 15\n"
            "ORDER BY posizione"
        )

    # 8. Non conformità / anomalie
    if "non conform" in q or "anomali" in q or "senza prescrizione" in q:
        return (
            "SELECT codice_erogazione, codice_prescrizione_raw, data_erogazione, principio_attivo, costo_euro, stato_conformita\n"
            "FROM V_EROGAZIONI_DETTAGLIO\n"
            "WHERE stato_conformita <> 'CONFORME'\n"
            "ORDER BY data_erogazione DESC"
        )

    # 9. Atti / delibere regionali
    if "atti regionali" in q or "deliber" in q or "protocollo" in q:
        return (
            "SELECT id_atto, protocollo, data_atto, tipo_atto, oggetto\n"
            "FROM ATTO_REGIONALE\n"
            "WHERE protocollo IS NOT NULL\n"
            "ORDER BY data_atto DESC"
        )

    # 10. Visite di follow-up / cartella paziente
    paz_m = re.search(r"(PAZ\d{4,6})", question, flags=re.I)
    if paz_m or "follow-up" in q or "followup" in q or "visite" in q:
        if paz_m:
            paz_id = paz_m.group(1).upper()
            return (
                "SELECT vf.codice_visita, vf.codice_paziente, pt.principio_attivo, vf.data_visita, vf.scala, vf.valore, nc.testo AS nota_clinica\n"
                "FROM VISITA_FOLLOWUP vf\n"
                "JOIN PIANO_TERAPEUTICO pt ON pt.codice_piano = vf.codice_piano\n"
                "LEFT JOIN NOTA_CLINICA nc ON nc.codice_visita = vf.codice_visita\n"
                f"WHERE UPPER(vf.codice_paziente) = '{paz_id}'\n"
                "ORDER BY vf.data_visita ASC"
            )
        return (
            "SELECT scala, COUNT(*) AS num_visite, COUNT(DISTINCT codice_paziente) AS pazienti_seguiti\n"
            "FROM VISITA_FOLLOWUP\n"
            "GROUP BY scala\n"
            "ORDER BY num_visite DESC"
        )

    # 11. Pazienti in terapia con un farmaco (usa entity grounding se rilevato)
    drug = matched_pa
    if not drug:
        m = re.search(r"(?:farmaco|assumendo|principio|terapia con)\s+([a-zA-Z0-9\-/]+)", q)
        drug = m.group(1) if (m and m.group(1) not in ("x", "il", "la", "un")) else "ibrutinib"
    str_where = f"\n  AND pt.codice_struttura = '{matched_str}'" if matched_str else ""
    return (
        "SELECT pt.codice_paziente, pz.sesso, pz.asl, pt.principio_attivo, s.denominazione AS struttura, pt.data_emissione, pt.data_scadenza\n"
        "FROM PIANO_TERAPEUTICO pt\n"
        "JOIN PAZIENTE pz ON pz.codice_paziente = pt.codice_paziente\n"
        "JOIN STRUTTURA s ON s.codice_struttura = pt.codice_struttura\n"
        f"WHERE LOWER(pt.principio_attivo) LIKE LOWER('%{drug}%')\n"
        f"  AND pt.data_scadenza >= {dt_ref}{str_where}\n"
        "ORDER BY pt.data_scadenza ASC"
    )
