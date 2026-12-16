"""
Blueprint 'prenotazioni'.

Rotte:
  GET  /area-personale                      dashboard cliente (saldo, tesseramento, certificato PDF, prenotazioni)
  POST /area-personale/certificato          upload certificato medico PDF in uploads/certificati/
  GET  /certificato/<id_cliente>            download/anteprima PDF protetta (solo proprietario o amministratore)
  GET  /prenotazioni?data=AAAA-MM-GG        tabellone giornaliero dei campi
  POST /prenotazioni/nuova                  crea una partita libera pagata con crediti (+ email SMTP)
  GET  /prenotazioni/<id>                   dettaglio prenotazione con QR Code Base64 ed esito email
  POST /prenotazioni/<id>/invia-email       reinvio email di conferma via smtplib (con fallback sicuro)
  POST /prenotazioni/<id>/annulla           annulla una propria prenotazione futura (+ rimborso)
"""
from datetime import date, datetime, time, timedelta

from flask import (Blueprint, abort, current_app, flash, jsonify, redirect,
                   render_template, request, send_from_directory, session,
                   url_for)
from flask_login import current_user, login_required
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import joinedload, selectinload

from app import booking_rules as regole
from app.extensions import db
from app.models import (Campo, Cliente, Corso, IscrizioneCorso, MovimentoCredito,
                        PartecipantePrenotazione, PartecipazioneTorneo,
                        PrenotazioneCampo, StaffTecnico, Utente)
from app.services import (certificato_esiste, genera_qr_base64,
                          invia_email_conferma, payload_qr_prenotazione,
                          percorso_certificato, salva_certificato_pdf)
from app.utils import ruolo_richiesto

bp = Blueprint("prenotazioni", __name__)

# Codice SQLSTATE di PostgreSQL per "exclusion_violation": e' l'errore generato
# dal vincolo EXCLUDE USING gist quando due prenotazioni si sovrappongono.
PG_EXCLUSION_VIOLATION = "23P01"

GIORNI_IT = ("Lunedì", "Martedì", "Mercoledì", "Giovedì", "Venerdì", "Sabato", "Domenica")
GIORNI_BREVI_IT = ("Lun", "Mar", "Mer", "Gio", "Ven", "Sab", "Dom")
MESI_IT = (
    "", "Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno",
    "Luglio", "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre",
)
MESI_BREVI_IT = (
    "", "Gen", "Feb", "Mar", "Apr", "Mag", "Giu",
    "Lug", "Ago", "Set", "Ott", "Nov", "Dic",
)


# =====================================================================
# AREA PERSONALE & CERTIFICATO MEDICO PDF
# =====================================================================
@bp.route("/area-personale")
@login_required
def area_personale():
    oggi = date.today()
    contesto = {"oggi": oggi, "cliente": None, "mostra_popup_certificato": False}

    if current_user.ruolo == "cliente" and current_user.cliente:
        cliente = current_user.cliente

        prenotazioni = (
            PrenotazioneCampo.query
            .options(
                joinedload(PrenotazioneCampo.campo),
                selectinload(PrenotazioneCampo.partecipanti)
                .joinedload(PartecipantePrenotazione.cliente)
                .joinedload(Cliente.utente),
            )
            .filter_by(id_utente=current_user.id_utente)
            .order_by(PrenotazioneCampo.data.desc(),
                      PrenotazioneCampo.ora_inizio.desc())
            .limit(50)
            .all()
        )

        prossime = sorted(
            (p for p in prenotazioni if p.data >= oggi and not p.annullata),
            key=lambda p: (p.data, p.ora_inizio),
        )
        storico = [p for p in prenotazioni if p.data < oggi or p.annullata]

        adesso = datetime.now()
        annullabili = {
            p.id_prenotazione
            for p in prossime
            if datetime.combine(p.data, p.ora_inizio) > adesso
        }

        iscrizioni_corsi = (
            IscrizioneCorso.query
            .options(
                joinedload(IscrizioneCorso.corso)
                .joinedload(Corso.istruttore)
                .joinedload(StaffTecnico.utente)
            )
            .filter_by(id_cliente=current_user.id_utente)
            .order_by(IscrizioneCorso.data_iscrizione.desc())
            .all()
        )

        inviti = (
            PartecipantePrenotazione.query
            .options(
                joinedload(PartecipantePrenotazione.prenotazione)
                .joinedload(PrenotazioneCampo.campo),
                joinedload(PartecipantePrenotazione.prenotazione)
                .joinedload(PrenotazioneCampo.utente),
            )
            .join(PartecipantePrenotazione.prenotazione)
            .filter(
                PartecipantePrenotazione.id_cliente == current_user.id_utente,
                PrenotazioneCampo.id_utente != current_user.id_utente,
            )
            .order_by(PrenotazioneCampo.data.desc())
            .all()
        )

        miei_tornei = (
            PartecipazioneTorneo.query
            .options(
                joinedload(PartecipazioneTorneo.torneo),
                joinedload(PartecipazioneTorneo.cliente1).joinedload(Cliente.utente),
                joinedload(PartecipazioneTorneo.cliente2).joinedload(Cliente.utente),
            )
            .filter(
                (PartecipazioneTorneo.id_cliente1 == current_user.id_utente)
                | (PartecipazioneTorneo.id_cliente2 == current_user.id_utente)
            )
            .all()
        )

        certificato_valido = cliente.ha_certificato_valido(oggi)
        certificato_in_scadenza = cliente.certificato_in_scadenza(30, oggi)
        movimenti = sorted(cliente.movimenti, key=lambda m: m.data_ora, reverse=True)

        flag_sessione = session.pop("mostra_popup_certificato", False)
        mostra_popup_certificato = bool(cliente.notifica_certificato_pendente or flag_sessione)
        if cliente.notifica_certificato_pendente:
            cliente.notifica_certificato_pendente = False
            try:
                db.session.commit()
            except SQLAlchemyError:
                db.session.rollback()
                current_app.logger.exception("Errore reset flag notifica certificato")

        contesto.update(
            cliente=cliente,
            saldo=cliente.saldo_crediti(),
            tesseramento=cliente.tesseramento_attivo(oggi),
            certificato_valido=certificato_valido,
            certificato_in_scadenza=certificato_in_scadenza,
            certificato_pdf_presente=certificato_esiste(cliente.id_utente),
            mostra_popup_certificato=mostra_popup_certificato,
            prossime=prossime,
            storico=storico,
            annullabili=annullabili,
            iscrizioni_corsi=iscrizioni_corsi,
            inviti=inviti,
            miei_tornei=miei_tornei,
            movimenti=movimenti,
        )

    return render_template("prenotazioni/area_personale.html", **contesto)


@bp.route("/area-personale/certificato", methods=["POST"])
@ruolo_richiesto("cliente")
def carica_certificato():
    cliente = current_user.cliente
    if cliente is None:
        abort(403)

    tipo = request.form.get("tipo_certificato", "").strip()
    scadenza = regole.parse_data(request.form.get("data_scadenza"))
    if scadenza is None:
        flash("Inserisci la data di scadenza del certificato medico.", "danger")
        return redirect(url_for("prenotazioni.area_personale"))
    if scadenza < date.today():
        flash("La data di scadenza del certificato non puo' essere nel passato.", "danger")
        return redirect(url_for("prenotazioni.area_personale"))

    ok, messaggio = salva_certificato_pdf(
        request.files.get("certificato_pdf"), cliente.id_utente
    )
    if not ok:
        flash(messaggio, "danger")
        return redirect(url_for("prenotazioni.area_personale"))

    if tipo in ("agonistico", "non_agonistico"):
        cliente.tipo_certificato = tipo
    cliente.certificato_medico_scadenza = scadenza
    # Nuovo certificato caricato: azzera eventuale promemoria o notifica pendente.
    cliente.certificato_promemoria_inviato_il = None
    cliente.notifica_certificato_pendente = False

    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Errore aggiornamento metadati certificato")
        flash("PDF salvato, ma errore nell'aggiornamento dei dati nel database.", "warning")
        return redirect(url_for("prenotazioni.area_personale"))

    flash(
        f"Certificato medico PDF caricato correttamente ed immediatamente valido fino al {scadenza.strftime('%d/%m/%Y')}.",
        "success",
    )
    return redirect(url_for("prenotazioni.area_personale"))


@bp.route("/certificato/<int:id_cliente>")
@login_required
def visualizza_certificato(id_cliente):
    """Serve il certificato medico PDF SOLO al cliente proprietario o all'amministratore."""
    if current_user.ruolo != "amministratore" and not (
        current_user.ruolo == "cliente" and current_user.id_utente == id_cliente
    ):
        abort(403)

    cliente = db.session.get(Cliente, id_cliente)
    if cliente is None:
        abort(404)

    if not certificato_esiste(id_cliente):
        abort(404)

    cartella, nome_file = percorso_certificato(id_cliente)
    return send_from_directory(
        cartella, nome_file, mimetype="application/pdf", as_attachment=False
    )


# =====================================================================
# TABELLONE GIORNALIERO
# =====================================================================
def _contesto_tabellone(data_sel):
    """Prepara tutti i dati per disegnare il tabellone di un giorno."""
    ora_attuale = datetime.now()
    campi = Campo.query.order_by(Campo.id_campo).all()
    ore_str = regole.ore_slot_str()
    stato_tabellone = regole.get_stato_tabellone(
        data_sel, current_user=current_user, campi=campi
    )

    if data_sel == ora_attuale.date():
        prima_ora_libera = max(regole.ORA_APERTURA, ora_attuale.hour + 1)
    else:
        prima_ora_libera = regole.ORA_APERTURA

    oggi = ora_attuale.date()
    data_estesa = (
        f"{GIORNI_IT[data_sel.weekday()]} {data_sel.day} "
        f"{MESI_IT[data_sel.month]} {data_sel.year}"
    )
    if data_sel == oggi:
        badge_giorno = "Oggi"
    elif data_sel == oggi + timedelta(days=1):
        badge_giorno = "Domani"
    else:
        badge_giorno = None

    giorni_rapidi = []
    for offset in range(7):
        d = oggi + timedelta(days=offset)
        giorni_rapidi.append({
            "iso": d.isoformat(),
            "giorno_breve": GIORNI_BREVI_IT[d.weekday()],
            "numero": d.day,
            "mese_breve": MESI_BREVI_IT[d.month],
            "attivo": d == data_sel,
            "oggi": d == oggi,
        })

    meteo_giorno = regole.ottieni_meteo_fabbrico(data_sel)
    contesto = {
        "data_sel": data_sel,
        "data_estesa": data_estesa,
        "badge_giorno": badge_giorno,
        "giorni_rapidi": giorni_rapidi,
        "tramonto_giorno": meteo_giorno["tramonto"].strftime("%H:%M"),
        "mese_riscaldamento": data_sel.month in regole.MESI_RISCALDAMENTO,
        "campi": campi,
        "ore": regole.ore_slot(),
        "ore_str": ore_str,
        "stato_tabellone": stato_tabellone,
        "prima_ora_libera": prima_ora_libera,
        "puo_prenotare": False,
        "data_prec": data_sel - timedelta(days=1),
        "data_succ": data_sel + timedelta(days=1),
        "oggi": oggi,
        "data_max": oggi + timedelta(days=regole.GIORNI_ANTICIPO_MAX),
        "durata_max": regole.DURATA_MAX_ORE,
        "max_invitati": regole.MAX_INVITATI,
        "extra_luce": regole.EXTRA_LUCE,
        "extra_riscaldamento": regole.EXTRA_RISCALDAMENTO,
    }

    if (
        current_user.is_authenticated
        and current_user.ruolo == "cliente"
        and current_user.cliente
    ):
        cliente = current_user.cliente
        socio = cliente.tesseramento_attivo(data_sel) is not None
        contesto.update(
            puo_prenotare=True,
            socio=socio,
            saldo=cliente.saldo_crediti(),
            certificato_valido=cliente.ha_certificato_valido(data_sel),
            certificato_pdf_presente=certificato_esiste(cliente.id_utente),
            tariffe={
                c.id_campo: float(
                    c.tariffa_oraria_socio if socio else c.tariffa_oraria_non_socio
                )
                for c in campi
            },
        )
    return contesto


def _render_tabellone(data_sel, form=None):
    form = form or {}
    invitati_form = form.getlist("invitati") if hasattr(form, "getlist") else []
    return render_template(
        "prenotazioni/tabellone.html",
        form=form,
        invitati_form=invitati_form,
        **_contesto_tabellone(data_sel),
    )


@bp.route("/prenotazioni")
def tabellone():
    oggi = date.today()
    data_sel = regole.parse_data(request.args.get("data")) or oggi
    data_sel = max(oggi, min(data_sel, oggi + timedelta(days=regole.GIORNI_ANTICIPO_MAX)))
    return _render_tabellone(data_sel)


@bp.route("/prenotazioni/anteprima")
def anteprima_servizi():
    """Endpoint JSON di sola lettura per calcolare servizi automatici e preventivo."""
    oggi = date.today()
    data_sel = regole.parse_data(request.args.get("data")) or oggi
    try:
        id_campo = int(request.args.get("id_campo", ""))
    except ValueError:
        return jsonify({"errore": "Parametri non validi"}), 400

    t_inizio = regole.parse_ora_inizio(request.args.get("ora_inizio", ""))
    durata = regole.parse_durata(request.args.get("durata", "1"))
    campo = db.session.get(Campo, id_campo)
    if campo is None or t_inizio is None or durata is None or not regole.fascia_valida(t_inizio, durata):
        return jsonify({"errore": "Campo o fascia oraria non validi"}), 400

    t_fine = regole.calcola_ora_fine(t_inizio, durata)
    disponibile, motivo_non_disp, stato_slot = regole.verifica_disponibilita_slot(
        campo, data_sel, t_inizio, t_fine
    )
    socio = False
    if (
        current_user.is_authenticated
        and current_user.ruolo == "cliente"
        and current_user.cliente
    ):
        socio = current_user.cliente.tesseramento_attivo(data_sel) is not None

    tariffa = campo.tariffa_oraria_socio if socio else campo.tariffa_oraria_non_socio
    servizi = regole.calcola_servizi_campo(campo, data_sel, t_inizio, t_fine)
    totale = regole.calcola_importo_con_servizi(
        tariffa, durata, servizi, campo=campo, socio=socio
    )

    return jsonify({
        "campo_nome": campo.nome_campo,
        "disponibile": disponibile,
        "stato_slot": stato_slot,
        "motivo_non_disponibile": motivo_non_disp,
        "campo_coperto": servizi["campo_coperto"],
        "illuminazione": servizi["illuminazione"],
        "illuminazione_inclusa": servizi["illuminazione_inclusa"],
        "illuminazione_motivo": servizi["illuminazione_motivo"],
        "riscaldamento": servizi["riscaldamento"],
        "riscaldamento_motivo": servizi["riscaldamento_motivo"],
        "tramonto": servizi["tramonto"],
        "fonte_meteo": servizi["fonte_meteo"],
        "tariffa_oraria": float(tariffa),
        "costo_luce": float(servizi["costo_luce"]),
        "costo_riscaldamento": float(servizi["costo_riscaldamento"]),
        "importo_totale": float(totale),
    })


# =====================================================================
# NUOVA PRENOTAZIONE (partita libera, pagata con crediti)
# =====================================================================
@bp.route("/prenotazioni/nuova", methods=["POST"])
@ruolo_richiesto("cliente")
def nuova():
    cliente = current_user.cliente
    if cliente is None:
        abort(403)

    f = request.form
    oggi = date.today()
    data_sel = regole.parse_data(f.get("data"))
    if data_sel is None:
        flash("Data non valida.", "danger")
        return redirect(url_for("prenotazioni.tabellone"))

    errori = []
    try:
        id_campo = int(f.get("id_campo", ""))
    except ValueError:
        return _errore("Dati della prenotazione non validi.", data_sel, f)

    t_inizio = regole.parse_ora_inizio(f.get("ora_inizio", ""))
    durata = regole.parse_durata(f.get("durata", ""))
    if t_inizio is None or durata is None:
        return _errore("Orario o durata della prenotazione non validi.", data_sel, f)

    campo = db.session.get(Campo, id_campo)
    if campo is None:
        errori.append("Campo inesistente.")
    elif not campo.prenotabile:
        errori.append(f"{campo.nome_campo} non e' prenotabile (in manutenzione).")

    if not regole.fascia_valida(t_inizio, durata):
        errori.append(
            f"Fascia oraria non valida: si prenota dalle {regole.ORA_APERTURA}:00 "
            f"alle {regole.ORA_CHIUSURA}:00 (durata 1-{regole.DURATA_MAX_ORE} ore)."
        )
        t_fine = None
    else:
        t_fine = regole.calcola_ora_fine(t_inizio, durata)
        if datetime.combine(data_sel, t_inizio) <= datetime.now():
            errori.append("Non puoi prenotare una fascia oraria gia' iniziata o passata.")
        elif campo is not None and campo.prenotabile:
            disponibile, motivo_non_disp, _ = regole.verifica_disponibilita_slot(
                campo, data_sel, t_inizio, t_fine
            )
            if not disponibile:
                errori.append(motivo_non_disp)
    if data_sel > oggi + timedelta(days=regole.GIORNI_ANTICIPO_MAX):
        errori.append(f"Puoi prenotare al massimo {regole.GIORNI_ANTICIPO_MAX} giorni in anticipo.")

    if not cliente.ha_certificato_valido(data_sel):
        if not certificato_esiste(cliente.id_utente):
            errori.append(
                "Prenotazione bloccata: non hai ancora caricato il certificato medico PDF. "
                "Caricalo dalla tua Area Personale prima di prenotare."
            )
        else:
            errori.append(
                f"Prenotazione bloccata: il tuo certificato medico manca o sarà scaduto il {data_sel.strftime('%d/%m/%Y')}. "
                "Aggiornalo dalla tua Area Personale."
            )

    emails = []
    for e in f.getlist("invitati"):
        e = e.strip().lower()
        if e and e not in emails:
            emails.append(e)
    invitati = []
    if len(emails) > regole.MAX_INVITATI:
        errori.append(f"Puoi invitare al massimo {regole.MAX_INVITATI} giocatori.")
    elif emails:
        trovati = (
            Cliente.query.join(Cliente.utente)
            .filter(func.lower(Utente.email).in_(emails))
            .all()
        )
        email_trovate = {c.utente.email.lower() for c in trovati}
        for e in emails:
            if e not in email_trovate:
                errori.append(f"Nessun cliente registrato con email {e}.")
        if current_user.email.lower() in emails:
            errori.append("Non puoi invitare te stesso.")
        for invitato in trovati:
            if not invitato.ha_certificato_valido(data_sel):
                motivo = (
                    "non ha ancora caricato il certificato medico PDF"
                    if not certificato_esiste(invitato.id_utente)
                    else f"ha il certificato medico scaduto alla data del {data_sel.strftime('%d/%m/%Y')}"
                )
                errori.append(
                    f"Prenotazione bloccata: il giocatore invitato {invitato.utente.nome_completo} "
                    f"({invitato.utente.email}) {motivo}."
                )
        invitati = trovati

    if errori:
        return _errore(errori, data_sel, f)

    socio = cliente.tesseramento_attivo(data_sel) is not None
    tariffa = campo.tariffa_oraria_socio if socio else campo.tariffa_oraria_non_socio
    servizi = regole.calcola_servizi_campo(campo, data_sel, t_inizio, t_fine)
    luce = servizi["illuminazione"]
    riscaldamento = servizi["riscaldamento"]
    importo = regole.calcola_importo_con_servizi(
        tariffa, durata, servizi, campo=campo, socio=socio
    )

    try:
        ids_da_bloccare = sorted({cliente.id_utente, *(i.id_utente for i in invitati)})
        db.session.execute(
            select(Cliente.id_utente)
            .where(Cliente.id_utente.in_(ids_da_bloccare))
            .with_for_update()
        )
        db.session.expire(cliente)
        for inv in invitati:
            db.session.expire(inv)

        if not cliente.ha_certificato_valido(data_sel):
            db.session.rollback()
            return _errore(
                f"Prenotazione bloccata: il tuo certificato medico non risulta valido per il {data_sel.strftime('%d/%m/%Y')}.",
                data_sel,
                f,
            )
        for inv in invitati:
            if not inv.ha_certificato_valido(data_sel):
                db.session.rollback()
                return _errore(
                    f"Prenotazione bloccata: {inv.utente.nome_completo} ({inv.utente.email}) non ha un certificato medico valido.",
                    data_sel,
                    f,
                )

        disponibile_tx, motivo_tx, _ = regole.verifica_disponibilita_slot(
            campo, data_sel, t_inizio, t_fine
        )
        if not disponibile_tx:
            db.session.rollback()
            return _errore(motivo_tx, data_sel, f)

        saldo = cliente.saldo_crediti()
        if saldo < importo:
            db.session.rollback()
            return _errore(
                f"Credito insufficiente: servono {importo:.2f} €, "
                f"il tuo saldo e' {saldo:.2f} €.",
                data_sel,
                f,
            )

        prenotazione = PrenotazioneCampo(
            data=data_sel,
            ora_inizio=t_inizio,
            ora_fine=t_fine,
            tipo_prenotazione="partita_libera",
            id_utente=current_user.id_utente,
            id_campo=campo.id_campo,
            importo_totale=importo,
            stato_pagamento="pagato",
            extra_luce=luce,
            extra_riscaldamento=riscaldamento,
            metodo_pagamento="crediti",
        )
        db.session.add(prenotazione)
        db.session.flush()

        db.session.add(
            MovimentoCredito(
                id_cliente=cliente.id_utente,
                importo=-importo,
                causale=(
                    f"Prenotazione {campo.nome_campo} del {data_sel.strftime('%d/%m/%Y')} "
                    f"ore {t_inizio.strftime('%H:%M')}–{t_fine.strftime('%H:%M')}"
                ),
                id_prenotazione=prenotazione.id_prenotazione,
            )
        )

        n = 1 + len(invitati)
        quota_organizzatore, quota_altro = regole.dividi_quota(importo, n)
        db.session.add(
            PartecipantePrenotazione(
                id_prenotazione=prenotazione.id_prenotazione,
                id_cliente=cliente.id_utente,
                stato_invito="accettato",
                quota_individuale=quota_organizzatore,
                pagato=True,
            )
        )
        for invitato in invitati:
            db.session.add(
                PartecipantePrenotazione(
                    id_prenotazione=prenotazione.id_prenotazione,
                    id_cliente=invitato.id_utente,
                    stato_invito="in_attesa",
                    quota_individuale=quota_altro,
                    pagato=False,
                )
            )

        db.session.commit()

    except IntegrityError as errore:
        db.session.rollback()
        if getattr(errore.orig, "pgcode", None) == PG_EXCLUSION_VIOLATION:
            return _errore(
                "Spiacenti, questa fascia oraria e' appena stata prenotata da "
                "qualcun altro. Scegline un'altra.",
                data_sel,
                f,
            )
        current_app.logger.exception("Errore di integrita' nella prenotazione")
        return _errore("Impossibile salvare la prenotazione (dati non validi).", data_sel, f)
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Errore database nella prenotazione")
        return _errore("Errore del database: riprova tra poco.", data_sel, f)

    inviata, dettaglio_email = invia_email_conferma(prenotazione, current_user.email)
    session[f"email_esito_{prenotazione.id_prenotazione}"] = {
        "inviata": inviata,
        "dettaglio": dettaglio_email,
    }

    flash(
        f"Prenotazione #{prenotazione.id_prenotazione} confermata! "
        f"Addebitati {importo:.2f} € dai tuoi crediti.",
        "success",
    )
    return redirect(
        url_for("prenotazioni.dettaglio", id_prenotazione=prenotazione.id_prenotazione)
    )


def _errore(messaggi, data_sel, form):
    """Mostra uno o piu' errori e ridisegna il tabellone mantenendo i valori del form."""
    if isinstance(messaggi, str):
        messaggi = [messaggi]
    for m in messaggi:
        flash(m, "danger")
    return _render_tabellone(data_sel, form)


# =====================================================================
# DETTAGLIO PRENOTAZIONE CON QR CODE BASE64 & CONFERMA EMAIL SMTP
# =====================================================================
def _utente_puo_vedere_prenotazione(prenotazione) -> bool:
    if current_user.ruolo in ("amministratore", "staff_tecnico"):
        return True
    if prenotazione.id_utente == current_user.id_utente:
        return True
    return any(p.id_cliente == current_user.id_utente for p in prenotazione.partecipanti)


@bp.route("/prenotazioni/<int:id_prenotazione>")
@login_required
def dettaglio(id_prenotazione):
    prenotazione = (
        PrenotazioneCampo.query
        .options(
            joinedload(PrenotazioneCampo.campo),
            joinedload(PrenotazioneCampo.utente),
            joinedload(PrenotazioneCampo.corso),
            joinedload(PrenotazioneCampo.maestro),
            selectinload(PrenotazioneCampo.partecipanti)
            .joinedload(PartecipantePrenotazione.cliente)
            .joinedload(Cliente.utente),
        )
        .filter_by(id_prenotazione=id_prenotazione)
        .first()
    )
    if prenotazione is None:
        abort(404)
    if not _utente_puo_vedere_prenotazione(prenotazione):
        abort(403)

    payload_qr = payload_qr_prenotazione(prenotazione)
    qr_base64 = genera_qr_base64(payload_qr)

    esito_email = session.pop(f"email_esito_{id_prenotazione}", None)
    if esito_email is None:
        smtp_attivo = bool(current_app.config.get("SMTP_HOST"))
        esito_email = {
            "inviata": smtp_attivo,
            "dettaglio": (
                f"Conferma email attiva tramite SMTP verso {prenotazione.utente.email}."
                if smtp_attivo
                else f"Modalita' fallback locale attiva (SMTP non configurato in .env): "
                     f"conferma associata a {prenotazione.utente.email}."
            ),
        }

    annullabile = (
        prenotazione.id_utente == current_user.id_utente
        and not prenotazione.annullata
        and datetime.combine(prenotazione.data, prenotazione.ora_inizio) > datetime.now()
    )

    return render_template(
        "prenotazioni/dettaglio.html",
        prenotazione=prenotazione,
        qr_base64=qr_base64,
        payload_qr=payload_qr,
        esito_email=esito_email,
        annullabile=annullabile,
    )


@bp.route("/prenotazioni/<int:id_prenotazione>/invia-email", methods=["POST"])
@login_required
def reinvia_email(id_prenotazione):
    prenotazione = (
        PrenotazioneCampo.query
        .options(joinedload(PrenotazioneCampo.campo), joinedload(PrenotazioneCampo.utente))
        .filter_by(id_prenotazione=id_prenotazione)
        .first()
    )
    if prenotazione is None:
        abort(404)
    if not _utente_puo_vedere_prenotazione(prenotazione):
        abort(403)

    inviata, dettaglio_email = invia_email_conferma(
        prenotazione, prenotazione.utente.email
    )
    session[f"email_esito_{id_prenotazione}"] = {
        "inviata": inviata,
        "dettaglio": dettaglio_email,
    }
    flash(dettaglio_email, "success" if inviata else "info")
    return redirect(url_for("prenotazioni.dettaglio", id_prenotazione=id_prenotazione))


# =====================================================================
# ANNULLAMENTO (UPDATE di stato, non DELETE) + RIMBORSO
# =====================================================================
@bp.route("/prenotazioni/<int:id_prenotazione>/annulla", methods=["POST"])
@ruolo_richiesto("cliente")
def annulla(id_prenotazione):
    cliente = current_user.cliente
    if cliente is None:
        abort(403)

    try:
        db.session.execute(
            select(Cliente.id_utente)
            .where(Cliente.id_utente == cliente.id_utente)
            .with_for_update()
        )
        prenotazione = db.session.execute(
            select(PrenotazioneCampo)
            .where(
                PrenotazioneCampo.id_prenotazione == id_prenotazione,
                PrenotazioneCampo.id_utente == current_user.id_utente,
            )
            .with_for_update()
        ).scalar_one_or_none()

        if prenotazione is None:
            db.session.rollback()
            abort(404)

        if prenotazione.annullata:
            db.session.rollback()
            flash("Questa prenotazione risulta gia' annullata.", "info")
            return redirect(url_for("prenotazioni.area_personale"))

        if datetime.combine(prenotazione.data, prenotazione.ora_inizio) <= datetime.now():
            db.session.rollback()
            flash("Non puoi annullare una prenotazione gia' iniziata o passata.", "danger")
            return redirect(url_for("prenotazioni.area_personale"))

        da_rimborsare = (
            prenotazione.stato_pagamento == "pagato"
            and prenotazione.metodo_pagamento == "crediti"
        )

        prenotazione.stato_pagamento = "annullato"
        if da_rimborsare:
            db.session.add(
                MovimentoCredito(
                    id_cliente=cliente.id_utente,
                    importo=prenotazione.importo_totale,
                    causale=(
                        f"Rimborso prenotazione del "
                        f"{prenotazione.data.strftime('%d/%m/%Y')} "
                        f"ore {prenotazione.ora_inizio.strftime('%H:%M')}"
                    ),
                    id_prenotazione=prenotazione.id_prenotazione,
                )
            )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Errore durante l'annullamento")
        flash("Errore del database: la prenotazione non e' stata annullata.", "danger")
        return redirect(url_for("prenotazioni.area_personale"))

    if da_rimborsare:
        flash(
            "Prenotazione annullata: l'importo e' stato riaccreditato sul tuo conto crediti.",
            "success",
        )
    else:
        flash("Prenotazione annullata.", "success")
    return redirect(url_for("prenotazioni.area_personale"))
