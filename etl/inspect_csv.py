import csv
import glob
import os
import re
from collections import Counter, defaultdict

DATA_DIR = r"d:\univerita\base di dati\progetto_health\dataset\Datasets"

def detect_date_pattern(val):
    if not val:
        return "EMPTY"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", val):
        return "YYYY-MM-DD"
    if re.fullmatch(r"\d{2}/\d{2}/\d{4}", val):
        return "DD/MM/YYYY"
    if re.fullmatch(r"\d{2}-\d{2}-\d{4}", val):
        return "DD-MM-YYYY"
    if re.fullmatch(r"\d{4}/\d{2}/\d{2}", val):
        return "YYYY/MM/DD"
    return f"OTHER({val[:20]})"

def load_csv(name):
    path = os.path.join(DATA_DIR, name)
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        reader = csv.DictReader(f, delimiter=";")
        return list(reader), reader.fieldnames

def main():
    files = sorted(glob.glob(os.path.join(DATA_DIR, "*.csv")))
    tables = {}
    for f in files:
        name = os.path.basename(f)
        rows, cols = load_csv(name)
        tables[name] = rows
        print(f"\n=== {name} (rows={len(rows)}) ===")
        for col in cols:
            vals = [r[col].strip() if r[col] is not None else "" for r in rows]
            nulls = sum(1 for v in vals if v == "")
            uniq = len(set(v for v in vals if v != ""))
            max_len = max((len(v) for v in vals), default=0)
            extra = ""
            if "data" in col.lower():
                pats = Counter(detect_date_pattern(v) for v in vals if v != "")
                extra = f" | date_formats={dict(pats)}"
            print(f"  {col}: nulls={nulls}, unique={uniq}, max_len={max_len}{extra}")

    # Cross-table integrity & anomalies checks
    print("\n=== CROSS-TABLE CHECKS ===")
    pa_ue = set(r["principio_attivo"].strip().lower() for r in tables["AUTORIZZAZIONE_UE.csv"] if r["principio_attivo"].strip())
    pa_det = set(r["principio_attivo"].strip().lower() for r in tables["DETERMINA_AIFA.csv"] if r["principio_attivo"].strip())
    pa_farm = set(r["principio_attivo"].strip().lower() for r in tables["FARMACO.csv"] if r["principio_attivo"].strip())
    pa_ind = set(r["principio_attivo"].strip().lower() for r in tables["INDICAZIONE.csv"] if r["principio_attivo"].strip())
    pa_ca = set(r["principio_attivo"].strip().lower() for r in tables["CENTRO_AUTORIZZATO.csv"] if r["principio_attivo"].strip())
    pa_pt = set(r["principio_attivo"].strip().lower() for r in tables["PIANO_TERAPEUTICO.csv"] if r["principio_attivo"].strip())

    print("PA in FARMACO not in UE:", len(pa_farm - pa_ue), sorted(pa_farm - pa_ue)[:10])
    print("PA in DETERMINA not in UE:", len(pa_det - pa_ue), sorted(pa_det - pa_ue)[:10])
    print("PA in INDICAZIONE not in FARMACO:", len(pa_ind - pa_farm), sorted(pa_ind - pa_farm)[:10])
    print("PA in CENTRO_AUTORIZZATO not in FARMACO:", len(pa_ca - pa_farm), sorted(pa_ca - pa_farm)[:10])
    print("PA in PIANO_TERAPEUTICO not in FARMACO:", len(pa_pt - pa_farm), sorted(pa_pt - pa_farm)[:10])

    str_master = set(r["codice_struttura"].strip() for r in tables["STRUTTURA.csv"] if r["codice_struttura"].strip())
    str_ca = set(r["codice_struttura"].strip() for r in tables["CENTRO_AUTORIZZATO.csv"] if r["codice_struttura"].strip())
    str_reg = set(r["codice_struttura"].strip() for r in tables["REGISTRO_AIFA.csv"] if r["codice_struttura"].strip())
    str_med = set(r["codice_struttura"].strip() for r in tables["MEDICO.csv"] if r["codice_struttura"].strip())
    str_pt = set(r["codice_struttura"].strip() for r in tables["PIANO_TERAPEUTICO.csv"] if r["codice_struttura"].strip())

    print("STR in CA not in STRUTTURA:", str_ca - str_master)
    print("STR in REGISTRO not in STRUTTURA:", str_reg - str_master)
    print("STR in MEDICO not in STRUTTURA:", str_med - str_master)
    print("STR in PT not in STRUTTURA:", str_pt - str_master)

    prot_atto = set(r["protocollo"].strip() for r in tables["ATTO_REGIONALE.csv"] if r["protocollo"].strip())
    prot_testo = set(r["protocollo"].strip() for r in tables["TESTO_ATTO.csv"] if r["protocollo"].strip())
    prot_ca = set(r["protocollo_atto"].strip() for r in tables["CENTRO_AUTORIZZATO.csv"] if r["protocollo_atto"].strip())
    print("PROT in TESTO_ATTO not in ATTO_REGIONALE:", prot_testo - prot_atto)
    print("PROT in CA not in ATTO_REGIONALE:", prot_ca - prot_atto)

    det_num = set(r["numero_determina"].strip() for r in tables["DETERMINA_AIFA.csv"] if r["numero_determina"].strip())
    det_atto = set(r["numero_determina_recepita"].strip() for r in tables["ATTO_REGIONALE.csv"] if r["numero_determina_recepita"].strip())
    print("DET recepita in ATTO not in DETERMINA_AIFA:", det_atto - det_num)

    # Check ATTO_REGIONALE sostituzioni e richiami
    sost = set(r["protocollo_atto_sostituito"].strip() for r in tables["ATTO_REGIONALE.csv"] if r["protocollo_atto_sostituito"].strip())
    rich = set(r["protocollo_atto_richiamato"].strip() for r in tables["ATTO_REGIONALE.csv"] if r["protocollo_atto_richiamato"].strip())
    print("Atto sostituito not in ATTO_REGIONALE:", sost - prot_atto)
    print("Atto richiamato not in ATTO_REGIONALE:", rich - prot_atto)

    # Check PIANO_TERAPEUTICO vs PRESCRIZIONE vs EROGAZIONE
    pt_ids = set(r["codice_piano"].strip() for r in tables["PIANO_TERAPEUTICO.csv"])
    pr_pt = set(r["codice_piano"].strip() for r in tables["PRESCRIZIONE.csv"])
    print("PR codice_piano not in PT:", len(pr_pt - pt_ids), list(pr_pt - pt_ids)[:10])

    pr_ids = set(r["codice_prescrizione"].strip() for r in tables["PRESCRIZIONE.csv"])
    er_pr = set(r["codice_prescrizione"].strip() for r in tables["EROGAZIONE.csv"])
    print("ER codice_prescrizione not in PR:", len(er_pr - pr_ids), list(er_pr - pr_ids)[:10])

    aic_farm = set(r["codice_aic"].strip() for r in tables["FARMACO.csv"])
    er_aic = set(r["codice_aic"].strip() for r in tables["EROGAZIONE.csv"])
    print("ER codice_aic not in FARMACO:", len(er_aic - aic_farm), list(er_aic - aic_farm)[:10])

    # Check MEDICO registri vs REGISTRO_AIFA
    reg_ids = set(r["codice_registro"].strip() for r in tables["REGISTRO_AIFA.csv"])
    med_regs = set()
    for r in tables["MEDICO.csv"]:
        for x in r["registri_abilitati"].split("|"):
            if x.strip():
                med_regs.add(x.strip())
    print("MEDICO registri not in REGISTRO_AIFA:", med_regs - reg_ids)

    # Check INDICAZIONE codice_registro vs REGISTRO_AIFA
    ind_regs = set(r["codice_registro"].strip() for r in tables["INDICAZIONE.csv"] if r["codice_registro"].strip())
    print("INDICAZIONE codice_registro not in REGISTRO_AIFA:", ind_regs - reg_ids)

    # Check farmacie in EROGAZIONE
    farmacie = Counter(r["farmacia"].strip() for r in tables["EROGAZIONE.csv"])
    canali = Counter(r["canale"].strip() for r in tables["EROGAZIONE.csv"])
    print("EROGAZIONE canali:", dict(canali))
    print("EROGAZIONE unique farmacie:", len(farmacie))

    # Check duplicate keys in master files
    print("Unique codice_aic in FARMACO:", len(aic_farm), "vs rows:", len(tables["FARMACO.csv"]))
    print("Unique codice_indicazione in INDICAZIONE:", len(set(r["codice_indicazione"].strip() for r in tables["INDICAZIONE.csv"])), "vs rows:", len(tables["INDICAZIONE.csv"]))
    print("Unique codice_piano in PT:", len(pt_ids), "vs rows:", len(tables["PIANO_TERAPEUTICO.csv"]))
    print("Unique codice_prescrizione in PR:", len(pr_ids), "vs rows:", len(tables["PRESCRIZIONE.csv"]))
    print("Unique codice_erogazione in ER:", len(set(r["codice_erogazione"].strip() for r in tables["EROGAZIONE.csv"])), "vs rows:", len(tables["EROGAZIONE.csv"]))
    print("Unique codice_visita in VISITA:", len(set(r["codice_visita"].strip() for r in tables["VISITA_FOLLOWUP.csv"])), "vs rows:", len(tables["VISITA_FOLLOWUP.csv"]))

if __name__ == "__main__":
    main()
