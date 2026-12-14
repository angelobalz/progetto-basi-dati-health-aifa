-- =============================================================================
-- 03_trigger.sql
-- Trigger PL/SQL per garantire l'integrità regolatoria e clinica operativa
-- Nota: eseguire DOPO 02_caricamento.sql in modo da preservare le anomalie
--       storiche nel DB e bloccare solo nuove operazioni non conformi.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. Chiusura automatica delle autorizzazioni di un atto sostituito
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TRIGGER TRG_ATTO_SOSTITUTIVO
AFTER INSERT ON ATTO_REGIONALE
FOR EACH ROW
WHEN (NEW.id_atto_sostituito IS NOT NULL)
DECLARE
    v_data_chiusura DATE := NVL(:NEW.data_atto, TRUNC(SYSDATE));
    v_updated       NUMBER := 0;
BEGIN
    UPDATE AUTORIZZAZIONE_REGIONALE
       SET data_fine = CASE
                           WHEN data_inizio <= v_data_chiusura THEN v_data_chiusura
                           ELSE data_inizio
                       END,
           stato     = 'CHIUSA'
     WHERE id_atto = :NEW.id_atto_sostituito
       AND (stato = 'ATTIVA' OR data_fine IS NULL);

    v_updated := SQL%ROWCOUNT;

    IF v_updated > 0 THEN
        INSERT INTO LOG_ANOMALIE (entita, chiave_rif, motivo, azione)
        VALUES (
            'AUTORIZZAZIONE_REGIONALE',
            'ATTO_ID:' || TO_CHAR(:NEW.id_atto_sostituito),
            'Chiusura automatica di ' || v_updated || ' autorizzazioni sostituite da atto ' || NVL(:NEW.protocollo, TO_CHAR(:NEW.id_atto)),
            'CHIUSURA_AUTOMATICA'
        );
    END IF;
END;
/

-- -----------------------------------------------------------------------------
-- 2. Controllo autorizzazione regionale all'emissione di un Piano Terapeutico
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TRIGGER TRG_PIANO_AUTORIZZAZIONE
BEFORE INSERT OR UPDATE ON PIANO_TERAPEUTICO
FOR EACH ROW
DECLARE
    v_cnt_auth       NUMBER := 0;
    v_str_medico     VARCHAR2(15);
    v_cod_registro   VARCHAR2(15);
    v_cnt_reg_med    NUMBER := 0;
BEGIN
    -- Verifica coerenza medico -> struttura
    SELECT codice_struttura
      INTO v_str_medico
      FROM MEDICO
     WHERE codice_medico = :NEW.codice_medico;

    IF v_str_medico <> :NEW.codice_struttura THEN
        RAISE_APPLICATION_ERROR(
            -20010,
            'Piano rifiutato: il medico ' || :NEW.codice_medico ||
            ' appartiene alla struttura ' || v_str_medico ||
            ' e non alla struttura ' || :NEW.codice_struttura || '.'
        );
    END IF;

    -- Verifica che la struttura sia autorizzata per principio attivo + indicazione alla data di emissione
    SELECT COUNT(*)
      INTO v_cnt_auth
      FROM AUTORIZZAZIONE_REGIONALE ar
     WHERE ar.codice_struttura   = :NEW.codice_struttura
       AND LOWER(ar.principio_attivo) = LOWER(:NEW.principio_attivo)
       AND ar.codice_indicazione = :NEW.codice_indicazione
       AND ar.stato              = 'ATTIVA'
       AND :NEW.data_emissione  >= ar.data_inizio
       AND (ar.data_fine IS NULL OR :NEW.data_emissione <= ar.data_fine);

    IF v_cnt_auth = 0 THEN
        RAISE_APPLICATION_ERROR(
            -20011,
            'Piano rifiutato: la struttura ' || :NEW.codice_struttura ||
            ' non risulta autorizzata per ' || :NEW.principio_attivo ||
            ' (' || :NEW.codice_indicazione || ') in data ' ||
            TO_CHAR(:NEW.data_emissione, 'YYYY-MM-DD') || '.'
        );
    END IF;

    -- Verifica abilitazione del medico al registro AIFA (se l'indicazione ne prevede uno)
    SELECT codice_registro
      INTO v_cod_registro
      FROM INDICAZIONE
     WHERE codice_indicazione = :NEW.codice_indicazione;

    IF v_cod_registro IS NOT NULL THEN
        SELECT COUNT(*)
          INTO v_cnt_reg_med
          FROM ABILITAZIONE_MEDICO_REGISTRO amr
         WHERE amr.codice_medico   = :NEW.codice_medico
           AND amr.codice_registro = v_cod_registro;

        IF v_cnt_reg_med = 0 THEN
            RAISE_APPLICATION_ERROR(
                -20012,
                'Piano rifiutato: il medico ' || :NEW.codice_medico ||
                ' non risulta abilitato al registro AIFA ' || v_cod_registro || '.'
            );
        END IF;
    END IF;
END;
/

-- -----------------------------------------------------------------------------
-- 3. Rifiuto automatico prescrizione su piano scaduto o struttura non autorizzata
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TRIGGER TRG_PRESCRIZIONE_VALIDITA
BEFORE INSERT OR UPDATE ON PRESCRIZIONE
FOR EACH ROW
DECLARE
    v_struttura    VARCHAR2(15);
    v_principio    VARCHAR2(100);
    v_indicazione  VARCHAR2(15);
    v_data_em      DATE;
    v_data_scad    DATE;
    v_cnt_auth     NUMBER := 0;
BEGIN
    SELECT codice_struttura, principio_attivo, codice_indicazione, data_emissione, data_scadenza
      INTO v_struttura, v_principio, v_indicazione, v_data_em, v_data_scad
      FROM PIANO_TERAPEUTICO
     WHERE codice_piano = :NEW.codice_piano;

    IF :NEW.data_prescrizione < v_data_em OR :NEW.data_prescrizione > v_data_scad THEN
        RAISE_APPLICATION_ERROR(
            -20020,
            'Prescrizione rifiutata: data prescrizione (' ||
            TO_CHAR(:NEW.data_prescrizione, 'YYYY-MM-DD') ||
            ') esterna alla validità del piano ' || :NEW.codice_piano ||
            ' (' || TO_CHAR(v_data_em, 'YYYY-MM-DD') || ' - ' ||
            TO_CHAR(v_data_scad, 'YYYY-MM-DD') || ').'
        );
    END IF;

    SELECT COUNT(*)
      INTO v_cnt_auth
      FROM AUTORIZZAZIONE_REGIONALE ar
     WHERE ar.codice_struttura   = v_struttura
       AND LOWER(ar.principio_attivo) = LOWER(v_principio)
       AND ar.codice_indicazione = v_indicazione
       AND ar.stato              = 'ATTIVA'
       AND v_data_em            >= ar.data_inizio
       AND (ar.data_fine IS NULL OR v_data_em <= ar.data_fine);

    IF v_cnt_auth = 0 THEN
        RAISE_APPLICATION_ERROR(
            -20021,
            'Prescrizione rifiutata: la struttura ' || v_struttura ||
            ' del piano ' || :NEW.codice_piano ||
            ' non è autorizzata per ' || v_principio || ' (' || v_indicazione || ').'
        );
    END IF;
END;
/

-- -----------------------------------------------------------------------------
-- 4. Controllo coerenza Erogazione (prescrizione valida, date e principio attivo)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TRIGGER TRG_EROGAZIONE_CONTROLLO
BEFORE INSERT OR UPDATE ON EROGAZIONE
FOR EACH ROW
DECLARE
    v_data_presc  DATE;
    v_pa_piano    VARCHAR2(100);
    v_pa_farmaco  VARCHAR2(100);
BEGIN
    IF :NEW.codice_prescrizione IS NULL THEN
        RAISE_APPLICATION_ERROR(
            -20030,
            'Erogazione rifiutata: è obbligatorio associare una prescrizione valida.'
        );
    END IF;

    SELECT pr.data_prescrizione, pt.principio_attivo
      INTO v_data_presc, v_pa_piano
      FROM PRESCRIZIONE pr
      JOIN PIANO_TERAPEUTICO pt ON pt.codice_piano = pr.codice_piano
     WHERE pr.codice_prescrizione = :NEW.codice_prescrizione;

    IF :NEW.data_erogazione < v_data_presc THEN
        RAISE_APPLICATION_ERROR(
            -20031,
            'Erogazione rifiutata: la data di erogazione precede la data della prescrizione.'
        );
    END IF;

    SELECT principio_attivo
      INTO v_pa_farmaco
      FROM FARMACO
     WHERE codice_aic = :NEW.codice_aic;

    IF LOWER(v_pa_farmaco) <> LOWER(v_pa_piano) THEN
        RAISE_APPLICATION_ERROR(
            -20032,
            'Erogazione rifiutata: principio attivo del farmaco AIC ' || :NEW.codice_aic ||
            ' (' || v_pa_farmaco || ') non coerente con il piano (' || v_pa_piano || ').'
        );
    END IF;
END;
/

-- -----------------------------------------------------------------------------
-- 5. Controllo coerenza paziente/date su Visita di Follow-Up
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TRIGGER TRG_VISITA_COERENZA
BEFORE INSERT OR UPDATE ON VISITA_FOLLOWUP
FOR EACH ROW
DECLARE
    v_paz_piano    VARCHAR2(15);
    v_data_nascita DATE;
BEGIN
    SELECT codice_paziente
      INTO v_paz_piano
      FROM PIANO_TERAPEUTICO
     WHERE codice_piano = :NEW.codice_piano;

    IF v_paz_piano <> :NEW.codice_paziente THEN
        RAISE_APPLICATION_ERROR(
            -20040,
            'Visita rifiutata: il paziente ' || :NEW.codice_paziente ||
            ' non corrisponde all''intestatario del piano ' || :NEW.codice_piano || '.'
        );
    END IF;

    SELECT data_nascita
      INTO v_data_nascita
      FROM PAZIENTE
     WHERE codice_paziente = :NEW.codice_paziente;

    IF :NEW.data_visita < v_data_nascita THEN
        RAISE_APPLICATION_ERROR(
            -20041,
            'Visita rifiutata: la data della visita precede la data di nascita del paziente.'
        );
    END IF;
END;
/
