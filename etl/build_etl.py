import csv
import json
import os
import re
from collections import Counter, defaultdict
from datetime import datetime

DATA_DIR = r"d:\univerita\base di dati\progetto_health\dataset\Datasets"
OUT_CLEAN = r"d:\univerita\base di dati\progetto_health\etl\cleaned"
OUT_SQL = r"d:\univerita\base di dati\progetto_health\sql\02_caricamento.sql"
OUT_REPORT = r"d:\univerita\base di dati\progetto_health\etl\etl_report.json"

os.makedirs(OUT_CLEAN, exist_ok=True)


def load_csv(name):
    path = os.path.join(DATA_DIR, name)
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return list(csv.DictReader(f, delimiter=";"))


def parse_date(val):
    if not val:
        return None
    s = val.strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    raise ValueError(f"Unrecognized date format: {val!r}")


def parse_decimal(val):
    if val is None or str(val).strip() == "":
        return None
    s = str(val).strip().replace(",", ".")
    return f"{float(s):.2f}"


def sql_str(val):
    if val is None or val == "":
        return "NULL"
    s = str(val).replace("'", "''")
    return f"'{s}'"


def sql_date(val):
    if not val:
        return "NULL"
    return f"DATE '{val}'"


def sql_clob(val):
    if val is None or val == "":
        return "NULL"
    s = str(val)
    # Spezza in chunk <= 900 caratteri andando a capo tra un TO_CLOB e il successivo
    # per rispettare sia il limite di 4000 byte dei literal Oracle sia il limite
    # di lunghezza riga (~2499 char) di SQL*Plus.
    chunks = [s[i : i + 900] for i in range(0, len(s), 900)]
    parts = []
    for ch in chunks:
        esc = ch.replace("'", "''").replace("\r\n", "\n").replace("\r", "\n")
        esc_lines = esc.split("\n")
        if len(esc_lines) > 1:
            joined = ("' || CHR(10) ||\n    '").join(esc_lines)
            parts.append(f"TO_CLOB('{joined}')")
        else:
            parts.append(f"TO_CLOB('{esc}')")
    return " ||\n    ".join(parts)


def sql_short_text(val):
    if val is None or val == "":
        return "NULL"
    s = str(val).replace("\r\n", "\n").replace("\r", "\n")
    chunks = [s[i : i + 900] for i in range(0, len(s), 900)]
    parts = []
    for ch in chunks:
        esc = ch.replace("'", "''")
        if "\n" in esc:
            parts.append("'" + ("' || CHR(10) ||\n    '").join(esc.split("\n")) + "'")
        else:
            parts.append(f"'{esc}'")
    return " ||\n    ".join(parts)


def write_clean_csv(name, fieldnames, rows):
    path = os.path.join(OUT_CLEAN, name)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)


def main():
    report = {"stats": {}, "anomalies": {}}

    # Caricamento sorgenti
    raw_ue = load_csv("AUTORIZZAZIONE_UE.csv")
    raw_det = load_csv("DETERMINA_AIFA.csv")
    raw_atto = load_csv("ATTO_REGIONALE.csv")
    raw_testo = load_csv("TESTO_ATTO.csv")
    raw_farm = load_csv("FARMACO.csv")
    raw_ind = load_csv("INDICAZIONE.csv")
    raw_str = load_csv("STRUTTURA.csv")
    raw_reg = load_csv("REGISTRO_AIFA.csv")
    raw_ca = load_csv("CENTRO_AUTORIZZATO.csv")
    raw_med = load_csv("MEDICO.csv")
    raw_anag = load_csv("ANAGRAFICA.csv")
    raw_diag = load_csv("DIAGNOSI.csv")
    raw_pt = load_csv("PIANO_TERAPEUTICO.csv")
    raw_pr = load_csv("PRESCRIZIONE.csv")
    raw_er = load_csv("EROGAZIONE.csv")
    raw_vf = load_csv("VISITA_FOLLOWUP.csv")
    raw_nc = load_csv("NOTA_CLINICA.csv")

    # 1. PRINCIPIO_ATTIVO
    pa_canon = {}
    pa_atc = {}
    for r in raw_farm:
        pa = r["principio_attivo"].strip()
        if pa:
            pa_canon.setdefault(pa.lower(), pa)
            if r["codice_atc"].strip() and pa.lower() not in pa_atc:
                pa_atc[pa.lower()] = r["codice_atc"].strip()
    for src in (raw_ue, raw_det, raw_ind, raw_ca, raw_pt):
        for r in src:
            pa = r["principio_attivo"].strip()
            if pa:
                pa_canon.setdefault(pa.lower(), pa)

    principi = [
        {"principio_attivo": pa_canon[k], "codice_atc": pa_atc.get(k, "")}
        for k in sorted(pa_canon.keys())
    ]

    # 2. AUTORIZZAZIONE_UE
    autorizzazioni_ue = []
    for r in raw_ue:
        pa = pa_canon[r["principio_attivo"].strip().lower()]
        autorizzazioni_ue.append({
            "numero_procedura_ema": r["numero_procedura_ema"].strip(),
            "principio_attivo": pa,
            "medicinale": r["medicinale"].strip(),
            "data_parere_chmp": parse_date(r["data_parere_chmp"]) or "",
            "esito_parere": r["esito_parere"].strip(),
            "data_decisione_ce": parse_date(r["data_decisione_ce"]) or "",
            "indicazione_approvata": r["indicazione_approvata"].strip(),
        })

    # 3. DETERMINA_AIFA & DETERMINA_PRINCIPIO
    det_groups = {}
    determine = []
    determina_principi = []
    det_lookup_by_num = defaultdict(list)

    for r in raw_det:
        num = r["numero_determina"].strip()
        d_det = parse_date(r["data_determina"])
        tipo = r["tipo_provvedimento"].strip()
        gu_num = r["gu_numero"].strip()
        gu_dt = parse_date(r["gu_data"]) or ""
        # Chiave di raggruppamento determina (distingue 35/2024 gen vs mag, e i 2 CSE senza numero)
        key = (num, d_det, tipo, gu_num, gu_dt) if num else (f"NO_NUM_{r['principio_attivo'].strip()}", d_det, tipo, gu_num, gu_dt)
        if key not in det_groups:
            id_det = len(determine) + 1
            det_groups[key] = id_det
            determine.append({
                "id_determina": id_det,
                "numero_determina": num,
                "data_determina": d_det,
                "tipo_provvedimento": tipo,
                "esito": r["esito"].strip(),
                "classe": r["classe"].strip(),
                "regime_fornitura": r["regime_fornitura"].strip(),
                "flag_registro_monitoraggio": r["registro_monitoraggio"].strip(),
                "gu_serie": r["gu_serie"].strip(),
                "gu_numero": gu_num,
                "gu_data": gu_dt,
            })
            if num:
                det_lookup_by_num[num].append((id_det, d_det, []))
        id_det = det_groups[key]
        pa = pa_canon[r["principio_attivo"].strip().lower()]
        med = r["medicinale"].strip()
        determina_principi.append({
            "id_determina": id_det,
            "principio_attivo": pa,
            "medicinale": med,
        })
        if num:
            for item in det_lookup_by_num[num]:
                if item[0] == id_det:
                    item[2].append((pa.lower(), med.lower()))

    # 4. ATTO_REGIONALE (inclusi 3 placeholder storici e self-FK)
    atti = []
    prot_to_id = {}
    for r in raw_atto:
        id_atto = len(atti) + 1
        prot = r["protocollo"].strip()
        if prot:
            prot_to_id[prot] = id_atto
        # Risolvi determina recepita
        num_det = r["numero_determina_recepita"].strip()
        id_det_rec = ""
        if num_det and num_det in det_lookup_by_num:
            cands = det_lookup_by_num[num_det]
            if len(cands) == 1:
                id_det_rec = cands[0][0]
            else:
                ogg = r["oggetto"].lower()
                matched = None
                for cid, cdate, pameds in cands:
                    if any(pa in ogg or (med and med in ogg) for pa, med in pameds):
                        matched = cid
                        break
                id_det_rec = matched or cands[0][0]

        atti.append({
            "id_atto": id_atto,
            "protocollo": prot,
            "data_atto": parse_date(r["data_atto"]) or "",
            "tipo_atto": r["tipo_atto"].strip(),
            "oggetto": r["oggetto"].strip(),
            "id_determina_recepita": id_det_rec,
            "id_atto_sostituito": "",
            "id_atto_richiamato": "",
            "file_origine": r["file_origine"].strip(),
            "_sost_prot": r["protocollo_atto_sostituito"].strip(),
            "_rich_prot": r["protocollo_atto_richiamato"].strip(),
        })

    # Aggiungi placeholder per protocolli storici richiamati/sostituiti ma assenti dal CSV
    missing_prots = set()
    for a in atti:
        if a["_sost_prot"] and a["_sost_prot"] not in prot_to_id:
            missing_prots.add(a["_sost_prot"])
        if a["_rich_prot"] and a["_rich_prot"] not in prot_to_id:
            missing_prots.add(a["_rich_prot"])

    for mp in sorted(missing_prots):
        id_atto = len(atti) + 1
        prot_to_id[mp] = id_atto
        atti.append({
            "id_atto": id_atto,
            "protocollo": mp,
            "data_atto": "",
            "tipo_atto": "Atto storico richiamato",
            "oggetto": f"Atto storico di riferimento ({mp}) non presente nell'archivio corrente",
            "id_determina_recepita": "",
            "id_atto_sostituito": "",
            "id_atto_richiamato": "",
            "file_origine": "",
            "_sost_prot": "",
            "_rich_prot": "",
        })

    for a in atti:
        if a["_sost_prot"]:
            a["id_atto_sostituito"] = prot_to_id[a["_sost_prot"]]
        if a["_rich_prot"]:
            a["id_atto_richiamato"] = prot_to_id[a["_rich_prot"]]

    report["anomalies"]["atti_placeholder_storici"] = sorted(missing_prots)
    report["anomalies"]["atti_note_scansionate_senza_protocollo"] = sum(1 for a in atti if not a["protocollo"])

    # 5. TESTO_ATTO
    testi_atto = []
    for r in raw_testo:
        prot = r["protocollo"].strip()
        testi_atto.append({
            "id_atto": prot_to_id[prot],
            "pagina": int(r["pagina"].strip()),
            "testo": r["testo"].strip(),
        })

    # 6. FARMACO
    farmaci = []
    for r in raw_farm:
        farmaci.append({
            "codice_aic": r["codice_aic"].strip(),
            "principio_attivo": pa_canon[r["principio_attivo"].strip().lower()],
            "medicinale": r["medicinale"].strip(),
            "confezione": r["confezione"].strip(),
            "codice_atc": r["codice_atc"].strip(),
            "classe": r["classe"].strip(),
            "regime_fornitura": r["regime_fornitura"].strip(),
            "modalita_erogazione": r["modalita_erogazione"].strip(),
            "canale_rendicontazione": r["canale_rendicontazione"].strip(),
        })

    # 7. REGISTRO_AIFA & STRUTTURA (+ strutture territoriali extra) & ABILITAZIONE_REGISTRO
    registri_dict = {}
    for r in raw_reg:
        cr = r["codice_registro"].strip()
        if cr not in registri_dict:
            registri_dict[cr] = r["nome_registro"].strip()
    registri = [{"codice_registro": k, "nome_registro": v} for k, v in sorted(registri_dict.items())]

    strutture = []
    for r in raw_str:
        strutture.append({
            "codice_struttura": r["codice_struttura"].strip(),
            "denominazione": r["denominazione"].strip(),
            "azienda_sanitaria": r["azienda_sanitaria"].strip(),
            "tipo_struttura": r["tipo_struttura"].strip(),
            "comune": r["comune"].strip(),
            "provincia": r["provincia"].strip(),
            "flag_territoriale_extra": "N",
        })

    extra_str_map = {}
    extra_idx = 1
    abilitazioni_reg = []
    for r in raw_reg:
        cs = r["codice_struttura"].strip()
        den = r["denominazione_struttura"].strip()
        if not cs:
            if den not in extra_str_map:
                new_cs = f"STR9{extra_idx:02d}"
                extra_idx += 1
                extra_str_map[den] = new_cs
                strutture.append({
                    "codice_struttura": new_cs,
                    "denominazione": den,
                    "azienda_sanitaria": "Struttura extra-anagrafica AIFA",
                    "tipo_struttura": "Struttura territoriale / privata",
                    "comune": "",
                    "provincia": "",
                    "flag_territoriale_extra": "S",
                })
            cs = extra_str_map[den]
        abilitazioni_reg.append({
            "codice_registro": r["codice_registro"].strip(),
            "codice_struttura": cs,
            "data_abilitazione": parse_date(r["data_abilitazione"]) or "",
            "denominazione_raw": den,
        })
    report["anomalies"]["strutture_territoriali_extra_censite"] = extra_str_map

    # 8. INDICAZIONE
    indicazioni = []
    for r in raw_ind:
        indicazioni.append({
            "codice_indicazione": r["codice_indicazione"].strip(),
            "principio_attivo": pa_canon[r["principio_attivo"].strip().lower()],
            "descrizione": r["descrizione"].strip(),
            "area_terapeutica": r["area_terapeutica"].strip(),
            "codice_registro": r["codice_registro"].strip(),
        })

    # 9. AUTORIZZAZIONE_REGIONALE (CENTRO_AUTORIZZATO)
    # Disambiguazione deterministica verificata dai testi delle delibere regionali
    DISAMBIG_CA = {
        "AORN CASERTA": "STR006",
        "ISTITUTO NAZIONALE PER LO STUDIO E LA CURA": "STR014",
        "AZIENDA OSPEDALIERA UNIVERSITARIA DEGLI STUDI DELLA CAMPANIA LUIGI": "STR003",
        "ASL NAPOLI 1 CENTRO - P.O. SANTA MARIA DI": "STR018",
        "A.O.U. UNIVERSITA' DEGLI STUDI DELLA": "STR003",
    }
    autorizzazioni_reg = []
    ca_resolved_count = 0
    ca_ambiguous_count = 0
    for r in raw_ca:
        cs = r["codice_struttura"].strip()
        den = r["denominazione_struttura"].strip()
        if not cs:
            if den in DISAMBIG_CA:
                cs = DISAMBIG_CA[den]
                ca_resolved_count += 1
            else:
                ca_ambiguous_count += 1
        d_ini = parse_date(r["data_inizio"])
        d_fin = parse_date(r["data_fine"]) or ""
        stato = "CHIUSA" if (d_fin and d_fin <= "2026-09-30") else "ATTIVA"
        autorizzazioni_reg.append({
            "id_atto": prot_to_id[r["protocollo_atto"].strip()],
            "codice_struttura": cs,
            "denominazione_raw": den,
            "principio_attivo": pa_canon[r["principio_attivo"].strip().lower()],
            "codice_indicazione": r["codice_indicazione"].strip(),
            "data_inizio": d_ini,
            "data_fine": d_fin,
            "stato": stato,
        })
    report["anomalies"]["ca_senza_codice_disambiguate"] = ca_resolved_count
    report["anomalies"]["ca_senza_codice_ambigue_null"] = ca_ambiguous_count

    # 10. MEDICO & ABILITAZIONE_MEDICO_REGISTRO
    medici = []
    ab_med_reg = []
    for r in raw_med:
        cm = r["codice_medico"].strip()
        medici.append({
            "codice_medico": cm,
            "cognome": r["cognome"].strip(),
            "nome": r["nome"].strip(),
            "specializzazione": r["specializzazione"].strip(),
            "codice_struttura": r["codice_struttura"].strip(),
        })
        seen_regs = set()
        for reg in r["registri_abilitati"].split("|"):
            reg = reg.strip()
            if reg and reg not in seen_regs:
                seen_regs.add(reg)
                ab_med_reg.append({"codice_medico": cm, "codice_registro": reg})

    # 11. PAZIENTE & DIAGNOSI
    pazienti = [
        {
            "codice_paziente": r["codice_paziente"].strip(),
            "sesso": r["sesso"].strip(),
            "data_nascita": parse_date(r["data_nascita"]),
            "comune_residenza": r["comune_residenza"].strip(),
            "asl": r["asl"].strip(),
        }
        for r in raw_anag
    ]
    diagnosi = [
        {
            "codice_paziente": r["codice_paziente"].strip(),
            "data_diagnosi": parse_date(r["data_diagnosi"]),
            "codice_icd": r["codice_icd"].strip(),
            "descrizione": r["descrizione"].strip(),
            "area_terapeutica": r["area_terapeutica"].strip(),
        }
        for r in raw_diag
    ]

    # 12. PIANO_TERAPEUTICO & PRESCRIZIONE
    piani = [
        {
            "codice_piano": r["codice_piano"].strip(),
            "codice_paziente": r["codice_paziente"].strip(),
            "codice_medico": r["codice_medico"].strip(),
            "codice_struttura": r["codice_struttura"].strip(),
            "principio_attivo": pa_canon[r["principio_attivo"].strip().lower()],
            "codice_indicazione": r["codice_indicazione"].strip(),
            "posologia": r["posologia"].strip(),
            "data_emissione": parse_date(r["data_emissione"]),
            "data_scadenza": parse_date(r["data_scadenza"]),
        }
        for r in raw_pt
    ]
    prescrizioni = [
        {
            "codice_prescrizione": r["codice_prescrizione"].strip(),
            "codice_piano": r["codice_piano"].strip(),
            "data_prescrizione": parse_date(r["data_prescrizione"]),
            "confezioni": int(r["confezioni"].strip()),
        }
        for r in raw_pr
    ]
    pr_valid_ids = {p["codice_prescrizione"] for p in prescrizioni}

    # 13. FARMACIA & EROGAZIONE (deduplica + gestione orfane)
    farmacie_map = {}
    farmacie = []
    erogazioni = []
    seen_er = set()
    dup_er_count = 0
    orphan_er_count = 0
    for r in raw_er:
        ce = r["codice_erogazione"].strip()
        if ce in seen_er:
            dup_er_count += 1
            continue
        seen_er.add(ce)
        nf = r["farmacia"].strip()
        if nf not in farmacie_map:
            fid = len(farmacie) + 1
            farmacie_map[nf] = fid
            farmacie.append({"id_farmacia": fid, "nome_farmacia": nf})
        cp_raw = r["codice_prescrizione"].strip()
        cp_fk = cp_raw if cp_raw in pr_valid_ids else ""
        if not cp_fk:
            orphan_er_count += 1
        erogazioni.append({
            "codice_erogazione": ce,
            "codice_prescrizione": cp_fk,
            "codice_prescrizione_raw": cp_raw,
            "data_erogazione": parse_date(r["data_erogazione"]),
            "codice_aic": r["codice_aic"].strip(),
            "confezioni": int(r["confezioni"].strip()),
            "canale": r["canale"].strip(),
            "costo_euro": parse_decimal(r["costo_euro"]),
            "id_farmacia": farmacie_map[nf],
        })
    report["anomalies"]["erogazioni_duplicate_rimosse"] = dup_er_count
    report["anomalies"]["erogazioni_senza_prescrizione_valida"] = orphan_er_count

    # 14. VISITA_FOLLOWUP & NOTA_CLINICA
    visite = [
        {
            "codice_visita": r["codice_visita"].strip(),
            "codice_paziente": r["codice_paziente"].strip(),
            "codice_piano": r["codice_piano"].strip(),
            "data_visita": parse_date(r["data_visita"]),
            "scala": r["scala"].strip(),
            "valore": r["valore"].strip(),
        }
        for r in raw_vf
    ]
    note = [
        {"codice_visita": r["codice_visita"].strip(), "testo": r["testo"].strip()}
        for r in raw_nc
    ]

    # Salvataggio CSV puliti in etl/cleaned/
    datasets = [
        ("PRINCIPIO_ATTIVO.csv", ["principio_attivo", "codice_atc"], principi),
        ("AUTORIZZAZIONE_UE.csv", ["numero_procedura_ema", "principio_attivo", "medicinale", "data_parere_chmp", "esito_parere", "data_decisione_ce", "indicazione_approvata"], autorizzazioni_ue),
        ("DETERMINA_AIFA.csv", ["id_determina", "numero_determina", "data_determina", "tipo_provvedimento", "esito", "classe", "regime_fornitura", "flag_registro_monitoraggio", "gu_serie", "gu_numero", "gu_data"], determine),
        ("DETERMINA_PRINCIPIO.csv", ["id_determina", "principio_attivo", "medicinale"], determina_principi),
        ("ATTO_REGIONALE.csv", ["id_atto", "protocollo", "data_atto", "tipo_atto", "oggetto", "id_determina_recepita", "id_atto_sostituito", "id_atto_richiamato", "file_origine"], [{k: v for k, v in a.items() if not k.startswith("_")} for a in atti]),
        ("TESTO_ATTO.csv", ["id_atto", "pagina", "testo"], testi_atto),
        ("FARMACO.csv", ["codice_aic", "principio_attivo", "medicinale", "confezione", "codice_atc", "classe", "regime_fornitura", "modalita_erogazione", "canale_rendicontazione"], farmaci),
        ("REGISTRO_AIFA.csv", ["codice_registro", "nome_registro"], registri),
        ("STRUTTURA.csv", ["codice_struttura", "denominazione", "azienda_sanitaria", "tipo_struttura", "comune", "provincia", "flag_territoriale_extra"], strutture),
        ("ABILITAZIONE_REGISTRO.csv", ["codice_registro", "codice_struttura", "data_abilitazione", "denominazione_raw"], abilitazioni_reg),
        ("INDICAZIONE.csv", ["codice_indicazione", "principio_attivo", "descrizione", "area_terapeutica", "codice_registro"], indicazioni),
        ("AUTORIZZAZIONE_REGIONALE.csv", ["id_atto", "codice_struttura", "denominazione_raw", "principio_attivo", "codice_indicazione", "data_inizio", "data_fine", "stato"], autorizzazioni_reg),
        ("MEDICO.csv", ["codice_medico", "cognome", "nome", "specializzazione", "codice_struttura"], medici),
        ("ABILITAZIONE_MEDICO_REGISTRO.csv", ["codice_medico", "codice_registro"], ab_med_reg),
        ("PAZIENTE.csv", ["codice_paziente", "sesso", "data_nascita", "comune_residenza", "asl"], pazienti),
        ("DIAGNOSI.csv", ["codice_paziente", "data_diagnosi", "codice_icd", "descrizione", "area_terapeutica"], diagnosi),
        ("PIANO_TERAPEUTICO.csv", ["codice_piano", "codice_paziente", "codice_medico", "codice_struttura", "principio_attivo", "codice_indicazione", "posologia", "data_emissione", "data_scadenza"], piani),
        ("PRESCRIZIONE.csv", ["codice_prescrizione", "codice_piano", "data_prescrizione", "confezioni"], prescrizioni),
        ("FARMACIA.csv", ["id_farmacia", "nome_farmacia"], farmacie),
        ("EROGAZIONE.csv", ["codice_erogazione", "codice_prescrizione", "codice_prescrizione_raw", "data_erogazione", "codice_aic", "confezioni", "canale", "costo_euro", "id_farmacia"], erogazioni),
        ("VISITA_FOLLOWUP.csv", ["codice_visita", "codice_paziente", "codice_piano", "data_visita", "scala", "valore"], visite),
        ("NOTA_CLINICA.csv", ["codice_visita", "testo"], note),
    ]
    for fname, cols, rows in datasets:
        write_clean_csv(fname, cols, rows)
        report["stats"][fname.replace(".csv", "")] = len(rows)

    # Generazione sql/02_caricamento.sql
    with open(OUT_SQL, "w", encoding="utf-8", newline="\n") as f:
        f.write("-- =============================================================================\n")
        f.write("-- 02_caricamento.sql\n")
        f.write("-- Popolamento completo e pulito della base di dati (generato da etl/build_etl.py)\n")
        f.write("-- Nota: eseguire PRIMA di 03_trigger.sql per preservare le anomalie storiche.\n")
        f.write("-- =============================================================================\n\n")
        f.write("SET DEFINE OFF;\n")
        f.write("SET SQLBLANKLINES ON;\n")
        f.write("ALTER SESSION SET NLS_DATE_FORMAT = 'YYYY-MM-DD';\n\n")

        def emit_commit(cnt):
            if cnt % 500 == 0:
                f.write("COMMIT;\n")

        # 1. PRINCIPIO_ATTIVO
        f.write("-- 1. PRINCIPIO_ATTIVO\n")
        for r in principi:
            f.write(f"INSERT INTO PRINCIPIO_ATTIVO (principio_attivo, codice_atc) VALUES ({sql_str(r['principio_attivo'])}, {sql_str(r['codice_atc'])});\n")
        f.write("COMMIT;\n\n")

        # 2. AUTORIZZAZIONE_UE
        f.write("-- 2. AUTORIZZAZIONE_UE\n")
        for r in autorizzazioni_ue:
            f.write(
                "INSERT INTO AUTORIZZAZIONE_UE (numero_procedura_ema, principio_attivo, medicinale, data_parere_chmp, esito_parere, data_decisione_ce, indicazione_approvata) "
                f"VALUES ({sql_str(r['numero_procedura_ema'])}, {sql_str(r['principio_attivo'])}, {sql_str(r['medicinale'])}, "
                f"{sql_date(r['data_parere_chmp'])}, {sql_str(r['esito_parere'])}, {sql_date(r['data_decisione_ce'])}, {sql_clob(r['indicazione_approvata'])});\n"
            )
        f.write("COMMIT;\n\n")

        # 3. DETERMINA_AIFA
        f.write("-- 3. DETERMINA_AIFA\n")
        for r in determine:
            gu_n = r["gu_numero"] if r["gu_numero"] else "NULL"
            f.write(
                "INSERT INTO DETERMINA_AIFA (id_determina, numero_determina, data_determina, tipo_provvedimento, esito, classe, regime_fornitura, flag_registro_monitoraggio, gu_serie, gu_numero, gu_data) "
                f"VALUES ({r['id_determina']}, {sql_str(r['numero_determina'])}, {sql_date(r['data_determina'])}, {sql_str(r['tipo_provvedimento'])}, "
                f"{sql_str(r['esito'])}, {sql_str(r['classe'])}, {sql_str(r['regime_fornitura'])}, {sql_str(r['flag_registro_monitoraggio'])}, "
                f"{sql_str(r['gu_serie'])}, {gu_n}, {sql_date(r['gu_data'])});\n"
            )
        f.write("COMMIT;\n\n")

        # 4. DETERMINA_PRINCIPIO
        f.write("-- 4. DETERMINA_PRINCIPIO\n")
        for r in determina_principi:
            f.write(
                "INSERT INTO DETERMINA_PRINCIPIO (id_determina, principio_attivo, medicinale) "
                f"VALUES ({r['id_determina']}, {sql_str(r['principio_attivo'])}, {sql_str(r['medicinale'])});\n"
            )
        f.write("COMMIT;\n\n")

        # 5. ATTO_REGIONALE (prima insert senza self-FK, poi update self-FK per ordine topologico sicuro)
        f.write("-- 5. ATTO_REGIONALE\n")
        for a in atti:
            id_det = a["id_determina_recepita"] if a["id_determina_recepita"] != "" else "NULL"
            f.write(
                "INSERT INTO ATTO_REGIONALE (id_atto, protocollo, data_atto, tipo_atto, oggetto, id_determina_recepita, file_origine) "
                f"VALUES ({a['id_atto']}, {sql_str(a['protocollo'])}, {sql_date(a['data_atto'])}, {sql_str(a['tipo_atto'])}, "
                f"{sql_short_text(a['oggetto'])}, {id_det}, {sql_str(a['file_origine'])});\n"
            )
        for a in atti:
            sets = []
            if a["id_atto_sostituito"] != "":
                sets.append(f"id_atto_sostituito = {a['id_atto_sostituito']}")
            if a["id_atto_richiamato"] != "":
                sets.append(f"id_atto_richiamato = {a['id_atto_richiamato']}")
            if sets:
                f.write(f"UPDATE ATTO_REGIONALE SET {', '.join(sets)} WHERE id_atto = {a['id_atto']};\n")
        f.write("COMMIT;\n\n")

        # 6. TESTO_ATTO
        f.write("-- 6. TESTO_ATTO\n")
        for i, r in enumerate(testi_atto, 1):
            f.write(
                "INSERT INTO TESTO_ATTO (id_atto, pagina, testo) "
                f"VALUES ({r['id_atto']}, {r['pagina']}, {sql_clob(r['testo'])});\n"
            )
            emit_commit(i)
        f.write("COMMIT;\n\n")

        # 7. FARMACO
        f.write("-- 7. FARMACO\n")
        for r in farmaci:
            f.write(
                "INSERT INTO FARMACO (codice_aic, principio_attivo, medicinale, confezione, codice_atc, classe, regime_fornitura, modalita_erogazione, canale_rendicontazione) "
                f"VALUES ({sql_str(r['codice_aic'])}, {sql_str(r['principio_attivo'])}, {sql_str(r['medicinale'])}, {sql_str(r['confezione'])}, "
                f"{sql_str(r['codice_atc'])}, {sql_str(r['classe'])}, {sql_str(r['regime_fornitura'])}, {sql_str(r['modalita_erogazione'])}, {sql_str(r['canale_rendicontazione'])});\n"
            )
        f.write("COMMIT;\n\n")

        # 8. REGISTRO_AIFA
        f.write("-- 8. REGISTRO_AIFA\n")
        for r in registri:
            f.write(f"INSERT INTO REGISTRO_AIFA (codice_registro, nome_registro) VALUES ({sql_str(r['codice_registro'])}, {sql_str(r['nome_registro'])});\n")
        f.write("COMMIT;\n\n")

        # 9. STRUTTURA
        f.write("-- 9. STRUTTURA\n")
        for r in strutture:
            f.write(
                "INSERT INTO STRUTTURA (codice_struttura, denominazione, azienda_sanitaria, tipo_struttura, comune, provincia, flag_territoriale_extra) "
                f"VALUES ({sql_str(r['codice_struttura'])}, {sql_str(r['denominazione'])}, {sql_str(r['azienda_sanitaria'])}, "
                f"{sql_str(r['tipo_struttura'])}, {sql_str(r['comune'])}, {sql_str(r['provincia'])}, {sql_str(r['flag_territoriale_extra'])});\n"
            )
        f.write("COMMIT;\n\n")

        # 10. ABILITAZIONE_REGISTRO
        f.write("-- 10. ABILITAZIONE_REGISTRO\n")
        for i, r in enumerate(abilitazioni_reg, 1):
            f.write(
                "INSERT INTO ABILITAZIONE_REGISTRO (codice_registro, codice_struttura, data_abilitazione, denominazione_raw) "
                f"VALUES ({sql_str(r['codice_registro'])}, {sql_str(r['codice_struttura'])}, {sql_date(r['data_abilitazione'])}, {sql_str(r['denominazione_raw'])});\n"
            )
            emit_commit(i)
        f.write("COMMIT;\n\n")

        # 11. INDICAZIONE
        f.write("-- 11. INDICAZIONE\n")
        for r in indicazioni:
            f.write(
                "INSERT INTO INDICAZIONE (codice_indicazione, principio_attivo, descrizione, area_terapeutica, codice_registro) "
                f"VALUES ({sql_str(r['codice_indicazione'])}, {sql_str(r['principio_attivo'])}, {sql_short_text(r['descrizione'])}, "
                f"{sql_str(r['area_terapeutica'])}, {sql_str(r['codice_registro'])});\n"
            )
        f.write("COMMIT;\n\n")

        # 12. AUTORIZZAZIONE_REGIONALE
        f.write("-- 12. AUTORIZZAZIONE_REGIONALE\n")
        for i, r in enumerate(autorizzazioni_reg, 1):
            f.write(
                "INSERT INTO AUTORIZZAZIONE_REGIONALE (id_atto, codice_struttura, denominazione_raw, principio_attivo, codice_indicazione, data_inizio, data_fine, stato) "
                f"VALUES ({r['id_atto']}, {sql_str(r['codice_struttura'])}, {sql_str(r['denominazione_raw'])}, {sql_str(r['principio_attivo'])}, "
                f"{sql_str(r['codice_indicazione'])}, {sql_date(r['data_inizio'])}, {sql_date(r['data_fine'])}, {sql_str(r['stato'])});\n"
            )
            emit_commit(i)
        f.write("COMMIT;\n\n")

        # 13. MEDICO & 14. ABILITAZIONE_MEDICO_REGISTRO
        f.write("-- 13. MEDICO\n")
        for r in medici:
            f.write(
                "INSERT INTO MEDICO (codice_medico, cognome, nome, specializzazione, codice_struttura) "
                f"VALUES ({sql_str(r['codice_medico'])}, {sql_str(r['cognome'])}, {sql_str(r['nome'])}, {sql_str(r['specializzazione'])}, {sql_str(r['codice_struttura'])});\n"
            )
        f.write("COMMIT;\n\n-- 14. ABILITAZIONE_MEDICO_REGISTRO\n")
        for i, r in enumerate(ab_med_reg, 1):
            f.write(f"INSERT INTO ABILITAZIONE_MEDICO_REGISTRO (codice_medico, codice_registro) VALUES ({sql_str(r['codice_medico'])}, {sql_str(r['codice_registro'])});\n")
            emit_commit(i)
        f.write("COMMIT;\n\n")

        # 15. PAZIENTE
        f.write("-- 15. PAZIENTE\n")
        for i, r in enumerate(pazienti, 1):
            f.write(
                "INSERT INTO PAZIENTE (codice_paziente, sesso, data_nascita, comune_residenza, asl) "
                f"VALUES ({sql_str(r['codice_paziente'])}, {sql_str(r['sesso'])}, {sql_date(r['data_nascita'])}, {sql_str(r['comune_residenza'])}, {sql_str(r['asl'])});\n"
            )
            emit_commit(i)
        f.write("COMMIT;\n\n")

        # 16. DIAGNOSI
        f.write("-- 16. DIAGNOSI\n")
        for i, r in enumerate(diagnosi, 1):
            f.write(
                "INSERT INTO DIAGNOSI (codice_paziente, data_diagnosi, codice_icd, descrizione, area_terapeutica) "
                f"VALUES ({sql_str(r['codice_paziente'])}, {sql_date(r['data_diagnosi'])}, {sql_str(r['codice_icd'])}, {sql_str(r['descrizione'])}, {sql_str(r['area_terapeutica'])});\n"
            )
            emit_commit(i)
        f.write("COMMIT;\n\n")

        # 17. PIANO_TERAPEUTICO
        f.write("-- 17. PIANO_TERAPEUTICO\n")
        for i, r in enumerate(piani, 1):
            f.write(
                "INSERT INTO PIANO_TERAPEUTICO (codice_piano, codice_paziente, codice_medico, codice_struttura, principio_attivo, codice_indicazione, posologia, data_emissione, data_scadenza) "
                f"VALUES ({sql_str(r['codice_piano'])}, {sql_str(r['codice_paziente'])}, {sql_str(r['codice_medico'])}, {sql_str(r['codice_struttura'])}, "
                f"{sql_str(r['principio_attivo'])}, {sql_str(r['codice_indicazione'])}, {sql_str(r['posologia'])}, {sql_date(r['data_emissione'])}, {sql_date(r['data_scadenza'])});\n"
            )
            emit_commit(i)
        f.write("COMMIT;\n\n")

        # 18. PRESCRIZIONE
        f.write("-- 18. PRESCRIZIONE\n")
        for i, r in enumerate(prescrizioni, 1):
            f.write(
                "INSERT INTO PRESCRIZIONE (codice_prescrizione, codice_piano, data_prescrizione, confezioni) "
                f"VALUES ({sql_str(r['codice_prescrizione'])}, {sql_str(r['codice_piano'])}, {sql_date(r['data_prescrizione'])}, {r['confezioni']});\n"
            )
            emit_commit(i)
        f.write("COMMIT;\n\n")

        # 19. FARMACIA
        f.write("-- 19. FARMACIA\n")
        for r in farmacie:
            f.write(f"INSERT INTO FARMACIA (id_farmacia, nome_farmacia) VALUES ({r['id_farmacia']}, {sql_str(r['nome_farmacia'])});\n")
        f.write("COMMIT;\n\n")

        # 20. EROGAZIONE
        f.write("-- 20. EROGAZIONE\n")
        for i, r in enumerate(erogazioni, 1):
            f.write(
                "INSERT INTO EROGAZIONE (codice_erogazione, codice_prescrizione, codice_prescrizione_raw, data_erogazione, codice_aic, confezioni, canale, costo_euro, id_farmacia) "
                f"VALUES ({sql_str(r['codice_erogazione'])}, {sql_str(r['codice_prescrizione'])}, {sql_str(r['codice_prescrizione_raw'])}, "
                f"{sql_date(r['data_erogazione'])}, {sql_str(r['codice_aic'])}, {r['confezioni']}, {sql_str(r['canale'])}, {r['costo_euro']}, {r['id_farmacia']});\n"
            )
            emit_commit(i)
        f.write("COMMIT;\n\n")

        # 21. VISITA_FOLLOWUP
        f.write("-- 21. VISITA_FOLLOWUP\n")
        for i, r in enumerate(visite, 1):
            f.write(
                "INSERT INTO VISITA_FOLLOWUP (codice_visita, codice_paziente, codice_piano, data_visita, scala, valore) "
                f"VALUES ({sql_str(r['codice_visita'])}, {sql_str(r['codice_paziente'])}, {sql_str(r['codice_piano'])}, {sql_date(r['data_visita'])}, {sql_str(r['scala'])}, {sql_str(r['valore'])});\n"
            )
            emit_commit(i)
        f.write("COMMIT;\n\n")

        # 22. NOTA_CLINICA
        f.write("-- 22. NOTA_CLINICA\n")
        for i, r in enumerate(note, 1):
            f.write(
                "INSERT INTO NOTA_CLINICA (codice_visita, testo) "
                f"VALUES ({sql_str(r['codice_visita'])}, {sql_short_text(r['testo'])});\n"
            )
            emit_commit(i)
        f.write("COMMIT;\n\n")

        # Riallineamento delle sequenze IDENTITY dove abbiamo inserito ID espliciti
        f.write("-- Riallineamento sequenze GENERATED BY DEFAULT AS IDENTITY\n")
        f.write("ALTER TABLE DETERMINA_AIFA MODIFY id_determina GENERATED BY DEFAULT AS IDENTITY (START WITH LIMIT VALUE);\n")
        f.write("ALTER TABLE ATTO_REGIONALE MODIFY id_atto GENERATED BY DEFAULT AS IDENTITY (START WITH LIMIT VALUE);\n")
        f.write("ALTER TABLE FARMACIA MODIFY id_farmacia GENERATED BY DEFAULT AS IDENTITY (START WITH LIMIT VALUE);\n")
        f.write("COMMIT;\n")

    with open(OUT_REPORT, "w", encoding="utf-8") as rf:
        json.dump(report, rf, indent=2, ensure_ascii=False)

    print("ETL completato con successo!")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
