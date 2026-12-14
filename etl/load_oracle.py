"""
Caricamento diretto e veloce su Oracle Database (via python-oracledb)
Esegue in ordine:
1. sql/01_ddl.sql
2. Caricamento batch da etl/cleaned/*.csv
3. sql/03_trigger.sql
4. sql/04_procedure.sql
5. Esecuzione di SP_AUDIT_ANOMALIE_STORICHE
"""

import csv
import os
import re
from datetime import datetime
import oracledb

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SQL_DIR = os.path.join(BASE_DIR, "sql")
CLEAN_DIR = os.path.join(BASE_DIR, "etl", "cleaned")

ORACLE_USER = os.getenv("ORACLE_USER", "health_user")
ORACLE_PASSWORD = os.getenv("ORACLE_PASSWORD", "HealthUser123!")
ORACLE_DSN = os.getenv("ORACLE_DSN", "localhost:1521/FREEPDB1")


def split_oracle_script(text):
    """Divide uno script SQL/PLSQL con separatori `;` e `/` (PL/SQL)."""
    blocks = []
    buf = []
    in_plsql = False
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        if stripped.upper().startswith(("SET ", "ALTER SESSION")):
            continue
        if re.match(r"^(BEGIN|DECLARE|CREATE\s+(OR\s+REPLACE\s+)?(TRIGGER|PROCEDURE|FUNCTION|PACKAGE))\b", stripped, re.I):
            in_plsql = True
        if in_plsql:
            if stripped == "/":
                blocks.append("\n".join(buf))
                buf = []
                in_plsql = False
            else:
                buf.append(line)
        else:
            buf.append(line)
            if stripped.endswith(";"):
                stmt = "\n".join(buf).rstrip(";")
                if stmt.strip():
                    blocks.append(stmt)
                buf = []
    if buf:
        stmt = "\n".join(buf).strip().rstrip(";")
        if stmt:
            blocks.append(stmt)
    return blocks


def run_sql_file(cursor, path):
    with open(path, "r", encoding="utf-8") as f:
        content = f.read()
    for stmt in split_oracle_script(content):
        cursor.execute(stmt)


def load_csv_rows(fname):
    path = os.path.join(CLEAN_DIR, fname)
    with open(path, "r", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def d(val):
    return datetime.strptime(val, "%Y-%m-%d").date() if val else None


def main():
    print(f"Connessione a Oracle ({ORACLE_DSN}) come {ORACLE_USER}...")
    conn = oracledb.connect(user=ORACLE_USER, password=ORACLE_PASSWORD, dsn=ORACLE_DSN)
    cur = conn.cursor()

    print("1/5 Esecuzione 01_ddl.sql...")
    run_sql_file(cur, os.path.join(SQL_DIR, "01_ddl.sql"))
    conn.commit()

    print("2/5 Caricamento batch dei dati puliti...")
    # Ordine topologico rispettando tutte le FK
    cur.executemany(
        "INSERT INTO PRINCIPIO_ATTIVO (principio_attivo, codice_atc) VALUES (:1, :2)",
        [(r["principio_attivo"], r["codice_atc"] or None) for r in load_csv_rows("PRINCIPIO_ATTIVO.csv")],
    )
    cur.executemany(
        "INSERT INTO AUTORIZZAZIONE_UE (numero_procedura_ema, principio_attivo, medicinale, data_parere_chmp, esito_parere, data_decisione_ce, indicazione_approvata) VALUES (:1, :2, :3, :4, :5, :6, :7)",
        [(r["numero_procedura_ema"], r["principio_attivo"], r["medicinale"], d(r["data_parere_chmp"]), r["esito_parere"], d(r["data_decisione_ce"]), r["indicazione_approvata"] or None) for r in load_csv_rows("AUTORIZZAZIONE_UE.csv")],
    )
    cur.executemany(
        "INSERT INTO DETERMINA_AIFA (id_determina, numero_determina, data_determina, tipo_provvedimento, esito, classe, regime_fornitura, flag_registro_monitoraggio, gu_serie, gu_numero, gu_data) VALUES (:1, :2, :3, :4, :5, :6, :7, :8, :9, :10, :11)",
        [(int(r["id_determina"]), r["numero_determina"] or None, d(r["data_determina"]), r["tipo_provvedimento"], r["esito"], r["classe"] or None, r["regime_fornitura"] or None, r["flag_registro_monitoraggio"], r["gu_serie"] or None, int(r["gu_numero"]) if r["gu_numero"] else None, d(r["gu_data"])) for r in load_csv_rows("DETERMINA_AIFA.csv")],
    )
    cur.executemany(
        "INSERT INTO DETERMINA_PRINCIPIO (id_determina, principio_attivo, medicinale) VALUES (:1, :2, :3)",
        [(int(r["id_determina"]), r["principio_attivo"], r["medicinale"] or None) for r in load_csv_rows("DETERMINA_PRINCIPIO.csv")],
    )

    atti = load_csv_rows("ATTO_REGIONALE.csv")
    cur.executemany(
        "INSERT INTO ATTO_REGIONALE (id_atto, protocollo, data_atto, tipo_atto, oggetto, id_determina_recepita, file_origine) VALUES (:1, :2, :3, :4, :5, :6, :7)",
        [(int(r["id_atto"]), r["protocollo"] or None, d(r["data_atto"]), r["tipo_atto"], r["oggetto"], int(r["id_determina_recepita"]) if r["id_determina_recepita"] else None, r["file_origine"] or None) for r in atti],
    )
    updates = [
        (int(r["id_atto_sostituito"]) if r["id_atto_sostituito"] else None, int(r["id_atto_richiamato"]) if r["id_atto_richiamato"] else None, int(r["id_atto"]))
        for r in atti if r["id_atto_sostituito"] or r["id_atto_richiamato"]
    ]
    if updates:
        cur.executemany("UPDATE ATTO_REGIONALE SET id_atto_sostituito = :1, id_atto_richiamato = :2 WHERE id_atto = :3", updates)

    cur.executemany(
        "INSERT INTO TESTO_ATTO (id_atto, pagina, testo) VALUES (:1, :2, :3)",
        [(int(r["id_atto"]), int(r["pagina"]), r["testo"]) for r in load_csv_rows("TESTO_ATTO.csv")],
    )
    cur.executemany(
        "INSERT INTO FARMACO (codice_aic, principio_attivo, medicinale, confezione, codice_atc, classe, regime_fornitura, modalita_erogazione, canale_rendicontazione) VALUES (:1, :2, :3, :4, :5, :6, :7, :8, :9)",
        [(r["codice_aic"], r["principio_attivo"], r["medicinale"], r["confezione"], r["codice_atc"] or None, r["classe"], r["regime_fornitura"] or None, r["modalita_erogazione"] or None, r["canale_rendicontazione"] or None) for r in load_csv_rows("FARMACO.csv")],
    )
    cur.executemany(
        "INSERT INTO REGISTRO_AIFA (codice_registro, nome_registro) VALUES (:1, :2)",
        [(r["codice_registro"], r["nome_registro"]) for r in load_csv_rows("REGISTRO_AIFA.csv")],
    )
    cur.executemany(
        "INSERT INTO STRUTTURA (codice_struttura, denominazione, azienda_sanitaria, tipo_struttura, comune, provincia, flag_territoriale_extra) VALUES (:1, :2, :3, :4, :5, :6, :7)",
        [(r["codice_struttura"], r["denominazione"], r["azienda_sanitaria"] or None, r["tipo_struttura"] or None, r["comune"] or None, r["provincia"] or None, r["flag_territoriale_extra"]) for r in load_csv_rows("STRUTTURA.csv")],
    )
    cur.executemany(
        "INSERT INTO ABILITAZIONE_REGISTRO (codice_registro, codice_struttura, data_abilitazione, denominazione_raw) VALUES (:1, :2, :3, :4)",
        [(r["codice_registro"], r["codice_struttura"], d(r["data_abilitazione"]), r["denominazione_raw"] or None) for r in load_csv_rows("ABILITAZIONE_REGISTRO.csv")],
    )
    cur.executemany(
        "INSERT INTO INDICAZIONE (codice_indicazione, principio_attivo, descrizione, area_terapeutica, codice_registro) VALUES (:1, :2, :3, :4, :5)",
        [(r["codice_indicazione"], r["principio_attivo"], r["descrizione"], r["area_terapeutica"], r["codice_registro"] or None) for r in load_csv_rows("INDICAZIONE.csv")],
    )
    cur.executemany(
        "INSERT INTO AUTORIZZAZIONE_REGIONALE (id_atto, codice_struttura, denominazione_raw, principio_attivo, codice_indicazione, data_inizio, data_fine, stato) VALUES (:1, :2, :3, :4, :5, :6, :7, :8)",
        [(int(r["id_atto"]), r["codice_struttura"] or None, r["denominazione_raw"], r["principio_attivo"], r["codice_indicazione"], d(r["data_inizio"]), d(r["data_fine"]), r["stato"]) for r in load_csv_rows("AUTORIZZAZIONE_REGIONALE.csv")],
    )
    cur.executemany(
        "INSERT INTO MEDICO (codice_medico, cognome, nome, specializzazione, codice_struttura) VALUES (:1, :2, :3, :4, :5)",
        [(r["codice_medico"], r["cognome"], r["nome"], r["specializzazione"], r["codice_struttura"]) for r in load_csv_rows("MEDICO.csv")],
    )
    cur.executemany(
        "INSERT INTO ABILITAZIONE_MEDICO_REGISTRO (codice_medico, codice_registro) VALUES (:1, :2)",
        [(r["codice_medico"], r["codice_registro"]) for r in load_csv_rows("ABILITAZIONE_MEDICO_REGISTRO.csv")],
    )
    cur.executemany(
        "INSERT INTO PAZIENTE (codice_paziente, sesso, data_nascita, comune_residenza, asl) VALUES (:1, :2, :3, :4, :5)",
        [(r["codice_paziente"], r["sesso"], d(r["data_nascita"]), r["comune_residenza"], r["asl"]) for r in load_csv_rows("PAZIENTE.csv")],
    )
    cur.executemany(
        "INSERT INTO DIAGNOSI (codice_paziente, data_diagnosi, codice_icd, descrizione, area_terapeutica) VALUES (:1, :2, :3, :4, :5)",
        [(r["codice_paziente"], d(r["data_diagnosi"]), r["codice_icd"], r["descrizione"], r["area_terapeutica"] or None) for r in load_csv_rows("DIAGNOSI.csv")],
    )
    cur.executemany(
        "INSERT INTO PIANO_TERAPEUTICO (codice_piano, codice_paziente, codice_medico, codice_struttura, principio_attivo, codice_indicazione, posologia, data_emissione, data_scadenza) VALUES (:1, :2, :3, :4, :5, :6, :7, :8, :9)",
        [(r["codice_piano"], r["codice_paziente"], r["codice_medico"], r["codice_struttura"], r["principio_attivo"], r["codice_indicazione"], r["posologia"], d(r["data_emissione"]), d(r["data_scadenza"])) for r in load_csv_rows("PIANO_TERAPEUTICO.csv")],
    )
    cur.executemany(
        "INSERT INTO PRESCRIZIONE (codice_prescrizione, codice_piano, data_prescrizione, confezioni) VALUES (:1, :2, :3, :4)",
        [(r["codice_prescrizione"], r["codice_piano"], d(r["data_prescrizione"]), int(r["confezioni"])) for r in load_csv_rows("PRESCRIZIONE.csv")],
    )
    cur.executemany(
        "INSERT INTO FARMACIA (id_farmacia, nome_farmacia) VALUES (:1, :2)",
        [(int(r["id_farmacia"]), r["nome_farmacia"]) for r in load_csv_rows("FARMACIA.csv")],
    )
    cur.executemany(
        "INSERT INTO EROGAZIONE (codice_erogazione, codice_prescrizione, codice_prescrizione_raw, data_erogazione, codice_aic, confezioni, canale, costo_euro, id_farmacia) VALUES (:1, :2, :3, :4, :5, :6, :7, :8, :9)",
        [(r["codice_erogazione"], r["codice_prescrizione"] or None, r["codice_prescrizione_raw"], d(r["data_erogazione"]), r["codice_aic"], int(r["confezioni"]), r["canale"], float(r["costo_euro"]), int(r["id_farmacia"])) for r in load_csv_rows("EROGAZIONE.csv")],
    )
    cur.executemany(
        "INSERT INTO VISITA_FOLLOWUP (codice_visita, codice_paziente, codice_piano, data_visita, scala, valore) VALUES (:1, :2, :3, :4, :5, :6)",
        [(r["codice_visita"], r["codice_paziente"], r["codice_piano"], d(r["data_visita"]), r["scala"], r["valore"]) for r in load_csv_rows("VISITA_FOLLOWUP.csv")],
    )
    cur.executemany(
        "INSERT INTO NOTA_CLINICA (codice_visita, testo) VALUES (:1, :2)",
        [(r["codice_visita"], r["testo"]) for r in load_csv_rows("NOTA_CLINICA.csv")],
    )

    for tbl, col in [("DETERMINA_AIFA", "id_determina"), ("ATTO_REGIONALE", "id_atto"), ("FARMACIA", "id_farmacia")]:
        cur.execute(f"ALTER TABLE {tbl} MODIFY {col} GENERATED BY DEFAULT AS IDENTITY (START WITH LIMIT VALUE)")
    conn.commit()

    print("3/5 Esecuzione 03_trigger.sql...")
    run_sql_file(cur, os.path.join(SQL_DIR, "03_trigger.sql"))
    conn.commit()

    print("4/5 Esecuzione 04_procedure.sql...")
    run_sql_file(cur, os.path.join(SQL_DIR, "04_procedure.sql"))
    conn.commit()

    print("5/5 Esecuzione viste 05_query.sql + audit anomalie...")
    # Crea solo le viste da 05_query.sql
    with open(os.path.join(SQL_DIR, "05_query.sql"), "r", encoding="utf-8") as f:
        for stmt in split_oracle_script(f.read()):
            if stmt.strip().upper().startswith("CREATE OR REPLACE VIEW"):
                cur.execute(stmt)
    cur.callproc("SP_AUDIT_ANOMALIE_STORICHE")
    conn.commit()

    print("Database Oracle inizializzato e popolato con successo!")
    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
