"""Blueprint 'main': pagine pubbliche visibili anche al visitatore non registrato."""
import os
from datetime import date

from flask import Blueprint, current_app, flash, render_template, request, send_from_directory
from flask_login import current_user
from sqlalchemy.orm import joinedload

from app.models import Campo, DocumentoCircolo, News, StaffTecnico, Torneo
from app.services import invia_email_staff

bp = Blueprint("main", __name__)


@bp.route("/favicon.ico")
def favicon():
    return send_from_directory(
        os.path.join(current_app.static_folder, "img"),
        "logo_fabbrico.png",
        mimetype="image/png",
    )


@bp.route("/")
def home():
    ultime_news = News.query.order_by(News.data_pubblicazione.desc()).limit(3).all()
    campi = Campo.query.order_by(Campo.id_campo).all()
    tornei = (
        Torneo.query
        .filter(Torneo.data_fine >= date.today())
        .order_by(Torneo.data_inizio.asc())
        .limit(3)
        .all()
    )
    valutazione_google = {
        "punteggio": "4.8",
        "scala": "5",
        "totale_recensioni": 5,
        "indirizzo": "Via dello Sport, 5, 42042 Fabbrico RE",
        "orario": "09:00 – 22:00",
        "accessibilita": "Ingresso e parcheggio accessibili",
        "maps_url": (
            "https://www.google.com/maps/search/?api=1&query="
            "Circolo+Tennis+Fabbrico+Via+dello+Sport+5+42042+Fabbrico+RE"
        ),
    }
    recensioni = []
    return render_template(
        "main/home.html",
        news=ultime_news,
        campi=campi,
        tornei=tornei,
        valutazione_google=valutazione_google,
        recensioni=recensioni,
    )


@bp.route("/campi")
def campi():
    # Filtro opzionale ?tipologia=tennis|padel. Il valore viene confrontato con una
    # lista ammessa: mai passare direttamente input dell'utente a una query.
    tipologia = request.args.get("tipologia")
    query = Campo.query.order_by(Campo.id_campo)
    if tipologia in ("tennis", "padel"):
        query = query.filter(Campo.tipologia == tipologia)
    else:
        tipologia = None
    return render_template("main/campi.html", campi=query.all(), tipologia=tipologia)


@bp.route("/circolo")
@bp.route("/il-circolo")
def circolo():
    staff = (
        StaffTecnico.query
        .options(joinedload(StaffTecnico.utente))
        .order_by(StaffTecnico.id_utente)
        .all()
    )
    campi = Campo.query.order_by(Campo.id_campo).all()
    return render_template("main/circolo.html", staff=staff, campi=campi)


@bp.route("/circolo/contatta/<int:id_staff>", methods=["GET", "POST"])
def contatta_staff(id_staff: int):
    membro = (
        StaffTecnico.query
        .options(joinedload(StaffTecnico.utente))
        .filter_by(id_utente=id_staff)
        .first_or_404()
    )

    nome_default = current_user.nome_completo if current_user.is_authenticated else ""
    email_default = current_user.email if current_user.is_authenticated else ""
    form_data = {
        "mittente_nome": nome_default,
        "mittente_email": email_default,
        "oggetto": "Informazioni corsi - CT Fabbrico",
        "messaggio": "",
    }
    inviata = False
    esito_dettaglio = None

    if request.method == "POST":
        form_data = {
            "mittente_nome": request.form.get("mittente_nome", "").strip(),
            "mittente_email": request.form.get("mittente_email", "").strip(),
            "oggetto": request.form.get("oggetto", "").strip(),
            "messaggio": request.form.get("messaggio", "").strip(),
        }

        if not form_data["mittente_nome"] or not form_data["mittente_email"] or "@" not in form_data["mittente_email"]:
            flash("Inserisci il tuo nome e un indirizzo email valido.", "danger")
        elif not form_data["oggetto"] or not form_data["messaggio"]:
            flash("Compila sia l'oggetto sia il testo del messaggio.", "danger")
        else:
            ok, esito_dettaglio = invia_email_staff(
                destinatario_email=membro.utente.email,
                destinatario_nome=membro.utente.nome_completo,
                mittente_nome=form_data["mittente_nome"],
                mittente_email=form_data["mittente_email"],
                oggetto=form_data["oggetto"],
                messaggio=form_data["messaggio"],
            )
            inviata = True
            if ok:
                flash(
                    f"Messaggio inviato con successo a {membro.utente.nome_completo} ({membro.utente.email}).",
                    "success",
                )
            else:
                flash(
                    f"Messaggio preso in carico per {membro.utente.nome_completo}. {esito_dettaglio}",
                    "success",
                )
            form_data["messaggio"] = ""

    return render_template(
        "main/contatta_staff.html",
        membro=membro,
        form_data=form_data,
        inviata=inviata,
        esito_dettaglio=esito_dettaglio,
    )


@bp.route("/documenti")
def documenti():
    documenti = DocumentoCircolo.query.order_by(
        DocumentoCircolo.categoria, DocumentoCircolo.titolo).all()
    return render_template("main/documenti.html", documenti=documenti)
