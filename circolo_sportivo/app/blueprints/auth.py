"""
Blueprint 'auth': registrazione, login e logout.

Login unico sulla tabella `utente`; i permessi dipendono dal campo `ruolo`.
"""
import re
from datetime import date

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import Cliente, Utente
from app.utils import url_sicuro

bp = Blueprint("auth", __name__)

REGEX_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _dopo_login():
    """Destinazione di default dopo un login riuscito, in base al ruolo."""
    if current_user.is_authenticated:
        if current_user.ruolo == "amministratore":
            return url_for("admin.dashboard")
        if current_user.ruolo == "staff_tecnico":
            return url_for("staff.agenda")
    return url_for("prenotazioni.area_personale")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(_dopo_login())

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        # Confronto case-insensitive sull'email
        utente = Utente.query.filter(func.lower(Utente.email) == email).first()

        if utente and utente.verifica_password(password):
            login_user(utente, remember=bool(request.form.get("ricordami")))
            if (
                utente.ruolo == "cliente"
                and utente.cliente is not None
                and utente.cliente.notifica_certificato_pendente
            ):
                session["mostra_popup_certificato"] = True
            flash(f"Benvenuto, {utente.nome}!", "success")
            # ?next= riporta l'utente alla pagina che voleva aprire (solo se interna)
            return redirect(url_sicuro(request.args.get("next")) or _dopo_login())

        # Messaggio volutamente generico: non rivela se l'email esiste
        flash("Email o password non corretti.", "danger")

    return render_template("auth/login.html")


@bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(_dopo_login())

    if request.method == "POST":
        f = request.form
        nome = f.get("nome", "").strip()
        cognome = f.get("cognome", "").strip()
        email = f.get("email", "").strip().lower()
        telefono = f.get("telefono", "").strip() or None
        password = f.get("password", "")
        conferma = f.get("conferma_password", "")
        codice_fiscale = f.get("codice_fiscale", "").strip().upper() or None
        consenso = bool(f.get("consenso_privacy"))

        # --- Validazione lato server (quella lato browser non basta mai) ---
        errori = []
        if not nome or not cognome:
            errori.append("Nome e cognome sono obbligatori.")
        if not REGEX_EMAIL.match(email):
            errori.append("Inserisci un indirizzo email valido.")
        # bcrypt considera solo i primi 72 byte: fissiamo il limite esplicitamente
        if not 8 <= len(password.encode("utf-8")) <= 72:
            errori.append("La password deve avere tra 8 e 72 caratteri.")
        if password != conferma:
            errori.append("Le due password non coincidono.")
        if codice_fiscale and len(codice_fiscale) != 16:
            errori.append("Il codice fiscale deve avere 16 caratteri.")
        if not consenso:
            errori.append("Per registrarti devi accettare l'informativa privacy.")

        data_nascita = None
        if f.get("data_nascita"):
            try:
                data_nascita = date.fromisoformat(f["data_nascita"])
                if data_nascita > date.today() or data_nascita.year < 1900:
                    raise ValueError
            except ValueError:
                errori.append("Data di nascita non valida.")

        if not errori and Utente.query.filter(func.lower(Utente.email) == email).first():
            errori.append("Esiste gia' un account con questa email.")

        if errori:
            for messaggio in errori:
                flash(messaggio, "danger")
            return render_template("auth/register.html", form=f)

        # --- Creazione: una riga in `utente` + una in `cliente` (ISA) ---
        try:
            utente = Utente(nome=nome, cognome=cognome, email=email,
                            telefono=telefono, ruolo="cliente")
            utente.imposta_password(password)   # salva l'hash, mai la password
            db.session.add(utente)
            db.session.flush()                  # genera id_utente senza chiudere la transazione

            db.session.add(Cliente(id_utente=utente.id_utente,
                                   data_nascita=data_nascita,
                                   codice_fiscale=codice_fiscale,
                                   consenso_privacy=consenso))
            db.session.commit()                 # le due INSERT sono atomiche
        except IntegrityError:
            # Rete di sicurezza: due registrazioni simultanee con la stessa email
            # o lo stesso codice fiscale violano un UNIQUE del database.
            db.session.rollback()
            flash("Email o codice fiscale gia' registrati.", "danger")
            return render_template("auth/register.html", form=f)

        login_user(utente)
        flash("Registrazione completata. Benvenuto nel circolo!", "success")
        return redirect(_dopo_login())

    return render_template("auth/register.html", form={})


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    # Solo POST (con token CSRF): impedisce di disconnettere l'utente con un semplice link.
    logout_user()
    flash("Hai effettuato il logout.", "info")
    return redirect(url_for("main.home"))
