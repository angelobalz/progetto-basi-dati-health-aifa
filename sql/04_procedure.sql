-- =============================================================================
-- 04_procedure.sql
-- Funzioni e Stored Procedure PL/SQL per verifica prescrivibilità,
-- gestione operativa del percorso regolatorio/clinico e audit anomalie.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. Funzione: verifica se una struttura può prescrivere un farmaco/indicazione
--    Risponde alla domanda operativa centrale del farmacista / medico.
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION FN_VERIFICA_PRESCRIVIBILITA (
    p_codice_struttura   IN VARCHAR2,
    p_principio_attivo   IN VARCHAR2,
    p_codice_indicazione IN VARCHAR2 DEFAULT NULL,
    p_data_rif           IN DATE     DEFAULT DATE '2026-09-30'
) RETURN VARCHAR2 AS
    v_esito_det    VARCHAR2(60);
    v_cnt_det_ok   NUMBER := 0;
    v_cnt_aut      NUMBER := 0;
    v_cod_reg      VARCHAR2(15);
    v_cnt_ab_reg   NUMBER := 0;
BEGIN
    -- 1) Controllo stato determina AIFA per il principio attivo
    SELECT COUNT(*)
      INTO v_cnt_det_ok
      FROM DETERMINA_AIFA d
      JOIN DETERMINA_PRINCIPIO dp ON dp.id_determina = d.id_determina
     WHERE LOWER(dp.principio_attivo) = LOWER(p_principio_attivo)
       AND d.esito = 'Ammesso alla rimborsabilità';

    IF v_cnt_det_ok = 0 THEN
        BEGIN
            SELECT d.esito
              INTO v_esito_det
              FROM DETERMINA_AIFA d
              JOIN DETERMINA_PRINCIPIO dp ON dp.id_determina = d.id_determina
             WHERE LOWER(dp.principio_attivo) = LOWER(p_principio_attivo)
             FETCH FIRST 1 ROW ONLY;

            RETURN 'NON PRESCRIVIBILE: ' || p_principio_attivo ||
                   ' ha esito AIFA "' || v_esito_det || '" (non rimborsabile SSN).';
        EXCEPTION
            WHEN NO_DATA_FOUND THEN
                RETURN 'NON PRESCRIVIBILE: nessuna determina AIFA di rimborsabilità trovata per ' || p_principio_attivo || '.';
        END;
    END IF;

    -- 2) Controllo autorizzazione regionale per la struttura alla data di riferimento
    SELECT COUNT(*)
      INTO v_cnt_aut
      FROM AUTORIZZAZIONE_REGIONALE ar
     WHERE ar.codice_struttura = p_codice_struttura
       AND LOWER(ar.principio_attivo) = LOWER(p_principio_attivo)
       AND (p_codice_indicazione IS NULL OR ar.codice_indicazione = p_codice_indicazione)
       AND ar.stato = 'ATTIVA'
       AND p_data_rif >= ar.data_inizio
       AND (ar.data_fine IS NULL OR p_data_rif <= ar.data_fine);

    IF v_cnt_aut = 0 THEN
        RETURN 'NON AUTORIZZATA: la struttura ' || p_codice_struttura ||
               ' non dispone di autorizzazione regionale attiva per ' || p_principio_attivo ||
               CASE WHEN p_codice_indicazione IS NOT NULL THEN ' (' || p_codice_indicazione || ')' ELSE '' END ||
               ' alla data ' || TO_CHAR(p_data_rif, 'DD/MM/YYYY') || '.';
    END IF;

    -- 3) Controllo eventuale registro AIFA richiesto dall'indicazione
    IF p_codice_indicazione IS NOT NULL THEN
        BEGIN
            SELECT codice_registro
              INTO v_cod_reg
              FROM INDICAZIONE
             WHERE codice_indicazione = p_codice_indicazione;

            IF v_cod_reg IS NOT NULL THEN
                SELECT COUNT(*)
                  INTO v_cnt_ab_reg
                  FROM ABILITAZIONE_REGISTRO
                 WHERE codice_struttura = p_codice_struttura
                   AND codice_registro  = v_cod_reg;

                IF v_cnt_ab_reg = 0 THEN
                    RETURN 'AUTORIZZAZIONE PARZIALE: struttura autorizzata dalla Regione ma non abilitata al registro AIFA ' || v_cod_reg || '.';
                END IF;
            END IF;
        EXCEPTION
            WHEN NO_DATA_FOUND THEN
                NULL;
        END;
    END IF;

    RETURN 'AUTORIZZATA: la struttura ' || p_codice_struttura ||
           ' può prescrivere ' || p_principio_attivo ||
           CASE WHEN p_codice_indicazione IS NOT NULL THEN ' per ' || p_codice_indicazione ELSE '' END ||
           ' alla data ' || TO_CHAR(p_data_rif, 'DD/MM/YYYY') || '.';
END;
/

-- -----------------------------------------------------------------------------
-- 2. Procedura: Audit delle anomalie storiche nei dati caricati
--    Popola LOG_ANOMALIE con i piani emessi da strutture non autorizzate,
--    le prescrizioni collegate e le erogazioni prive di prescrizione valida.
-- -----------------------------------------------------------------------------
CREATE OR REPLACE PROCEDURE SP_AUDIT_ANOMALIE_STORICHE AS
    v_cnt_pt NUMBER := 0;
    v_cnt_pr NUMBER := 0;
    v_cnt_er NUMBER := 0;
BEGIN
    DELETE FROM LOG_ANOMALIE WHERE azione = 'AUDIT_STORICO';

    -- Piani terapeutici emessi in strutture non autorizzate alla data di emissione
    INSERT INTO LOG_ANOMALIE (entita, chiave_rif, motivo, azione)
    SELECT 'PIANO_TERAPEUTICO',
           pt.codice_piano,
           'Struttura ' || pt.codice_struttura || ' non autorizzata per ' ||
           pt.principio_attivo || ' (' || pt.codice_indicazione || ') al ' ||
           TO_CHAR(pt.data_emissione, 'YYYY-MM-DD'),
           'AUDIT_STORICO'
      FROM PIANO_TERAPEUTICO pt
     WHERE NOT EXISTS (
         SELECT 1
           FROM AUTORIZZAZIONE_REGIONALE ar
          WHERE ar.codice_struttura   = pt.codice_struttura
            AND LOWER(ar.principio_attivo) = LOWER(pt.principio_attivo)
            AND ar.codice_indicazione = pt.codice_indicazione
            AND pt.data_emissione    >= ar.data_inizio
            AND (ar.data_fine IS NULL OR pt.data_emissione <= ar.data_fine)
     );
    v_cnt_pt := SQL%ROWCOUNT;

    -- Prescrizioni su piani non conformi o fuori finestra di validità
    INSERT INTO LOG_ANOMALIE (entita, chiave_rif, motivo, azione)
    SELECT 'PRESCRIZIONE',
           pr.codice_prescrizione,
           CASE
               WHEN pr.data_prescrizione < pt.data_emissione OR pr.data_prescrizione > pt.data_scadenza
               THEN 'Data prescrizione fuori validità piano ' || pt.codice_piano
               ELSE 'Prescrizione collegata a piano non conforme (' || pt.codice_piano || ')'
           END,
           'AUDIT_STORICO'
      FROM PRESCRIZIONE pr
      JOIN PIANO_TERAPEUTICO pt ON pt.codice_piano = pr.codice_piano
     WHERE pr.data_prescrizione < pt.data_emissione
        OR pr.data_prescrizione > pt.data_scadenza
        OR NOT EXISTS (
            SELECT 1
              FROM AUTORIZZAZIONE_REGIONALE ar
             WHERE ar.codice_struttura   = pt.codice_struttura
               AND LOWER(ar.principio_attivo) = LOWER(pt.principio_attivo)
               AND ar.codice_indicazione = pt.codice_indicazione
               AND pt.data_emissione    >= ar.data_inizio
               AND (ar.data_fine IS NULL OR pt.data_emissione <= ar.data_fine)
        );
    v_cnt_pr := SQL%ROWCOUNT;

    -- Erogazioni storiche senza prescrizione valida o collegate a piani non conformi
    INSERT INTO LOG_ANOMALIE (entita, chiave_rif, motivo, azione)
    SELECT 'EROGAZIONE',
           er.codice_erogazione,
           CASE
               WHEN er.codice_prescrizione IS NULL
               THEN 'Erogazione senza prescrizione valida (rif: ' || er.codice_prescrizione_raw || ')'
               ELSE 'Erogazione associata a prescrizione/piano non conforme (' || er.codice_prescrizione || ')'
           END,
           'AUDIT_STORICO'
      FROM EROGAZIONE er
      LEFT JOIN PRESCRIZIONE pr ON pr.codice_prescrizione = er.codice_prescrizione
      LEFT JOIN PIANO_TERAPEUTICO pt ON pt.codice_piano = pr.codice_piano
     WHERE er.codice_prescrizione IS NULL
        OR pr.data_prescrizione < pt.data_emissione
        OR pr.data_prescrizione > pt.data_scadenza
        OR NOT EXISTS (
            SELECT 1
              FROM AUTORIZZAZIONE_REGIONALE ar
             WHERE ar.codice_struttura   = pt.codice_struttura
               AND LOWER(ar.principio_attivo) = LOWER(pt.principio_attivo)
               AND ar.codice_indicazione = pt.codice_indicazione
               AND pt.data_emissione    >= ar.data_inizio
               AND (ar.data_fine IS NULL OR pt.data_emissione <= ar.data_fine)
        );
    v_cnt_er := SQL%ROWCOUNT;

    COMMIT;
    DBMS_OUTPUT.PUT_LINE(
        'Audit completato -> Piani non conformi: ' || v_cnt_pt ||
        ', Prescrizioni: ' || v_cnt_pr ||
        ', Erogazioni: ' || v_cnt_er
    );
END;
/

-- -----------------------------------------------------------------------------
-- 3. Procedura: Emissione sicura di un nuovo Piano Terapeutico
-- -----------------------------------------------------------------------------
CREATE OR REPLACE PROCEDURE SP_EMETTI_PIANO_TERAPEUTICO (
    p_codice_piano       IN VARCHAR2,
    p_codice_paziente    IN VARCHAR2,
    p_codice_medico      IN VARCHAR2,
    p_codice_struttura   IN VARCHAR2,
    p_principio_attivo   IN VARCHAR2,
    p_codice_indicazione IN VARCHAR2,
    p_posologia          IN VARCHAR2,
    p_data_emissione     IN DATE,
    p_data_scadenza      IN DATE
) AS
    v_msg_prescr VARCHAR2(500);
BEGIN
    v_msg_prescr := FN_VERIFICA_PRESCRIVIBILITA(
        p_codice_struttura, p_principio_attivo, p_codice_indicazione, p_data_emissione
    );

    IF v_msg_prescr NOT LIKE 'AUTORIZZATA%' THEN
        RAISE_APPLICATION_ERROR(-20050, v_msg_prescr);
    END IF;

    INSERT INTO PIANO_TERAPEUTICO (
        codice_piano, codice_paziente, codice_medico, codice_struttura,
        principio_attivo, codice_indicazione, posologia, data_emissione, data_scadenza
    ) VALUES (
        p_codice_piano, p_codice_paziente, p_codice_medico, p_codice_struttura,
        p_principio_attivo, p_codice_indicazione, p_posologia, p_data_emissione, p_data_scadenza
    );

    COMMIT;
    DBMS_OUTPUT.PUT_LINE('Piano terapeutico ' || p_codice_piano || ' emesso correttamente.');
EXCEPTION
    WHEN OTHERS THEN
        ROLLBACK;
        RAISE;
END;
/

-- -----------------------------------------------------------------------------
-- 4. Procedura: Registrazione atto sostitutivo e apertura nuove autorizzazioni
-- -----------------------------------------------------------------------------
CREATE OR REPLACE PROCEDURE SP_SOSTITUISCI_ATTO_REGIONALE (
    p_nuovo_protocollo    IN  VARCHAR2,
    p_data_atto           IN  DATE,
    p_tipo_atto           IN  VARCHAR2,
    p_oggetto             IN  VARCHAR2,
    p_id_atto_sostituito  IN  NUMBER,
    p_id_determina        IN  NUMBER DEFAULT NULL,
    p_nuovo_id_atto       OUT NUMBER
) AS
BEGIN
    INSERT INTO ATTO_REGIONALE (
        protocollo, data_atto, tipo_atto, oggetto,
        id_determina_recepita, id_atto_sostituito
    ) VALUES (
        p_nuovo_protocollo, p_data_atto, p_tipo_atto, p_oggetto,
        p_id_determina, p_id_atto_sostituito
    )
    RETURNING id_atto INTO p_nuovo_id_atto;

    -- Il trigger TRG_ATTO_SOSTITUTIVO chiude automaticamente le autorizzazioni
    -- legate a p_id_atto_sostituito.
    COMMIT;
    DBMS_OUTPUT.PUT_LINE('Registrato atto sostitutivo ID=' || p_nuovo_id_atto);
EXCEPTION
    WHEN OTHERS THEN
        ROLLBACK;
        RAISE;
END;
/
