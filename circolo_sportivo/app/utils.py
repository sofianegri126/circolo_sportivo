"""Funzioni di utilita' condivise: controllo ruoli e redirect sicuri."""
from functools import wraps
from urllib.parse import urljoin, urlparse

from flask import abort, request
from flask_login import current_user

from app.extensions import login_manager


def ruolo_richiesto(*ruoli):
    """Decoratore: consente l'accesso solo agli utenti con uno dei ruoli indicati.

    Esempio:  @ruolo_richiesto("amministratore")

    - non autenticato -> redirect al login (come @login_required)
    - autenticato ma con ruolo sbagliato -> 403 Forbidden
    I permessi sono SEMPRE verificati lato server: nascondere un link nel
    template non e' una protezione.
    """
    def decoratore(vista):
        @wraps(vista)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                return login_manager.unauthorized()
            if current_user.ruolo not in ruoli:
                abort(403)
            return vista(*args, **kwargs)
        return wrapper
    return decoratore


def url_sicuro(destinazione):
    """Restituisce `destinazione` solo se punta allo stesso sito, altrimenti None.

    Serve per il parametro ?next= del login: senza questo controllo un
    attaccante potrebbe costruire un link che, dopo il login, porta
    l'utente su un sito esterno (open redirect).
    """
    if not destinazione:
        return None
    base = urlparse(request.host_url)
    candidato = urlparse(urljoin(request.host_url, destinazione))
    if candidato.scheme in ("http", "https") and candidato.netloc == base.netloc:
        return destinazione
    return None
