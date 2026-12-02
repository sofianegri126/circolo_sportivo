"""
Blueprint 'admin': pannello amministrativo per segreteria e direzione.
"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import joinedload, selectinload

from app import booking_rules as regole
from app.extensions import db
from app.models import (Campo, Cliente, Corso, IscrizioneCorso, MovimentoCredito,
                        News, PartecipazioneTorneo, PartitaTorneo,
                        PrenotazioneCampo, StaffTecnico, Tesseramento, Torneo)
from app.services import certificato_esiste, salva_certificato_pdf
from app.utils import ruolo_richiesto

bp = Blueprint("admin", __name__, url_prefix="/admin")


def _categorie_cliente(cliente, tesseramento, oggi):
    """Restituisce le categorie/livelli associati al cliente ('principiante', 'agonista', 'under')."""
    eta = None
    if cliente.data_nascita is not None:
        eta = (
            oggi.year
            - cliente.data_nascita.year
            - ((oggi.month, oggi.day) < (cliente.data_nascita.month, cliente.data_nascita.day))
        )

    livelli_corsi = [
        ((isc.corso.livello or "").lower(), (isc.corso.titolo or "").lower())
        for isc in cliente.iscrizioni
        if isc.corso is not None
    ]
    ha_corso_under = any(liv == "under" or "under" in tit for liv, tit in livelli_corsi)
    ha_corso_principiante = any("principiant" in liv or "principiant" in tit for liv, tit in livelli_corsi)

    is_agonista = (
        cliente.tipo_certificato == "agonistico"
        or (tesseramento is not None and tesseramento.tipologia == "socio_agonista")
    )
    is_under = (eta is not None and eta < 18) or ha_corso_under
    is_principiante = (not is_agonista and not is_under) or ha_corso_principiante

    categorie = []
    if is_principiante:
        categorie.append("principiante")
    if is_agonista:
        categorie.append("agonista")
    if is_under:
        categorie.append("under")
    return categorie or ["principiante"]


@bp.route("/")
@bp.route("")
@ruolo_richiesto("amministratore")
def dashboard():
    oggi = date.today()
    campi = Campo.query.order_by(Campo.id_campo).all()
    clienti = (
        Cliente.query
        .options(
            joinedload(Cliente.utente),
            selectinload(Cliente.tesseramenti),
            selectinload(Cliente.iscrizioni).joinedload(IscrizioneCorso.corso),
        )
        .order_by(Cliente.id_utente.desc())
        .all()
    )

    saldi = {c.id_utente: c.saldo_crediti() for c in clienti}
    tesseramenti_attivi = {c.id_utente: c.tesseramento_attivo(oggi) for c in clienti}
    certificati_validi = {c.id_utente: c.ha_certificato_valido(oggi) for c in clienti}
    certificati_pdf = {c.id_utente: certificato_esiste(c.id_utente) for c in clienti}
    giorni_scadenza = {c.id_utente: c.giorni_alla_scadenza_certificato(oggi) for c in clienti}
    certificati_in_scadenza = {
        c.id_utente: (
            c.certificato_medico_scadenza is not None
            and 0 <= (c.certificato_medico_scadenza - oggi).days <= 30
        )
        for c in clienti
    }
    categorie_cliente = {
        c.id_utente: _categorie_cliente(c, tesseramenti_attivi[c.id_utente], oggi)
        for c in clienti
    }

    count_in_scadenza_30gg = sum(1 for c in clienti if certificati_in_scadenza[c.id_utente])
    count_scaduti_o_mancanti = sum(1 for c in clienti if not certificati_validi[c.id_utente])
    count_da_notificare_30gg = sum(
        1
        for c in clienti
        if certificati_in_scadenza[c.id_utente] and not c.notifica_certificato_pendente
    )

    filtro_certificato = request.args.get("filtro_certificato", "tutti").strip()
    if filtro_certificato == "in_scadenza":
        clienti_cert = [c for c in clienti if certificati_in_scadenza[c.id_utente]]
    elif filtro_certificato == "non_validi":
        clienti_cert = [c for c in clienti if not certificati_validi[c.id_utente]]
    else:
        filtro_certificato = "tutti"
        clienti_cert = clienti

    conteggi_categorie = {
        "principiante": sum(1 for c in clienti_cert if "principiante" in categorie_cliente[c.id_utente]),
        "agonista": sum(1 for c in clienti_cert if "agonista" in categorie_cliente[c.id_utente]),
        "under": sum(1 for c in clienti_cert if "under" in categorie_cliente[c.id_utente]),
    }

    filtro_livello = request.args.get("filtro_livello", "tutti").strip().lower()
    if filtro_livello in {"principiante", "agonista", "under"}:
        clienti_visibili = [c for c in clienti_cert if filtro_livello in categorie_cliente[c.id_utente]]
    else:
        filtro_livello = "tutti"
        clienti_visibili = clienti_cert

    prenotazioni = (
        PrenotazioneCampo.query
        .options(
            joinedload(PrenotazioneCampo.campo),
            joinedload(PrenotazioneCampo.utente),
        )
        .order_by(PrenotazioneCampo.data.desc(), PrenotazioneCampo.ora_inizio.desc())
        .limit(30)
        .all()
    )

    partite = (
        PartitaTorneo.query
        .options(
            joinedload(PartitaTorneo.torneo),
            joinedload(PartitaTorneo.campo),
            joinedload(PartitaTorneo.partecipazione_1)
            .joinedload(PartecipazioneTorneo.cliente1)
            .joinedload(Cliente.utente),
            joinedload(PartitaTorneo.partecipazione_2)
            .joinedload(PartecipazioneTorneo.cliente1)
            .joinedload(Cliente.utente),
        )
        .order_by(PartitaTorneo.id_partita.desc())
        .all()
    )

    statistiche = {
        "campi_attivi": sum(1 for c in campi if c.prenotabile),
        "clienti_totali": len(clienti),
        "corsi_totali": Corso.query.count(),
        "tornei_totali": Torneo.query.count(),
        "prenotazioni_attive": PrenotazioneCampo.query.filter(
            PrenotazioneCampo.stato_pagamento != "annullato"
        ).count(),
    }

    news_recenti = News.query.order_by(News.data_pubblicazione.desc()).limit(5).all()

    return render_template(
        "admin/dashboard.html",
        oggi=oggi,
        campi=campi,
        clienti=clienti_visibili,
        saldi=saldi,
        tesseramenti_attivi=tesseramenti_attivi,
        certificati_validi=certificati_validi,
        certificati_pdf=certificati_pdf,
        giorni_scadenza=giorni_scadenza,
        certificati_in_scadenza=certificati_in_scadenza,
        categorie_cliente=categorie_cliente,
        conteggi_categorie=conteggi_categorie,
        totale_filtrati_cert=len(clienti_cert),
        filtro_certificato=filtro_certificato,
        filtro_livello=filtro_livello,
        count_in_scadenza_30gg=count_in_scadenza_30gg,
        count_scaduti_o_mancanti=count_scaduti_o_mancanti,
        count_da_sollecitare_30gg=count_da_notificare_30gg,
        count_da_notificare_30gg=count_da_notificare_30gg,
        prenotazioni=prenotazioni,
        partite=partite,
        statistiche=statistiche,
        news_recenti=news_recenti,
    )


@bp.route("/campi/<int:id_campo>/stato", methods=["POST"])
@ruolo_richiesto("amministratore")
def toggle_stato_campo(id_campo):
    campo = db.session.get(Campo, id_campo)
    if campo is None:
        abort(404)

    campo.stato = "in_manutenzione" if campo.stato == "disponibile" else "disponibile"
    try:
        db.session.commit()
        flash(f"Stato di '{campo.nome_campo}' aggiornato a: {campo.stato}.", "success")
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Errore aggiornamento stato campo")
        flash("Errore durante l'aggiornamento del campo.", "danger")
    return redirect(url_for("admin.dashboard"))


@bp.route("/clienti/<int:id_cliente>")
@ruolo_richiesto("amministratore")
def profilo_cliente(id_cliente):
    """Scheda dettagliata del socio/cliente accessibile alla sola amministrazione."""
    cliente = (
        Cliente.query
        .options(
            joinedload(Cliente.utente),
            selectinload(Cliente.tesseramenti),
            selectinload(Cliente.movimenti),
        )
        .filter_by(id_utente=id_cliente)
        .first()
    )
    if cliente is None:
        abort(404)

    oggi = date.today()
    iscrizioni_corsi = (
        IscrizioneCorso.query
        .options(
            joinedload(IscrizioneCorso.corso)
            .joinedload(Corso.istruttore)
            .joinedload(StaffTecnico.utente)
        )
        .filter_by(id_cliente=id_cliente)
        .order_by(IscrizioneCorso.data_iscrizione.desc())
        .all()
    )
    tornei = (
        PartecipazioneTorneo.query
        .options(
            joinedload(PartecipazioneTorneo.torneo),
            joinedload(PartecipazioneTorneo.cliente1).joinedload(Cliente.utente),
            joinedload(PartecipazioneTorneo.cliente2).joinedload(Cliente.utente),
        )
        .filter(
            (PartecipazioneTorneo.id_cliente1 == id_cliente)
            | (PartecipazioneTorneo.id_cliente2 == id_cliente)
        )
        .all()
    )
    prenotazioni = (
        PrenotazioneCampo.query
        .options(joinedload(PrenotazioneCampo.campo))
        .filter_by(id_utente=id_cliente)
        .order_by(PrenotazioneCampo.data.desc(), PrenotazioneCampo.ora_inizio.desc())
        .limit(20)
        .all()
    )
    movimenti = sorted(cliente.movimenti, key=lambda m: m.data_ora, reverse=True)[:15]

    return render_template(
        "admin/profilo_cliente.html",
        oggi=oggi,
        cliente=cliente,
        saldo=cliente.saldo_crediti(),
        tesseramento=cliente.tesseramento_attivo(oggi),
        certificato_valido=cliente.ha_certificato_valido(oggi),
        certificato_in_scadenza=cliente.certificato_in_scadenza(30, oggi),
        certificato_pdf_presente=certificato_esiste(id_cliente),
        iscrizioni_corsi=iscrizioni_corsi,
        tornei=tornei,
        prenotazioni=prenotazioni,
        movimenti=movimenti,
    )


def _redirect_admin_cliente(id_cliente: int):
    if request.form.get("redirect_to") == "profilo":
        return redirect(url_for("admin.profilo_cliente", id_cliente=id_cliente))
    return redirect(url_for("admin.dashboard"))


@bp.route("/clienti/<int:id_cliente>/crediti", methods=["POST"])
@ruolo_richiesto("amministratore")
def ricarica_crediti(id_cliente):
    cliente = db.session.get(Cliente, id_cliente)
    if cliente is None:
        abort(404)

    try:
        importo = Decimal(request.form.get("importo", "").replace(",", "."))
    except (InvalidOperation, ValueError):
        flash("Importo non valido.", "danger")
        return _redirect_admin_cliente(id_cliente)

    if importo <= 0 or importo > Decimal("1000"):
        flash("L'importo di ricarica deve essere compreso tra 0,01 € e 1000,00 €.", "danger")
        return _redirect_admin_cliente(id_cliente)

    causale = request.form.get("causale", "").strip() or "Ricarica crediti in segreteria"
    try:
        db.session.add(
            MovimentoCredito(
                id_cliente=id_cliente,
                importo=importo,
                causale=causale,
            )
        )
        db.session.commit()
        flash(f"Accreditati {importo:.2f} € a {cliente.utente.nome_completo}.", "success")
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Errore ricarica crediti")
        flash("Errore durante la ricarica crediti.", "danger")
    return _redirect_admin_cliente(id_cliente)


@bp.route("/clienti/<int:id_cliente>/certificato", methods=["POST"])
@ruolo_richiesto("amministratore")
def aggiorna_certificato(id_cliente):
    cliente = db.session.get(Cliente, id_cliente)
    if cliente is None:
        abort(404)

    scadenza = regole.parse_data(request.form.get("scadenza"))
    tipo = request.form.get("tipo_certificato", "").strip()

    aggiornato = False
    if tipo in ("agonistico", "non_agonistico"):
        cliente.tipo_certificato = tipo
        aggiornato = True
    if scadenza is not None:
        cliente.certificato_medico_scadenza = scadenza
        aggiornato = True

    pdf = request.files.get("certificato_pdf")
    if pdf and pdf.filename:
        ok, msg = salva_certificato_pdf(pdf, id_cliente)
        if not ok:
            flash(msg, "danger")
            return _redirect_admin_cliente(id_cliente)
        aggiornato = True

    if aggiornato and scadenza is not None:
        cliente.certificato_promemoria_inviato_il = None
        cliente.notifica_certificato_pendente = False

    try:
        db.session.commit()
        flash(f"Certificato di {cliente.utente.nome_completo} aggiornato.", "success")
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Errore aggiornamento certificato admin")
        flash("Errore durante l'aggiornamento del certificato.", "danger")
    return _redirect_admin_cliente(id_cliente)


def _filtro_redirect(id_cliente: int | None = None):
    if id_cliente is not None and request.form.get("redirect_to") == "profilo":
        return url_for("admin.profilo_cliente", id_cliente=id_cliente)
    filtro = request.form.get("filtro_certificato", "tutti").strip()
    if filtro not in ("tutti", "in_scadenza", "non_validi"):
        filtro = "tutti"
    return url_for("admin.dashboard", filtro_certificato=filtro) + "#sezione-certificati"


@bp.route("/clienti/<int:id_cliente>/notifica-certificato", methods=["POST"])
@ruolo_richiesto("amministratore")
def manda_notifica_certificato(id_cliente):
    cliente = (
        Cliente.query
        .options(joinedload(Cliente.utente))
        .filter_by(id_utente=id_cliente)
        .first()
    )
    if cliente is None:
        abort(404)

    cliente.notifica_certificato_pendente = True
    cliente.notifica_certificato_inviata_il = datetime.now()
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Errore salvataggio notifica certificato")
        flash("Errore nel salvataggio della notifica nel database.", "danger")
        return redirect(_filtro_redirect(id_cliente))

    flash(
        f"Notifica di rinnovo certificato inviata a {cliente.utente.nome_completo}. "
        f"Verrà visualizzata al suo prossimo accesso.",
        "success",
    )
    return redirect(_filtro_redirect(id_cliente))


@bp.route("/clienti/notifica-certificati-scadenza", methods=["POST"])
@ruolo_richiesto("amministratore")
def manda_notifica_certificati_scadenza():
    oggi = date.today()
    adesso = datetime.now()
    clienti = (
        Cliente.query
        .options(joinedload(Cliente.utente))
        .order_by(Cliente.id_utente.desc())
        .all()
    )
    da_notificare = [
        c for c in clienti
        if c.certificato_medico_scadenza is not None
        and 0 <= (c.certificato_medico_scadenza - oggi).days <= 30
        and not c.notifica_certificato_pendente
    ]
    if not da_notificare:
        flash("Nessun socio con certificato in scadenza entro 30 giorni da notificare.", "info")
        return redirect(_filtro_redirect())

    destinatari = []
    for c in da_notificare:
        c.notifica_certificato_pendente = True
        c.notifica_certificato_inviata_il = adesso
        destinatari.append(c.utente.nome_completo)

    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Errore invio massivo notifiche certificati")
        flash("Errore nel salvataggio delle notifiche nel database.", "danger")
        return redirect(_filtro_redirect())

    flash(
        f"Inviate {len(destinatari)} notifiche in-app (certificati in scadenza entro 30 gg): "
        f"{', '.join(destinatari)}. Verranno visualizzate al prossimo accesso.",
        "success",
    )
    return redirect(_filtro_redirect())


@bp.route("/partite/<int:id_partita>/risultato", methods=["POST"])
@ruolo_richiesto("amministratore")
def aggiorna_partita(id_partita):
    partita = db.session.get(PartitaTorneo, id_partita)
    if partita is None:
        abort(404)

    risultato = request.form.get("risultato", "").strip() or None
    stato = request.form.get("stato_match", "programmata")
    if stato not in ("programmata", "in_corso", "conclusa"):
        flash("Stato match non valido.", "danger")
        return redirect(url_for("admin.dashboard"))

    vincitore_raw = request.form.get("id_vincitore", "").strip()
    id_vincitore = None
    if vincitore_raw:
        try:
            id_vincitore = int(vincitore_raw)
        except ValueError:
            flash("Vincitore non valido.", "danger")
            return redirect(url_for("admin.dashboard"))
        if id_vincitore not in (partita.id_partecipazione_1, partita.id_partecipazione_2):
            flash("Il vincitore deve essere uno dei due partecipanti del match.", "danger")
            return redirect(url_for("admin.dashboard"))

    partita.risultato = risultato
    partita.stato_match = stato
    partita.id_vincitore = id_vincitore

    try:
        db.session.commit()
        flash("Risultato della partita di torneo aggiornato.", "success")
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Errore aggiornamento partita torneo")
        flash("Errore durante l'aggiornamento della partita.", "danger")
    return redirect(url_for("admin.dashboard"))


@bp.route("/news/nuova", methods=["POST"])
@ruolo_richiesto("amministratore")
def nuova_news():
    if current_user.amministratore is None:
        abort(403)

    titolo = request.form.get("titolo", "").strip()
    sottotitolo = request.form.get("sottotitolo", "").strip() or None
    contenuto = request.form.get("contenuto", "").strip() or None
    categoria = request.form.get("categoria", "news")
    if categoria not in ("news", "torneo_sociale", "open_day", "altro"):
        categoria = "news"
    if not titolo:
        flash("Il titolo della news e' obbligatorio.", "danger")
        return redirect(url_for("admin.dashboard"))

    try:
        db.session.add(
            News(
                titolo=titolo,
                sottotitolo=sottotitolo,
                contenuto=contenuto,
                categoria=categoria,
                id_amministratore=current_user.id_utente,
            )
        )
        db.session.commit()
        flash("News pubblicata con successo!", "success")
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Errore pubblicazione news")
        flash("Errore durante la pubblicazione della news.", "danger")
    return redirect(url_for("admin.dashboard"))
