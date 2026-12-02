"""
Configurazione dell'applicazione.

I dati sensibili (password del DB, chiave segreta, credenziali SMTP) NON stanno
nel codice: vengono letti dalle variabili d'ambiente / dal file .env (escluso da Git).
"""
import os

from dotenv import load_dotenv
from sqlalchemy.engine import URL

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))


def _database_uri() -> str:
    """Costruisce l'URI di connessione a PostgreSQL.

    Se esiste DATABASE_URL viene usato cosi' com'e'; altrimenti l'URI e' composto
    dalle variabili DB_*. URL.create() si occupa di codificare correttamente
    eventuali caratteri speciali nella password (@, :, / ...).
    """
    url_completo = os.getenv("DATABASE_URL")
    if url_completo:
        return url_completo
    return URL.create(
        drivername="postgresql+psycopg2",
        username=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD", ""),
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "5432")),
        database=os.getenv("DB_NAME", "circolo_sportivo"),
    ).render_as_string(hide_password=False)


class Config:
    # Firma i cookie di sessione (Flask-Login) e i token CSRF.
    SECRET_KEY = os.getenv("SECRET_KEY", "chiave-solo-per-sviluppo-da-cambiare")

    SQLALCHEMY_DATABASE_URI = _database_uri()
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Cookie di sessione non leggibili da JavaScript e non inviati da siti terzi.
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"

    # Costo computazionale di bcrypt (piu' alto = piu' sicuro ma piu' lento).
    BCRYPT_LOG_ROUNDS = 12

    # Directory di upload certificati medici PDF (FUORI da app/static/)
    UPLOAD_CERTIFICATI_DIR = os.path.join(BASE_DIR, "uploads", "certificati")
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024  # 5 MB

    # Configurazione opzionale SMTP per email di conferma prenotazione
    SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
    SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USER = os.getenv("SMTP_USER", "").strip()
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
    SMTP_FROM = os.getenv("SMTP_FROM", "segreteria@ctpfabbrico1970.it").strip()
    SMTP_USE_TLS = os.getenv("SMTP_USE_TLS", "true").lower() in ("1", "true", "yes")
