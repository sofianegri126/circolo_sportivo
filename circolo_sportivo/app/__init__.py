"""
Application factory: crea e configura l'app Flask.

Perche' una factory (create_app) invece di una app globale?
  * si possono creare piu' istanze con configurazioni diverse (sviluppo, test);
  * evita import circolari tra moduli;
  * e' il pattern consigliato dalla documentazione di Flask.
"""
import hmac
import os
import secrets

from flask import Flask, abort, render_template, request, session, url_for

from config import Config

from app.extensions import bcrypt, db, login_manager


def create_app(config_class=Config):
    app = Flask(__name__)
    app.config.from_object(config_class)

    # --- 1. Collega le estensioni all'app ---
    db.init_app(app)
    bcrypt.init_app(app)
    login_manager.init_app(app)

    # --- 2. Flask-Login: come ricaricare l'utente dalla sessione ---
    from app.models import Utente

    @login_manager.user_loader
    def carica_utente(id_utente):
        return db.session.get(Utente, int(id_utente))

    # --- 3. Blueprint: ogni modulo funzionale ha le sue rotte ---
    from app.blueprints.admin import bp as admin_bp
    from app.blueprints.auth import bp as auth_bp
    from app.blueprints.corsi_tornei import bp as corsi_tornei_bp
    from app.blueprints.main import bp as main_bp
    from app.blueprints.prenotazioni import bp as prenotazioni_bp
    from app.blueprints.staff import bp as staff_bp

    app.register_blueprint(main_bp)                       # /, /campi, /circolo, /documenti
    app.register_blueprint(auth_bp, url_prefix="/auth")   # /auth/login, /auth/register
    app.register_blueprint(prenotazioni_bp)               # /area-personale, /prenotazioni, /certificato/<id>
    app.register_blueprint(corsi_tornei_bp)               # /corsi, /tornei
    app.register_blueprint(staff_bp)                      # /staff/agenda
    app.register_blueprint(admin_bp)                      # /admin

    # --- 4. Protezione CSRF (Cross-Site Request Forgery) ---
    def genera_csrf():
        if "_csrf_token" not in session:
            session["_csrf_token"] = secrets.token_hex(16)
        return session["_csrf_token"]

    app.jinja_env.globals["csrf_token"] = genera_csrf

    @app.before_request
    def controlla_csrf():
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            atteso = session.get("_csrf_token", "")
            ricevuto = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
            if not atteso or not hmac.compare_digest(atteso, ricevuto):
                abort(400, description="Token CSRF mancante o non valido.")

    # --- 5. Filtri Jinja per formattare i dati nei template ---
    @app.template_filter("euro")
    def filtro_euro(valore):
        """12.5 -> '12,50 €'"""
        numero = float(valore or 0)
        return f"{numero:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + " €"

    @app.template_filter("etichetta")
    def filtro_etichetta(valore):
        """'in_manutenzione' -> 'In manutenzione'"""
        return str(valore).replace("_", " ").capitalize() if valore else ""

    @app.template_filter("img_news")
    def filtro_img_news(news):
        """Risolve l'immagine della news usando le foto reali del circolo."""
        url = (getattr(news, "immagine_url", "") or "").strip()
        if url.startswith(("http://", "https://")):
            return url
        if url.startswith("/static/"):
            rel = url[len("/static/"):]
            if os.path.isfile(os.path.join(app.static_folder, rel)):
                return url_for("static", filename=rel)
        testo = f"{getattr(news, 'categoria', '')} {getattr(news, 'titolo', '')} {url}".lower()
        if "torneo" in testo:
            return url_for("static", filename="img/torneo1.jpg")
        if "open_day" in testo or "scuola" in testo or "corso" in testo:
            return url_for("static", filename="img/corso_under1.jpg")
        if "padel" in testo:
            return url_for("static", filename="img/campo_padel1.jpg")
        return url_for("static", filename="img/foto_circolo_da_fuori.jpg")

    @app.template_filter("img_campo")
    def filtro_img_campo(campo):
        """Associa a ciascun campo reale la rispettiva fotografia in static/img/."""
        if campo.id_campo == 1 or (campo.tipologia == "tennis" and not campo.coperto):
            return url_for("static", filename="img/campo_tennis_scoperto.jpg")
        if campo.id_campo == 2 or (campo.tipologia == "tennis" and campo.coperto):
            return url_for("static", filename="img/campo_tennis_coperto.jpg")
        return url_for("static", filename="img/campo_padel1.jpg")

    @app.template_filter("img_corso")
    def filtro_img_corso(corso):
        """Associa a ciascun corso la fotografia reale piu' rappresentativa."""
        titolo = (corso.titolo or "").lower()
        if "preparazione atletica" in titolo or "preparazione fisica" in titolo:
            return url_for("static", filename="img/preparazione_atletica.jpg")
        if corso.disciplina == "padel":
            return url_for("static", filename="img/campo_padel2.jpg")
        if corso.livello == "under":
            return url_for("static", filename="img/corso_under2.jpg")
        if corso.livello == "agonista":
            return url_for("static", filename="img/campo_tennis_coperto2.jpg")
        return url_for("static", filename="img/corso_principianti_adulti.jpg")

    # --- 6. Pagine di errore personalizzate ---
    for codice in (400, 403, 404, 413):
        app.register_error_handler(
            codice, lambda errore: (render_template("errors/errore.html", errore=errore),
                                    errore.code))

    return app
