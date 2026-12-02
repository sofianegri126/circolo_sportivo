"""
Blueprint 'corsi_tornei': catalogo corsi (con tariffe agevolate/frequenze e controllo eta' Under),
iscrizioni, tornei sociali e tabelloni match.
"""
import re
from datetime import date
from decimal import Decimal

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import joinedload, selectinload

from app.extensions import db
from app.models import (Campo, Cliente, Corso, IscrizioneCorso, MovimentoCredito,
                        PartecipazioneTorneo, PartitaTorneo, StaffTecnico,
                        Torneo, Utente)
from app.services import certificato_esiste
from app.utils import ruolo_richiesto

bp = Blueprint("corsi_tornei", __name__)

TARIFFA_PRINCIPIANTI_2X = Decimal("850.00")
SCONTO_MINORENNI = Decimal("100.00")


def _format_euro(valore: Decimal) -> str:
    return f"{float(valore):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + " €"


def _cliente_minorenne(cliente, riferimento=None) -> bool:
    """True se il cliente ha meno di 18 anni alla data di riferimento."""
    if not cliente or not cliente.data_nascita:
        return False
    rif = riferimento or date.today()
    dob = cliente.data_nascita
    eta = rif.year - dob.year - ((rif.month, rif.day) < (dob.month, dob.day))
    return eta < 18


def _corso_under(corso) -> bool:
    """True se il corso e' riservato alla fascia Under (< 18 anni)."""
    return corso.livello == "under" or "under" in (corso.titolo or "").lower()


def _calcola_tariffe_corso(corso, minorenne: bool = False) -> dict:
    """Restituisce la struttura tariffaria per un corso, includendo eventuale
    scelta 1x/2x a settimana e sconto minorenni (-100 €) per i corsi principianti."""
    if corso.disciplina == "tennis" and corso.livello == "principiante":
        base_1x = Decimal(corso.costo_corso)
        base_2x = TARIFFA_PRINCIPIANTI_2X
        sconto = SCONTO_MINORENNI if minorenne else Decimal("0.00")
        return {
            "ha_frequenza": True,
            "sconto_minorenni": SCONTO_MINORENNI,
            "minorenne_attivo": minorenne,
            "opzioni": {
                "1x": {
                    "label": "1 volta/settimana",
                    "base": base_1x,
                    "under18": base_1x - SCONTO_MINORENNI,
                    "finale": base_1x - sconto,
                },
                "2x": {
                    "label": "2 volte/settimana",
                    "base": base_2x,
                    "under18": base_2x - SCONTO_MINORENNI,
                    "finale": base_2x - sconto,
                },
            },
        }
    return {
        "ha_frequenza": False,
        "sconto_minorenni": Decimal("0.00"),
        "minorenne_attivo": False,
        "tariffa_unica": Decimal(corso.costo_corso),
    }


def _campo_assegnato(corso, campi_by_id: dict):
    """Determina il campo reale assegnato al corso."""
    testo = f"{corso.titolo or ''} {corso.giorni_orari_abituali or ''}".lower()
    if "campo padel" in testo or corso.disciplina == "padel":
        return campi_by_id.get(3)
    if "campo tennis scoperto" in testo:
        return campi_by_id.get(1)
    return campi_by_id.get(2)


def _separa_giorni_orario(testo: str, titolo: str = "", durata_minuti: int = 60) -> tuple[str, str]:
    """Separa i giorni della settimana dalla fascia oraria (es. 'Martedì e Giovedì', '19:00–20:00')."""
    pulito = (testo or "").split("·")[0].strip()
    m = re.match(r"^(.*?)\s+(\d{1,2}:\d{2}.*)$", pulito)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    m_tit = re.search(r"(\d{1,2}):(\d{2})", titolo or "")
    if m_tit:
        ora_i = int(m_tit.group(1))
        min_i = int(m_tit.group(2))
        tot_min = ora_i * 60 + min_i + (durata_minuti or 60)
        return (pulito or "Da definire"), f"{ora_i:02d}:{min_i:02d}–{tot_min // 60:02d}:{tot_min % 60:02d}"
    return pulito or "Da definire", "Orario da definire"


@bp.route("/corsi")
def corsi():
    is_admin = (
        current_user.is_authenticated
        and current_user.ruolo == "amministratore"
    )

    opzioni_query = [
        joinedload(Corso.istruttore).joinedload(StaffTecnico.utente),
    ]
    if is_admin:
        opzioni_query.append(
            selectinload(Corso.iscrizioni)
            .joinedload(IscrizioneCorso.cliente)
            .joinedload(Cliente.utente)
        )
    else:
        opzioni_query.append(selectinload(Corso.iscrizioni))

    elenco_corsi = (
        Corso.query
        .options(*opzioni_query)
        .order_by(Corso.id_corso)
        .all()
    )
    campi_by_id = {c.id_campo: c for c in Campo.query.all()}

    iscritti_per_corso = {}
    if is_admin:
        for c in elenco_corsi:
            iscritti_per_corso[c.id_corso] = sorted(
                c.iscrizioni,
                key=lambda i: (
                    (i.cliente.utente.cognome or "").lower(),
                    (i.cliente.utente.nome or "").lower(),
                ),
            )

    miei_corsi = set()
    minorenne = False
    maggiorenne = False
    if current_user.is_authenticated and current_user.ruolo == "cliente":
        miei_corsi = {
            i.id_corso
            for i in IscrizioneCorso.query.filter_by(id_cliente=current_user.id_utente).all()
        }
        minorenne = _cliente_minorenne(current_user.cliente)
        maggiorenne = not minorenne

    dettagli_corsi = {}
    for c in elenco_corsi:
        parti = [p.strip() for p in (c.giorni_orari_abituali or "").split("·")]
        orario_completo = parti[0] if parti else ""
        giorni_sett, fascia_oraria = _separa_giorni_orario(
            orario_completo, c.titolo or "", c.durata_minuti or 60
        )
        nota_extra = parti[2] if len(parti) > 2 else ""
        if not nota_extra and "(" in orario_completo and "fascia" in orario_completo.lower():
            nota_extra = "Fascia pomeridiana ragazzi/under"
        dettagli_corsi[c.id_corso] = {
            "tariffe": _calcola_tariffe_corso(c, minorenne=minorenne),
            "campo": _campo_assegnato(c, campi_by_id),
            "giorni": giorni_sett,
            "orario": fascia_oraria,
            "orario_completo": orario_completo,
            "nota_extra": nota_extra,
            "solo_under": _corso_under(c),
        }

    return render_template(
        "corsi_tornei/corsi.html",
        corsi=elenco_corsi,
        miei_corsi=miei_corsi,
        minorenne=minorenne,
        maggiorenne=maggiorenne,
        dettagli_corsi=dettagli_corsi,
        is_admin=is_admin,
        iscritti_per_corso=iscritti_per_corso,
    )


@bp.route("/corsi/<int:id_corso>/iscriviti", methods=["POST"])
@ruolo_richiesto("cliente")
def iscriviti_corso(id_corso):
    if current_user.cliente is None:
        abort(403)

    minorenne = _cliente_minorenne(current_user.cliente)

    try:
        corso = db.session.execute(
            select(Corso).where(Corso.id_corso == id_corso).with_for_update()
        ).scalar_one_or_none()
        if corso is None:
            db.session.rollback()
            abort(404)

        esistente = IscrizioneCorso.query.filter_by(
            id_cliente=current_user.id_utente, id_corso=id_corso
        ).first()
        if esistente:
            db.session.rollback()
            flash("Risulti gia' iscritto a questo corso.", "info")
            return redirect(url_for("corsi_tornei.corsi"))

        if _corso_under(corso):
            if current_user.cliente.data_nascita is None:
                db.session.rollback()
                flash(
                    "Per iscriverti al Corso Tennis Under e' necessario avere una data di nascita "
                    "valida registrata nel profilo (riservato ai minori di 18 anni).",
                    "danger",
                )
                return redirect(url_for("corsi_tornei.corsi"))
            if not minorenne:
                db.session.rollback()
                flash(
                    "Iscrizione non consentita: il Corso Tennis Under e' riservato esclusivamente "
                    "ai giocatori minorenni (eta' inferiore a 18 anni).",
                    "danger",
                )
                return redirect(url_for("corsi_tornei.corsi"))

        iscritti_attuali = (
            db.session.query(func.count(IscrizioneCorso.id_iscrizione))
            .filter(IscrizioneCorso.id_corso == id_corso)
            .scalar()
        )
        if iscritti_attuali >= corso.posti_disponibili:
            db.session.rollback()
            flash("Spiacenti, i posti disponibili per questo corso sono esauriti.", "warning")
            return redirect(url_for("corsi_tornei.corsi"))

        if corso.livello == "agonista":
            if current_user.cliente.tipo_certificato != "agonistico":
                db.session.rollback()
                flash(
                    "Questo corso agonistico richiede un certificato medico agonistico "
                    "(il tuo profilo ha certificato non agonistico o mancante).",
                    "warning",
                )
                return redirect(url_for("corsi_tornei.corsi"))
            if not current_user.cliente.certificato_valido():
                db.session.rollback()
                flash(
                    "Il tuo certificato medico agonistico risulta scaduto o non ancora caricato.",
                    "warning",
                )
                return redirect(url_for("corsi_tornei.corsi"))

        tariffe = _calcola_tariffe_corso(corso, minorenne=minorenne)
        if tariffe["ha_frequenza"]:
            freq = request.form.get("frequenza", "1x")
            if freq not in tariffe["opzioni"]:
                freq = "1x"
            opz = tariffe["opzioni"][freq]
            importo = opz["finale"]
            nota_salvata = f"{opz['label']} — {_format_euro(importo)}"
            if minorenne:
                nota_salvata += " (Under 18)"
        else:
            importo = tariffe["tariffa_unica"]
            nota_salvata = f"Tariffa annuale — {_format_euro(importo)}"

        db.session.add(
            IscrizioneCorso(
                id_cliente=current_user.id_utente,
                id_corso=id_corso,
                stato_pagamento="in_attesa",
                note=nota_salvata,
            )
        )
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash("Sei gia' iscritto a questo corso.", "info")
        return redirect(url_for("corsi_tornei.corsi"))
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Errore iscrizione corso")
        flash("Errore durante l'iscrizione al corso.", "danger")
        return redirect(url_for("corsi_tornei.corsi"))

    flash(
        f"Iscrizione al corso '{corso.titolo}' ({nota_salvata}) registrata! "
        "Completa il pagamento in segreteria.",
        "success",
    )
    return redirect(url_for("corsi_tornei.corsi"))


def _calcola_podio_torneo(torneo) -> dict | None:
    """Calcola vincitore, finalista e semifinalisti dalle partite concluse di un torneo terminato."""
    if torneo.data_fine >= date.today():
        return None

    finale = next(
        (m for m in torneo.partite if m.turno == "finale" and m.stato_match == "conclusa" and m.vincitore),
        None,
    )
    if finale is None:
        return None

    vincitore = finale.vincitore
    finalista = (
        finale.partecipazione_2
        if finale.id_vincitore == finale.id_partecipazione_1
        else finale.partecipazione_1
    )

    semifinalisti = []
    for m in torneo.partite:
        if m.turno == "semifinale" and m.stato_match == "conclusa" and m.id_vincitore:
            perdente = (
                m.partecipazione_2
                if m.id_vincitore == m.id_partecipazione_1
                else m.partecipazione_1
            )
            if perdente and perdente.id_partecipazione not in (
                vincitore.id_partecipazione,
                finalista.id_partecipazione if finalista else -1,
            ):
                semifinalisti.append(perdente)

    return {
        "vincitore": vincitore,
        "finalista": finalista,
        "semifinalisti": semifinalisti,
    }


def _programma_turni_torneo(torneo) -> list[dict]:
    """Programma indicativo dei turni per tornei futuri / in programma."""
    if "invernale" in (torneo.nome_torneo or "").lower():
        return [
            {"giorno": "Venerdì 18 Dic", "fasi": "Ottavi di finale"},
            {"giorno": "Sabato 19 Dic", "fasi": "Quarti e Semifinali"},
            {"giorno": "Domenica 20 Dic", "fasi": "Finali e Premiazione"},
        ]
    return [
        {"giorno": torneo.data_inizio.strftime("%d/%m/%Y"), "fasi": "Turni preliminari"},
        {"giorno": torneo.data_fine.strftime("%d/%m/%Y"), "fasi": "Fasi finali"},
    ]


@bp.route("/tornei")
def tornei():
    oggi = date.today()
    elenco_tornei = (
        Torneo.query
        .options(
            selectinload(Torneo.partecipazioni)
            .joinedload(PartecipazioneTorneo.cliente1)
            .joinedload(Cliente.utente),
            selectinload(Torneo.partecipazioni)
            .joinedload(PartecipazioneTorneo.cliente2)
            .joinedload(Cliente.utente),
            selectinload(Torneo.partite).joinedload(PartitaTorneo.campo),
            selectinload(Torneo.partite)
            .joinedload(PartitaTorneo.partecipazione_1)
            .joinedload(PartecipazioneTorneo.cliente1)
            .joinedload(Cliente.utente),
            selectinload(Torneo.partite)
            .joinedload(PartitaTorneo.partecipazione_2)
            .joinedload(PartecipazioneTorneo.cliente1)
            .joinedload(Cliente.utente),
            selectinload(Torneo.partite)
            .joinedload(PartitaTorneo.vincitore)
            .joinedload(PartecipazioneTorneo.cliente1)
            .joinedload(Cliente.utente),
        )
        .order_by(Torneo.data_inizio.desc())
        .all()
    )

    miei_tornei = set()
    certificato_valido = True
    certificato_pdf_presente = False
    is_agonista = False
    saldo_utente = Decimal("0.00")
    if current_user.is_authenticated and current_user.ruolo == "cliente":
        miei_tornei = {
            p.id_torneo
            for p in PartecipazioneTorneo.query.filter(
                (PartecipazioneTorneo.id_cliente1 == current_user.id_utente)
                | (PartecipazioneTorneo.id_cliente2 == current_user.id_utente)
            ).all()
        }
        if current_user.cliente:
            certificato_valido = current_user.cliente.ha_certificato_valido(oggi)
            certificato_pdf_presente = certificato_esiste(current_user.id_utente)
            tess = current_user.cliente.tesseramento_attivo(oggi)
            is_agonista = bool(
                current_user.cliente.tipo_certificato == "agonistico"
                and tess is not None
                and tess.tipologia == "socio_agonista"
            )
            saldo_utente = current_user.cliente.saldo_crediti()

    info_tornei = {}
    for t in elenco_tornei:
        concluso = t.data_fine < oggi
        in_programma = t.data_inizio > oggi
        richiede_agonista = _torneo_richiede_agonistico(t)
        ordine_turni = {"ottavi": 1, "quarti": 2, "semifinale": 3, "finale": 4}
        partite_ordinate = sorted(
            t.partite,
            key=lambda m: (
                ordine_turni.get(m.turno, 9),
                m.data_ora_programmata.isoformat() if m.data_ora_programmata else "",
                m.id_partita,
            ),
        )
        info_tornei[t.id_torneo] = {
            "concluso": concluso,
            "in_programma": in_programma,
            "richiede_agonista": richiede_agonista,
            "podio": _calcola_podio_torneo(t) if concluso else None,
            "programma_turni": _programma_turni_torneo(t) if not concluso else [],
            "partite": partite_ordinate if concluso else [],
        }

    return render_template(
        "corsi_tornei/tornei.html",
        oggi=oggi,
        tornei=elenco_tornei,
        info_tornei=info_tornei,
        miei_tornei=miei_tornei,
        certificato_valido=certificato_valido,
        certificato_pdf_presente=certificato_pdf_presente,
        is_agonista=is_agonista,
        saldo_utente=saldo_utente,
    )


def _torneo_richiede_agonistico(torneo) -> bool:
    cat = (torneo.categoria or "").lower()
    return "agonist" in cat or "fitp" in cat


def _verifica_certificato_torneo(cliente, torneo, etichetta_giocatore: str) -> str | None:
    """Restituisce un messaggio di errore se il cliente non ha certificato/idoneità valida per il torneo."""
    if not cliente.ha_certificato_valido():
        if not certificato_esiste(cliente.id_utente):
            return (
                f"Iscrizione al torneo bloccata: {etichetta_giocatore} non ha ancora caricato "
                "il certificato medico PDF nella propria Area Personale."
            )
        return (
            f"Iscrizione al torneo bloccata: {etichetta_giocatore} ha un certificato medico "
            "scaduto o privo di data di scadenza valida."
        )
    if _torneo_richiede_agonistico(torneo):
        tess = cliente.tesseramento_attivo()
        if cliente.tipo_certificato != "agonistico" or tess is None or tess.tipologia != "socio_agonista":
            return (
                f"Iscrizione al torneo bloccata: '{torneo.nome_torneo}' ({torneo.categoria}) è riservato "
                f"esclusivamente ai tesserati FITP agonisti con certificato agonistico per {etichetta_giocatore}."
            )
    return None


@bp.route("/tornei/<int:id_torneo>/iscriviti", methods=["POST"])
@ruolo_richiesto("cliente")
def iscriviti_torneo(id_torneo):
    if current_user.cliente is None:
        abort(403)

    torneo = db.session.get(Torneo, id_torneo)
    if torneo is None:
        abort(404)

    if torneo.data_fine < date.today():
        flash(
            f"Le iscrizioni per '{torneo.nome_torneo}' sono chiuse: il torneo si è già concluso.",
            "warning",
        )
        return redirect(url_for("corsi_tornei.tornei"))

    gia_iscritto = PartecipazioneTorneo.query.filter(
        PartecipazioneTorneo.id_torneo == id_torneo,
        (
            (PartecipazioneTorneo.id_cliente1 == current_user.id_utente)
            | (PartecipazioneTorneo.id_cliente2 == current_user.id_utente)
        ),
    ).first()
    if gia_iscritto:
        flash("Risulti gia' iscritto a questo torneo.", "info")
        return redirect(url_for("corsi_tornei.tornei"))

    errore_cert = _verifica_certificato_torneo(
        current_user.cliente, torneo, "il tuo profilo"
    )
    if errore_cert:
        flash(errore_cert, "danger")
        return redirect(url_for("corsi_tornei.tornei"))

    id_cliente2 = None
    if torneo.tipo_gara == "doppio":
        email_compagno = request.form.get("email_compagno", "").strip().lower()
        if not email_compagno:
            flash("Per i tornei di doppio devi indicare l'email del compagno di squadra.", "danger")
            return redirect(url_for("corsi_tornei.tornei"))
        compagno = (
            Cliente.query.join(Cliente.utente)
            .filter(func.lower(Utente.email) == email_compagno)
            .first()
        )
        if compagno is None:
            flash(f"Nessun cliente registrato con email {email_compagno}.", "danger")
            return redirect(url_for("corsi_tornei.tornei"))
        if compagno.id_utente == current_user.id_utente:
            flash("Non puoi indicare te stesso come compagno.", "danger")
            return redirect(url_for("corsi_tornei.tornei"))
        errore_partner = _verifica_certificato_torneo(
            compagno,
            torneo,
            f"il compagno di doppio {compagno.utente.nome_completo} ({compagno.utente.email})",
        )
        if errore_partner:
            flash(errore_partner, "danger")
            return redirect(url_for("corsi_tornei.tornei"))
        id_cliente2 = compagno.id_utente

    quota = Decimal(torneo.quota_iscrizione or 0)
    try:
        db.session.execute(
            select(Cliente.id_utente)
            .where(Cliente.id_utente == current_user.id_utente)
            .with_for_update()
        )
        if quota > 0:
            saldo = current_user.cliente.saldo_crediti()
            if saldo < quota:
                db.session.rollback()
                flash(
                    f"Credito insufficiente per iscriverti a '{torneo.nome_torneo}': "
                    f"servono {quota:.2f} €, il tuo saldo è {saldo:.2f} €.",
                    "danger",
                )
                return redirect(url_for("corsi_tornei.tornei"))

            db.session.add(
                MovimentoCredito(
                    id_cliente=current_user.id_utente,
                    importo=-quota,
                    causale=f"Iscrizione torneo: {torneo.nome_torneo} ({torneo.edizione or ''})".strip(),
                )
            )

        db.session.add(
            PartecipazioneTorneo(
                id_torneo=id_torneo,
                id_cliente1=current_user.id_utente,
                id_cliente2=id_cliente2,
            )
        )
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash("Impossibile completare l'iscrizione (iscrizione gia' presente).", "warning")
        return redirect(url_for("corsi_tornei.tornei"))
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Errore iscrizione torneo")
        flash("Errore durante l'iscrizione al torneo.", "danger")
        return redirect(url_for("corsi_tornei.tornei"))

    if quota > 0:
        flash(
            f"Iscrizione al torneo '{torneo.nome_torneo}' confermata! Addebitati {quota:.2f} € dal tuo saldo.",
            "success",
        )
    else:
        flash(f"Iscrizione al torneo '{torneo.nome_torneo}' confermata!", "success")
    return redirect(url_for("corsi_tornei.tornei"))
