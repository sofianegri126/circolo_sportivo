"""
Blueprint 'staff': agenda giornaliera/settimanale dei maestri e pianificazione lezioni.
"""
from datetime import date, time

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import joinedload, selectinload

from app import booking_rules as regole
from app.extensions import db
from app.models import Campo, Cliente, Corso, IscrizioneCorso, PrenotazioneCampo, StaffTecnico
from app.utils import ruolo_richiesto

bp = Blueprint("staff", __name__, url_prefix="/staff")

PG_EXCLUSION_VIOLATION = "23P01"


@bp.route("/agenda")
@ruolo_richiesto("staff_tecnico", "amministratore")
def agenda():
    oggi = date.today()
    is_admin = current_user.ruolo == "amministratore"

    query_lezioni = (
        PrenotazioneCampo.query
        .options(
            joinedload(PrenotazioneCampo.campo),
            joinedload(PrenotazioneCampo.corso),
            joinedload(PrenotazioneCampo.maestro).joinedload(StaffTecnico.utente),
            joinedload(PrenotazioneCampo.utente),
        )
        .filter(
            PrenotazioneCampo.tipo_prenotazione == "lezione",
            PrenotazioneCampo.stato_pagamento != "annullato",
        )
    )
    if not is_admin:
        query_lezioni = query_lezioni.filter(
            PrenotazioneCampo.id_maestro == current_user.id_utente
        )
    lezioni = (
        query_lezioni
        .order_by(PrenotazioneCampo.data.asc(), PrenotazioneCampo.ora_inizio.asc())
        .limit(50)
        .all()
    )

    query_corsi = (
        Corso.query
        .options(
            joinedload(Corso.istruttore).joinedload(StaffTecnico.utente),
            selectinload(Corso.iscrizioni)
            .joinedload(IscrizioneCorso.cliente)
            .joinedload(Cliente.utente),
        )
    )
    if not is_admin:
        query_corsi = query_corsi.filter(Corso.id_istruttore == current_user.id_utente)
    corsi = query_corsi.order_by(Corso.data_inizio).all()

    campi_tutti = Campo.query.order_by(Campo.id_campo).all()
    campi = [c for c in campi_tutti if c.prenotabile]
    maestri = (
        StaffTecnico.query
        .options(joinedload(StaffTecnico.utente))
        .order_by(StaffTecnico.id_utente)
        .all()
    )
    stato_tabellone_oggi = regole.get_stato_tabellone(
        oggi, current_user=current_user, campi=campi_tutti
    )

    return render_template(
        "staff/agenda.html",
        oggi=oggi,
        lezioni=lezioni,
        corsi=corsi,
        campi=campi,
        campi_tabellone=campi_tutti,
        maestri=maestri,
        ore=regole.ore_slot(),
        ore_str=regole.ore_slot_str(),
        stato_tabellone_oggi=stato_tabellone_oggi,
        is_admin=is_admin,
    )


@bp.route("/lezioni/nuova", methods=["POST"])
@ruolo_richiesto("staff_tecnico", "amministratore")
def nuova_lezione():
    f = request.form
    data_sel = regole.parse_data(f.get("data"))
    if data_sel is None or data_sel < date.today():
        flash("Inserisci una data valida (odierna o futura).", "danger")
        return redirect(url_for("staff.agenda"))

    try:
        id_campo = int(f.get("id_campo", ""))
        ora_inizio = int(f.get("ora_inizio", ""))
        durata = int(f.get("durata", "1"))
    except ValueError:
        flash("Parametri orario/campo non validi.", "danger")
        return redirect(url_for("staff.agenda"))

    if not regole.fascia_valida(ora_inizio, durata):
        flash("Fascia oraria fuori dall'orario di apertura (09:00–22:00, max 3 ore).", "danger")
        return redirect(url_for("staff.agenda"))

    campo = db.session.get(Campo, id_campo)
    if campo is None or not campo.prenotabile:
        flash("Campo non disponibile per lezioni.", "danger")
        return redirect(url_for("staff.agenda"))

    if current_user.ruolo == "staff_tecnico":
        if current_user.staff is None:
            abort(403)
        id_maestro = current_user.id_utente
    else:
        try:
            id_maestro = int(f.get("id_maestro", ""))
        except ValueError:
            flash("Seleziona un maestro valido.", "danger")
            return redirect(url_for("staff.agenda"))
        if db.session.get(StaffTecnico, id_maestro) is None:
            flash("Maestro inesistente.", "danger")
            return redirect(url_for("staff.agenda"))

    id_corso = None
    if f.get("id_corso"):
        try:
            id_corso = int(f["id_corso"])
        except ValueError:
            id_corso = None

    disponibile, motivo_non_disp, _ = regole.verifica_disponibilita_slot(
        campo, data_sel, time(ora_inizio), time(ora_inizio + durata), exclude_corso_id=id_corso
    )
    if not disponibile:
        flash(motivo_non_disp, "danger")
        return redirect(url_for("staff.agenda"))

    try:
        prenotazione = PrenotazioneCampo(
            data=data_sel,
            ora_inizio=time(ora_inizio),
            ora_fine=time(ora_inizio + durata),
            tipo_prenotazione="lezione",
            id_utente=current_user.id_utente,
            id_campo=id_campo,
            importo_totale=0,
            stato_pagamento="pagato",
            extra_luce=bool(f.get("extra_luce")),
            extra_riscaldamento=bool(f.get("extra_riscaldamento")),
            id_corso=id_corso,
            metodo_pagamento="segreteria",
            id_maestro=id_maestro,
        )
        db.session.add(prenotazione)
        db.session.commit()
    except IntegrityError as errore:
        db.session.rollback()
        if getattr(errore.orig, "pgcode", None) == PG_EXCLUSION_VIOLATION:
            flash("Slot gia' occupato sul campo selezionato.", "danger")
        else:
            flash("Impossibile registrare la lezione (vincolo DB).", "danger")
        return redirect(url_for("staff.agenda"))
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Errore creazione lezione staff")
        flash("Errore del database durante la creazione della lezione.", "danger")
        return redirect(url_for("staff.agenda"))

    flash("Lezione programmata nell'agenda!", "success")
    return redirect(url_for("staff.agenda"))
