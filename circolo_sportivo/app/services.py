"""
Servizi applicativi condivisi:
  - Generazione QR Code in Base64 per l'accesso ai campi
  - Invio email di conferma prenotazione via smtplib (con fallback sicuro)
  - Gestione sicura dei file PDF dei certificati medici fuori da app/static/
"""
import base64
import io
import os
import smtplib
from email.message import EmailMessage

import qrcode
from flask import current_app


def genera_qr_base64(contenuto: str) -> str:
    """Genera un QR code PNG e lo restituisce come stringa Base64 (senza prefisso data URL)."""
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(contenuto)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#14532d", back_color="#ffffff")
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def payload_qr_prenotazione(prenotazione) -> str:
    """Costruisce la stringa univoca codificata nel QR Code della prenotazione."""
    return (
        f"CTP-FABBRICO-1970|"
        f"PREN:{prenotazione.id_prenotazione}|"
        f"CAMPO:{prenotazione.id_campo}|"
        f"DATA:{prenotazione.data.isoformat()}|"
        f"ORA:{prenotazione.ora_inizio.strftime('%H:%M')}-{prenotazione.ora_fine.strftime('%H:%M')}|"
        f"UTENTE:{prenotazione.id_utente}|"
        f"STATO:{prenotazione.stato_pagamento}"
    )


def _invia_messaggio_smtp(
    destinatario: str,
    oggetto: str,
    corpo: str,
    contesto_log: str,
    reply_to: str | None = None,
) -> tuple[bool, str]:
    """Invia un messaggio email via SMTP con fallback locale sicuro."""
    cfg = current_app.config
    smtp_host = cfg.get("SMTP_HOST", "")
    smtp_port = int(cfg.get("SMTP_PORT", 587))
    smtp_user = cfg.get("SMTP_USER", "")
    smtp_password = cfg.get("SMTP_PASSWORD", "")
    smtp_from = cfg.get("SMTP_FROM", "segreteria@ctpfabbrico1970.it")
    use_tls = bool(cfg.get("SMTP_USE_TLS", True))

    if not smtp_host:
        current_app.logger.info(
            "Fallback SMTP locale (%s) verso %s | Oggetto: %s | Anteprima: %s",
            contesto_log,
            destinatario,
            oggetto,
            " ".join(corpo.split())[:220],
        )
        return (
            False,
            f"SMTP non configurato in .env: messaggio registrato in modalità simulata per {destinatario}.",
        )

    msg = EmailMessage()
    msg["Subject"] = oggetto
    msg["From"] = smtp_from
    msg["To"] = destinatario
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(corpo)

    try:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
            if use_tls:
                server.starttls()
            if smtp_user and smtp_password:
                server.login(smtp_user, smtp_password)
            server.send_message(msg)
        return True, f"Email inviata tramite SMTP a {destinatario}."
    except Exception as exc:
        current_app.logger.warning(
            "Invio SMTP fallito (%s, %s): fallback attivato.",
            contesto_log,
            exc,
        )
        return (
            False,
            f"Server SMTP non raggiungibile ({type(exc).__name__}): messaggio gestito in modalità fallback.",
        )


def invia_email_conferma(prenotazione, destinatario: str) -> tuple[bool, str]:
    """Invia l'email di conferma prenotazione tramite smtplib.

    Restituisce (inviata: bool, dettaglio: str).
    Se SMTP_HOST non e' configurato in .env o l'invio fallisce, applica un
    fallback sicuro senza sollevare eccezioni verso l'utente.
    """
    oggetto = (
        f"Conferma prenotazione #{prenotazione.id_prenotazione} - "
        f"Circolo Tennis e Padel Fabbrico"
    )
    corpo = (
        f"Gentile Socio/Giocatore,\n\n"
        f"la tua prenotazione al Circolo Tennis e Padel di Fabbrico (1970) e' confermata.\n\n"
        f"Dettagli:\n"
        f"- Codice prenotazione: #{prenotazione.id_prenotazione}\n"
        f"- Campo: {prenotazione.campo.nome_campo}\n"
        f"- Data: {prenotazione.data.strftime('%d/%m/%Y')}\n"
        f"- Orario: {prenotazione.ora_inizio.strftime('%H:%M')} - "
        f"{prenotazione.ora_fine.strftime('%H:%M')}\n"
        f"- Importo: {float(prenotazione.importo_totale):.2f} EUR\n"
        f"- Stato: {prenotazione.stato_pagamento}\n\n"
        f"Mostra il QR Code disponibile nella pagina della prenotazione all'ingresso.\n\n"
        f"A presto in campo!\nCircolo Tennis e Padel Fabbrico (dal 1970)"
    )

    return _invia_messaggio_smtp(
        destinatario=destinatario,
        oggetto=oggetto,
        corpo=corpo,
        contesto_log=f"prenotazione #{prenotazione.id_prenotazione}",
    )


def invia_email_staff(
    destinatario_email: str,
    destinatario_nome: str,
    mittente_nome: str,
    mittente_email: str,
    oggetto: str,
    messaggio: str,
) -> tuple[bool, str]:
    """Invia un messaggio di contatto diretto a un membro dello Staff Tecnico."""
    corpo = (
        f"Nuovo messaggio dal sito del Circolo Tennis e Padel di Fabbrico (1970).\n\n"
        f"Destinatario: {destinatario_nome}\n"
        f"Mittente: {mittente_nome} <{mittente_email}>\n"
        f"Oggetto: {oggetto}\n\n"
        f"Messaggio:\n{messaggio}\n"
    )
    return _invia_messaggio_smtp(
        destinatario=destinatario_email,
        oggetto=f"[CT Fabbrico - Contatto Staff] {oggetto}",
        corpo=corpo,
        contesto_log=f"contatto staff {destinatario_email} da {mittente_email}",
        reply_to=mittente_email,
    )


def invia_email_promemoria_certificato(cliente) -> tuple[bool, dict]:
    """Invia un promemoria formale dalla Segreteria per il rinnovo del certificato medico."""
    destinatario = cliente.utente.email
    nome = cliente.utente.nome_completo
    scadenza = cliente.certificato_medico_scadenza
    scad_str = scadenza.strftime("%d/%m/%Y") if scadenza else "non presente"

    if scadenza is None:
        stato_testo = "risulta attualmente mancante nei nostri archivi"
        oggetto = "Promemoria caricamento certificato medico - CT Fabbrico 1970"
    elif scadenza < scadenza.today():
        stato_testo = f"risulta scaduto il {scad_str}"
        oggetto = f"Certificato medico scaduto ({scad_str}) - CT Fabbrico 1970"
    else:
        stato_testo = f"e' in scadenza il {scad_str}"
        oggetto = f"Promemoria rinnovo certificato medico (scad. {scad_str}) - CT Fabbrico 1970"

    corpo = (
        f"Gentile {nome},\n\n"
        f"la Segreteria del Circolo Tennis e Padel di Fabbrico (1970) ti informa che "
        f"il tuo certificato medico sportivo {stato_testo}.\n\n"
        f"Per continuare a prenotare i campi e partecipare ai tornei del Circolo senza "
        f"interruzioni, ti invitiamo a caricare il nuovo certificato in formato PDF "
        f"direttamente dalla tua Area Personale sul portale del circolo.\n\n"
        f"Cordiali saluti,\n"
        f"Segreteria Circolo Tennis e Padel di Fabbrico (1970)\n"
        f"Via dello Sport, 5 - Fabbrico (RE)"
    )

    inviata, dettaglio = _invia_messaggio_smtp(
        destinatario=destinatario,
        oggetto=oggetto,
        corpo=corpo,
        contesto_log=f"promemoria certificato cliente #{cliente.id_utente}",
    )
    anteprima = (
        f"Gentile {nome}, la Segreteria del CT Fabbrico ti informa che il tuo "
        f"certificato medico sportivo {stato_testo}. Ti invitiamo a caricare il "
        f"rinnovo in PDF nell'Area Personale."
    )
    return inviata, {
        "destinatario": destinatario,
        "oggetto": oggetto,
        "anteprima": anteprima,
        "dettaglio": dettaglio,
    }


def percorso_certificato(id_cliente: int) -> tuple[str, str]:
    """Restituisce (directory, filename) del certificato PDF per un cliente."""
    cartella = current_app.config["UPLOAD_CERTIFICATI_DIR"]
    os.makedirs(cartella, exist_ok=True)
    return cartella, f"certificato_{int(id_cliente)}.pdf"


def certificato_esiste(id_cliente: int) -> bool:
    """True se il file PDF del certificato medico e' presente in uploads/certificati/."""
    cartella, nome_file = percorso_certificato(id_cliente)
    return os.path.isfile(os.path.join(cartella, nome_file))


def salva_certificato_pdf(file_storage, id_cliente: int) -> tuple[bool, str]:
    """Valida e salva un certificato medico PDF in uploads/certificati/.

    Verifica estensione .pdf e firma binaria '%PDF-' per evitare upload di file camuffati.
    """
    if not file_storage or not file_storage.filename:
        return False, "Seleziona un file PDF da caricare."

    nome_orig = file_storage.filename.strip().lower()
    if not nome_orig.endswith(".pdf"):
        return False, "Formato non valido: sono consentiti esclusivamente file PDF (.pdf)."

    stream = file_storage.stream
    stream.seek(0)
    intestazione = stream.read(5)
    stream.seek(0)
    if intestazione != b"%PDF-":
        return False, "Il file caricato non e' un documento PDF valido."

    cartella, nome_file = percorso_certificato(id_cliente)
    destinazione = os.path.join(cartella, nome_file)
    file_storage.save(destinazione)
    return True, "Certificato medico PDF caricato correttamente."
