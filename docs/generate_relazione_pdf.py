"""
Genera la Relazione Tecnica in PDF (docs/Relazione_Progetto_Health.pdf)
con fpdf2 a partire dai dati reali e dalle scelte progettuali verificate.
"""

import json
import os
from fpdf import FPDF

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORT_JSON = os.path.join(BASE_DIR, "etl", "etl_report.json")
OUT_PDF = os.path.join(BASE_DIR, "docs", "Relazione_Progetto_Health.pdf")


class PDF(FPDF):
    def header(self):
        if self.page_no() > 1:
            self.set_font("Helvetica", "I", 8)
            self.set_text_color(100, 116, 139)
            self.cell(0, 8, "Progetto Basi di Dati a.a. 2026/2027 - Traccia Health (Farmaci Innovativi)", align="L")
            self.ln(8)

    def footer(self):
        self.set_y(-15)
        self.set_font("Helvetica", "I", 8)
        self.set_text_color(100, 116, 139)
        self.cell(0, 10, f"Pagina {self.page_no()}", align="C")

    def section_title(self, title):
        self.ln(4)
        self.set_font("Helvetica", "B", 13)
        self.set_text_color(15, 23, 42)
        self.cell(0, 8, title, ln=True)
        self.set_draw_color(37, 99, 235)
        self.line(self.get_x(), self.get_y(), 195, self.get_y())
        self.ln(3)

    def sub_title(self, title):
        self.ln(2)
        self.set_font("Helvetica", "B", 11)
        self.set_text_color(30, 64, 175)
        self.cell(0, 7, title, ln=True)

    def body_text(self, text):
        self.set_font("Helvetica", "", 10)
        self.set_text_color(30, 41, 59)
        self.multi_cell(0, 5.5, text)
        self.ln(1.5)

    def bullet(self, text):
        self.set_font("Helvetica", "", 10)
        self.set_text_color(30, 41, 59)
        self.set_x(14)
        self.multi_cell(0, 5.5, f"- {text}")


def main():
    with open(REPORT_JSON, "r", encoding="utf-8") as f:
        rep = json.load(f)

    pdf = PDF()
    pdf.set_auto_page_break(auto=True, margin=18)

    # Copertina
    pdf.add_page()
    pdf.ln(35)
    pdf.set_font("Helvetica", "B", 22)
    pdf.set_text_color(15, 23, 42)
    pdf.multi_cell(0, 11, "Progettazione e Sviluppo di una Base di Dati per Farmaci Innovativi e ad Alto Costo", align="C")
    pdf.ln(6)
    pdf.set_font("Helvetica", "", 13)
    pdf.set_text_color(51, 65, 85)
    pdf.cell(0, 8, "Traccia di Progetto - Healthcare (EMA / AIFA / Regione Campania)", align="C", ln=True)
    pdf.ln(15)
    pdf.set_font("Helvetica", "", 11)
    pdf.cell(0, 7, "Corso di Basi di Dati - A.A. 2026/2027", align="C", ln=True)
    pdf.cell(0, 7, "Docente: Prof. Vincenzo Moscato", align="C", ln=True)
    pdf.ln(20)
    pdf.set_font("Helvetica", "I", 10)
    pdf.cell(0, 7, "DBMS Target: Oracle Database (23ai Free / 21c XE)", align="C", ln=True)
    pdf.cell(0, 7, "Dashboard & Assistente Text-to-SQL: Streamlit + Plotly + LLM (Sola Lettura)", align="C", ln=True)

    # Sezione 1: Pre-processing
    pdf.add_page()
    pdf.section_title("1. Analisi, Pulizia e Integrazione dei Dati (ETL)")
    pdf.body_text(
        "Il dataset di partenza e composto da 17 file CSV eterogenei (9 di dominio regolatorio reale EMA/AIFA/Regione Campania "
        "e 8 di dominio clinico sintetico). La pipeline Python (etl/build_etl.py) ha effettuato le seguenti operazioni di bonifica:"
    )
    pdf.bullet("Uniformazione formati temporali: conversione deterministica in formato ISO YYYY-MM-DD di date miste (YYYY-MM-DD, DD/MM/YYYY, DD-MM-YYYY, DD.MM.YYYY).")
    pdf.bullet("Normalizzazione numerica: conversione del separatore decimale virgola in punto su EROGAZIONE.costo_euro (es. 5757,67 -> 5757.67).")
    pdf.bullet(f"Gestione Note Scansionate e Atti Storici: assegnazione chiave surrogata id_atto alle {rep['anomalies']['atti_note_scansionate_senza_protocollo']} note prive di protocollo e creazione di 3 record placeholder ({', '.join(rep['anomalies']['atti_placeholder_storici'])}) per preservare l'integrita referenziale delle sostituzioni/richiami.")
    pdf.bullet(f"Disambiguazione Strutture: risoluzione di {rep['anomalies']['ca_senza_codice_disambiguate']} denominazioni troncate in CENTRO_AUTORIZZATO mediante riscontro sui testi delle delibere regionali (TESTO_ATTO.csv); le restanti {rep['anomalies']['ca_senza_codice_ambigue_null']} sigle ambigue mantengono codice_struttura NULL preservando denominazione_raw.")
    pdf.bullet(f"Strutture extra-anagrafiche AIFA: censimento delle {len(rep['anomalies']['strutture_territoriali_extra_censite'])} strutture territoriali/private presenti in REGISTRO_AIFA (STR901-STR905) con flag_territoriale_extra='S'.")
    pdf.bullet(f"Deduplicazione e Anomalie Storiche: rimozione di {rep['anomalies']['erogazioni_duplicate_rimosse']} duplicati esatti in EROGAZIONE; preservazione delle {rep['anomalies']['erogazioni_senza_prescrizione_valida']} erogazioni storiche prive di prescrizione valida tramite codice_prescrizione nullable e codice_prescrizione_raw.")

    # Sezione 2: Progettazione Concettuale e Logica
    pdf.section_title("2. Progettazione Concettuale e Logica")
    pdf.body_text(
        "Lo schema concettuale E/R modella l'intera filiera regolatoria (EMA -> AIFA -> Regione Campania) e clinica "
        "(Paziente -> Diagnosi -> Piano Terapeutico -> Prescrizione -> Erogazione -> Follow-up). "
        "La traduzione nel modello relazionale (23 tabelle in 3NF/BCNF) risolve le principali criticita strutturali dei CSV:"
    )
    pdf.bullet("Entita perno PRINCIPIO_ATTIVO (156 record): unifica i principi attivi provenienti da tutte le fonti regolatorie e cliniche.")
    pdf.bullet("Separazione DETERMINA_AIFA (106) e DETERMINA_PRINCIPIO (110): gestisce determine multi-farmaco (es. 54/2024, 466/2024, 178/2025, 1760/2025), pareri CSE non ammessi privi di numero (donanemab, lecanemab) e numeri omonimi in date diverse (35/2024).")
    pdf.bullet("Normalizzazione 1NF di REGISTRO_AIFA (153) / ABILITAZIONE_REGISTRO (3.282) e MEDICO (257) / ABILITAZIONE_MEDICO_REGISTRO (2.696).")
    pdf.bullet("Separazione di FARMACIA (59) e NOTA_CLINICA (7.498, relazione 1:1 con VISITA_FOLLOWUP) per ridurre la ridondanza e isolare i campi testuali lunghi.")

    # Sezione 3: Progettazione Fisica, Concorrenza e Affidabilita
    pdf.section_title("3. Progettazione Fisica, Indici, Concorrenza e Affidabilita")
    pdf.sub_title("3.1 Dimensionamento Fisico e Tipi Oracle")
    pdf.body_text(
        "Sono stati impiegati tipi nativi Oracle ottimizzati: VARCHAR2 per identificativi e descrizioni, NUMBER(12,2) per gli importi, "
        "DATE per la temporalita, CLOB esclusivamente per testi estesi (indicazioni EMA e pagine degli atti regionali) e "
        "GENERATED BY DEFAULT AS IDENTITY per le chiavi surrogate. Considerando ~60.000 tuple complessive attuali e una stima "
        "a regime triennale di ~300.000 tuple (incluse nuove erogazioni e visite), l'occupazione dati stimata e inferiore a 120 MB "
        "(circa 180 MB inclusi indici B-Tree e segmenti LOB)."
    )
    pdf.sub_title("3.2 Indici")
    pdf.body_text(
        "Sono stati definiti 18 indici B-Tree mirati (in sql/01_ddl.sql), tra cui idx_autreg_lookup su "
        "(codice_struttura, principio_attivo, codice_indicazione, data_inizio, data_fine) per accelerare la verifica di autorizzazione "
        "nei trigger e nelle viste di conformita, idx_pt_scadenza per i piani in scadenza, e indici su chiavi esterne cliniche "
        "(EROGAZIONE, PRESCRIZIONE, VISITA_FOLLOWUP)."
    )
    pdf.sub_title("3.3 Controllo di Concorrenza")
    pdf.body_text(
        "Il carico di lavoro e misto (OLTP concorrente per medici/farmacie + OLAP per dashboard regionale). "
        "L'architettura Oracle Multiversion Concurrency Control (MVCC) con isolamento predefinito READ COMMITTED garantisce letture "
        "consistenti senza blocchi tra dashboard analitica e transazioni operative (lettori non bloccano scrittori e viceversa). "
        "Per le operazioni critiche (sostituzione atti in SP_SOSTITUISCI_ATTO_REGIONALE ed emissione piani in SP_EMETTI_PIANO_TERAPEUTICO) "
        "l'atomicita e garantita da transazioni esplicite con lock a livello di tupla (row-level locking)."
    )
    pdf.sub_title("3.4 Backup, Recovery e Replicazione")
    pdf.body_text(
        "Per garantire continuita operativa (RPO vicino a zero, RTO ridotto) in ambito sanitario regionale si adotta:\n"
        "- Backup & Recovery: Oracle RMAN in modalita ARCHIVELOG con backup completi settimanali (Level 0), incrementali giornalieri (Level 1) "
        "e multiplexing dei redo log per Point-in-Time Recovery (PITR).\n"
        "- Replicazione & Alta Disponibilita: Oracle Data Guard in configurazione Physical Standby (modalita Maximum Availability sincrona/asincrona "
        "su sito secondario), consentendo anche l'offload delle interrogazioni analitiche della dashboard/Text-to-SQL sulla replica read-only (Active Data Guard)."
    )

    # Sezione 4: Trigger, Procedure, Viste e Query
    pdf.section_title("4. Logica Applicativa DB (Trigger, Procedure, Viste e Query)")
    pdf.bullet("03_trigger.sql (caricato post-migrazione): TRG_ATTO_SOSTITUTIVO chiude automaticamente le autorizzazioni dell'atto sostituito; TRG_PIANO_AUTORIZZAZIONE verifica appartenenza medico-struttura, autorizzazione regionale attiva e abilitazione al registro AIFA; TRG_PRESCRIZIONE_VALIDITA rifiuta prescrizioni su piani scaduti o strutture non autorizzate; TRG_EROGAZIONE_CONTROLLO verifica prescrizione valida, date e coerenza del principio attivo; TRG_VISITA_COERENZA valida paziente e data.")
    pdf.bullet("04_procedure.sql: FN_VERIFICA_PRESCRIVIBILITA risponde in tempo reale sulla prescrivibilita di un farmaco in una struttura; SP_AUDIT_ANOMALIE_STORICHE popola LOG_ANOMALIE; SP_EMETTI_PIANO_TERAPEUTICO e SP_SOSTITUISCI_ATTO_REGIONALE incapsulano le transazioni critiche.")
    pdf.bullet("05_query.sql: viste V_PIANI_CONFORMITA, V_EROGAZIONI_DETTAGLIO, V_TEMPI_RECEPIMENTO e query statistiche su ASL/strutture, concentrazione spesa (Pareto), trend mensile, scadenze al 30/09/2026, non conformita, tempi GU->Atto e allineamento Registri AIFA.")

    # Sezione 5: Dashboard & Assistente Text-to-SQL
    pdf.section_title("5. Dashboard Analitica e Assistente Text-to-SQL")
    pdf.body_text(
        "La dashboard (Streamlit + Plotly) offre 6 sezioni interattive comprensive di simulatore operativo di prescrivibilita. "
        "La parte facoltativa (assistente Text-to-SQL) traduce domande in italiano in query SQL tramite descrizione esplicita dello schema, "
        "impone validazione sintattica AST (solo SELECT/WITH, blocco DML/DDL) ed esegue le interrogazioni tramite l'utente dedicato "
        "in sola lettura health_readonly."
    )

    pdf.output(OUT_PDF)
    print(f"PDF generato con successo: {OUT_PDF}")


if __name__ == "__main__":
    main()
