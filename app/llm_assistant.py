"""
Assistente Text-to-SQL per la piattaforma Health (AIFA).
- Traduce domande in italiano in query SQL (Oracle / SQLite preview) usando
  una descrizione dettagliata dello schema redatta dal gruppo.
- Valida rigorosamente l'SQL generato (solo SELECT/WITH, nessuna istruzione DML/DDL).
- Supporta Gemini (google-genai), OpenAI-compatible API (incluso Ollama locale),
  e una modalità deterministica/template per le domande di esempio in assenza di API key.
"""

import os
import re
import sqlparse

SCHEMA_DESCRIPTION = """
Schema relazionale della piattaforma Farmaci Innovativi (Regione Campania - AIFA):
Data di riferimento operativo per piani e scadenze: '2026-09-30'.

Tabelle principali:
1. PRINCIPIO_ATTIVO(principio_attivo PK, codice_atc)
2. AUTORIZZAZIONE_UE(numero_procedura_ema PK, principio_attivo FK, medicinale, data_parere_chmp, esito_parere, data_decisione_ce, indicazione_approvata)
3. DETERMINA_AIFA(id_determina PK, numero_determina, data_determina, tipo_provvedimento, esito, classe, regime_fornitura, flag_registro_monitoraggio, gu_serie, gu_numero, gu_data)
   - esito valori: 'Ammesso alla rimborsabilità', 'Non ammesso alla rimborsabilità'
4. DETERMINA_PRINCIPIO(id_determina FK, principio_attivo FK, medicinale)
5. ATTO_REGIONALE(id_atto PK, protocollo, data_atto, tipo_atto, oggetto, id_determina_recepita FK, id_atto_sostituito FK, id_atto_richiamato FK, file_origine)
6. FARMACO(codice_aic PK, principio_attivo FK, medicinale, confezione, codice_atc, classe, regime_fornitura, modalita_erogazione, canale_rendicontazione)
7. REGISTRO_AIFA(codice_registro PK, nome_registro)
8. INDICAZIONE(codice_indicazione PK, principio_attivo FK, descrizione, area_terapeutica, codice_registro FK)
   - area_terapeutica valori: 'Oncologia', 'Ematologia', 'Neurologia', 'Immunologia'
9. STRUTTURA(codice_struttura PK, denominazione, azienda_sanitaria, tipo_struttura, comune, provincia, flag_territoriale_extra)
10. ABILITAZIONE_REGISTRO(id_abilitazione PK, codice_registro FK, codice_struttura FK, data_abilitazione, denominazione_raw)
11. AUTORIZZAZIONE_REGIONALE(id_autorizzazione PK, id_atto FK, codice_struttura FK, denominazione_raw, principio_attivo FK, codice_indicazione FK, data_inizio, data_fine, stato)
   - stato valori: 'ATTIVA', 'CHIUSA', 'SOSPESA'
12. MEDICO(codice_medico PK, cognome, nome, specializzazione, codice_struttura FK)
13. ABILITAZIONE_MEDICO_REGISTRO(codice_medico FK, codice_registro FK)
14. PAZIENTE(codice_paziente PK, sesso, data_nascita, comune_residenza, asl)
15. DIAGNOSI(id_diagnosi PK, codice_paziente FK, data_diagnosi, codice_icd, descrizione, area_terapeutica)
16. PIANO_TERAPEUTICO(codice_piano PK, codice_paziente FK, codice_medico FK, codice_struttura FK, principio_attivo FK, codice_indicazione FK, posologia, data_emissione, data_scadenza)
17. PRESCRIZIONE(codice_prescrizione PK, codice_piano FK, data_prescrizione, confezioni)
18. FARMACIA(id_farmacia PK, nome_farmacia)
19. EROGAZIONE(codice_erogazione PK, codice_prescrizione FK, codice_prescrizione_raw, data_erogazione, codice_aic FK, confezioni, canale, costo_euro, id_farmacia FK)
20. VISITA_FOLLOWUP(codice_visita PK, codice_paziente FK, codice_piano FK, data_visita, scala, valore)
21. NOTA_CLINICA(codice_visita PK/FK, testo)

Viste utili:
- V_PIANI_CONFORMITA(codice_piano, codice_paziente, asl_residenza, codice_medico, codice_struttura, struttura_denominazione, principio_attivo, codice_indicazione, area_terapeutica, codice_registro, data_emissione, data_scadenza, stato_conformita)
- V_EROGAZIONI_DETTAGLIO(codice_erogazione, codice_prescrizione, data_erogazione, codice_aic, principio_attivo, medicinale, confezioni, canale, costo_euro, nome_farmacia, codice_piano, codice_paziente, asl_residenza, codice_struttura, struttura_denominazione, area_terapeutica, stato_conformita)
- V_TEMPI_RECEPIMENTO(id_atto, protocollo, data_atto, numero_determina, data_determina, gu_numero, gu_data, principio_attivo, area_terapeutica, giorni_gu_atto)
"""

FORBIDDEN_KEYWORDS = {
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "CREATE",
    "REPLACE", "GRANT", "REVOKE", "MERGE", "EXEC", "EXECUTE", "CALL",
    "COMMIT", "ROLLBACK", "ATTACH", "PRAGMA",
}


def validate_readonly_sql(sql: str):
    """Verifica rigorosa che la query sia un singolo statement SELECT/WITH sicuro."""
    if not sql or not sql.strip():
        return False, "Query SQL vuota."
    cleaned = sql.strip().rstrip(";")
    parsed = sqlparse.parse(cleaned)
    if len(parsed) != 1:
        return False, "È consentita l'esecuzione di una sola istruzione SELECT per volta."

    stmt = parsed[0]
    first_token = None
    for tok in stmt.flatten():
        if tok.ttype in (sqlparse.tokens.Whitespace, sqlparse.tokens.Newline, sqlparse.tokens.Comment.Single, sqlparse.tokens.Comment.Multiline):
            continue
        if tok.is_whitespace:
            continue
        first_token = tok.value.upper()
        break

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

    return True, "OK"


def extract_sql_from_response(text: str) -> str:
    m = re.search(r"```(?:sql)?\s*(.*?)```", text, flags=re.S | re.I)
    if m:
        return m.group(1).strip().rstrip(";")
    return text.strip().rstrip(";")


def generate_sql_with_llm(question: str, dialect: str = "Oracle", provider: str = "Auto", api_key: str = "", model: str = "") -> tuple[str, str]:
    """
    Traduce la domanda in linguaggio naturale in SQL (Oracle o SQLite).
    Restituisce (sql_generato, fonte_usata).
    """
    dialect_rules = (
        "Usa sintassi Oracle SQL (es. DATE '2026-09-30', FETCH FIRST 50 ROWS ONLY, NVL, TO_CHAR)."
        if dialect == "Oracle"
        else "Usa sintassi SQLite (es. '2026-09-30', LIMIT 50, COALESCE, strftime)."
    )
    prompt = f"""Sei un esperto DBA e assistente SQL sanitario.
Traduci la seguente domanda in italiano in una SINGOLA query SELECT valida in sola lettura.
{dialect_rules}
Regole:
- Rispondi SOLO con un blocco ```sql ... ``` senza commenti superflui.
- Usa solo tabelle, viste e colonne presenti nello schema fornito.
- Per confronti su principi attivi o nomi usa LOWER(...) LIKE LOWER('%...%') così da essere case-insensitive.
- La data di riferimento corrente per scadenze o autorizzazioni attive è '2026-09-30'.

{SCHEMA_DESCRIPTION}

Domanda utente: {question}
"""

    gem_key = api_key or os.getenv("GEMINI_API_KEY", "")
    oai_key = api_key or os.getenv("OPENAI_API_KEY", "")
    oai_base = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")

    if provider in ("Gemini", "Auto") and gem_key:
        try:
            from google import genai

            client = genai.Client(api_key=gem_key)
            resp = client.models.generate_content(
                model=model or "gemini-2.5-flash",
                contents=prompt,
            )
            return extract_sql_from_response(resp.text), f"Gemini ({model or 'gemini-2.5-flash'})"
        except Exception as e:
            if provider == "Gemini":
                raise RuntimeError(f"Errore chiamata Gemini: {e}")

    if provider in ("OpenAI / Ollama", "Auto") and (oai_key or provider == "OpenAI / Ollama"):
        import requests

        headers = {"Content-Type": "application/json"}
        if oai_key:
            headers["Authorization"] = f"Bearer {oai_key}"
        resp = requests.post(
            f"{oai_base.rstrip('/')}/chat/completions",
            headers=headers,
            json={
                "model": model or "gpt-4o-mini",
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0,
            },
            timeout=30,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        return extract_sql_from_response(content), f"LLM API ({model or 'gpt-4o-mini'})"

    # Fallback demo deterministico sulle domande di esempio della traccia (utile senza API key)
    return _fallback_demo_sql(question, dialect), "Template Locale (nessuna API key configurata)"


def _fallback_demo_sql(question: str, dialect: str) -> str:
    q = question.lower()
    lim = "FETCH FIRST 50 ROWS ONLY" if dialect == "Oracle" else "LIMIT 50"
    lim15 = "FETCH FIRST 15 ROWS ONLY" if dialect == "Oracle" else "LIMIT 15"
    dt_ref = "DATE '2026-09-30'" if dialect == "Oracle" else "'2026-09-30'"
    dt_plus30 = "DATE '2026-10-30'" if dialect == "Oracle" else "'2026-10-30'"
    dt_plus60 = "DATE '2026-11-29'" if dialect == "Oracle" else "'2026-11-29'"
    dt_plus90 = "DATE '2026-12-29'" if dialect == "Oracle" else "'2026-12-29'"

    # 1. Motivi di non prescrivibilità / farmaci non rimborsati
    if "donanemab" in q or "lecanemab" in q or "non ammesso" in q or "perché non posso" in q or "perche non posso" in q:
        where_extra = ""
        if "lecanemab" in q:
            where_extra = "WHERE LOWER(dp.principio_attivo) LIKE '%lecanemab%'"
        elif "donanemab" in q:
            where_extra = "WHERE LOWER(dp.principio_attivo) LIKE '%donanemab%'"
        else:
            where_extra = "WHERE d.esito = 'Non ammesso alla rimborsabilità'"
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
            f"ORDER BY pt.data_scadenza ASC\n{lim}"
        )

    # 3. Strutture / centri autorizzati per un farmaco
    if "autorizzata a prescrivere" in q or "quali strutture" in q or "centri autorizzati" in q or "ocrelizumab" in q:
        drug = "ocrelizumab"
        m = re.search(r"(?:prescrivere|per)\s+([a-zA-Z0-9\-/]+)", q)
        if m and m.group(1) not in ("il", "la", "un", "una", "questo"):
            drug = m.group(1)
        return (
            "SELECT s.codice_struttura, s.denominazione, ar.principio_attivo, ar.codice_indicazione, ar.data_inizio, ar.data_fine, ar.stato\n"
            "FROM AUTORIZZAZIONE_REGIONALE ar\n"
            "JOIN STRUTTURA s ON s.codice_struttura = ar.codice_struttura\n"
            f"WHERE LOWER(ar.principio_attivo) LIKE '%{drug}%'\n"
            "  AND ar.stato = 'ATTIVA'\n"
            f"ORDER BY s.denominazione\n{lim}"
        )

    # 4. Abilitazioni medici / strutture ai registri AIFA
    if "abilitato al registro" in q or "dott." in q or "medico" in q or "registri aifa" in q:
        return (
            "SELECT m.codice_medico, m.cognome, m.nome, s.denominazione AS struttura, ra.codice_registro, ra.nome_registro\n"
            "FROM MEDICO m\n"
            "JOIN STRUTTURA s ON s.codice_struttura = m.codice_struttura\n"
            "JOIN ABILITAZIONE_MEDICO_REGISTRO amr ON amr.codice_medico = m.codice_medico\n"
            "JOIN REGISTRO_AIFA ra ON ra.codice_registro = amr.codice_registro\n"
            f"ORDER BY m.cognome, ra.codice_registro\n{lim}"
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

    # 6. Spesa per ASL o per Struttura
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
        return (
            "SELECT s.codice_struttura, s.denominazione,\n"
            "       COUNT(DISTINCT pt.codice_paziente) AS pazienti_in_terapia,\n"
            "       ROUND(COALESCE(SUM(er.costo_euro), 0), 2) AS spesa_totale_euro\n"
            "FROM STRUTTURA s\n"
            "JOIN PIANO_TERAPEUTICO pt ON pt.codice_struttura = s.codice_struttura\n"
            "LEFT JOIN PRESCRIZIONE pr ON pr.codice_piano = pt.codice_piano\n"
            "LEFT JOIN EROGAZIONE er ON er.codice_prescrizione = pr.codice_prescrizione\n"
            "GROUP BY s.codice_struttura, s.denominazione\n"
            f"ORDER BY spesa_totale_euro DESC\n{lim15}"
        )

    # 7. Principi attivi / aree terapeutiche più costose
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
            "SELECT principio_attivo,\n"
            "       COUNT(*) AS num_erogazioni,\n"
            "       ROUND(SUM(costo_euro), 2) AS spesa_totale_euro\n"
            "FROM V_EROGAZIONI_DETTAGLIO\n"
            "GROUP BY principio_attivo\n"
            f"ORDER BY spesa_totale_euro DESC\n{lim15}"
        )

    # 8. Non conformità / anomalie
    if "non conform" in q or "anomali" in q or "senza prescrizione" in q:
        return (
            "SELECT codice_erogazione, codice_prescrizione_raw, data_erogazione, principio_attivo, costo_euro, stato_conformita\n"
            "FROM V_EROGAZIONI_DETTAGLIO\n"
            "WHERE stato_conformita <> 'CONFORME'\n"
            f"ORDER BY data_erogazione DESC\n{lim}"
        )

    # 9. Atti / delibere regionali
    if "atti regionali" in q or "deliber" in q or "protocollo" in q:
        return (
            "SELECT id_atto, protocollo, data_atto, tipo_atto, oggetto\n"
            "FROM ATTO_REGIONALE\n"
            "WHERE protocollo IS NOT NULL\n"
            f"ORDER BY data_atto DESC\n{lim}"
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
            f"ORDER BY num_visite DESC\n{lim}"
        )

    # 11. Default: pazienti che assumono un farmaco specifico (es. ibrutinib)
    m = re.search(r"(?:farmaco|assumendo|principio|terapia con)\s+([a-zA-Z0-9\-/]+)", q)
    drug = m.group(1) if m and m.group(1) not in ("x", "il", "la", "un") else "ibrutinib"
    return (
        "SELECT pt.codice_paziente, pz.sesso, pz.asl, pt.principio_attivo, s.denominazione AS struttura, pt.data_emissione, pt.data_scadenza\n"
        "FROM PIANO_TERAPEUTICO pt\n"
        "JOIN PAZIENTE pz ON pz.codice_paziente = pt.codice_paziente\n"
        "JOIN STRUTTURA s ON s.codice_struttura = pt.codice_struttura\n"
        f"WHERE LOWER(pt.principio_attivo) LIKE '%{drug}%'\n"
        f"  AND pt.data_scadenza >= {dt_ref}\n"
        f"ORDER BY pt.data_scadenza ASC\n{lim}"
    )
