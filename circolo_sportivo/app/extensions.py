"""
Istanze delle estensioni Flask, create QUI senza app e collegate piu' tardi
con init_app() nell'application factory. Cosi' i moduli (models, blueprint)
possono importarle senza import circolari.
"""
from flask_bcrypt import Bcrypt
from flask_login import LoginManager
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()          # ORM + connessione a PostgreSQL
bcrypt = Bcrypt()          # hashing delle password
login_manager = LoginManager()  # gestione della sessione utente

# Dove reindirizzare chi prova ad aprire una pagina protetta senza essere loggato
login_manager.login_view = "auth.login"
login_manager.login_message = "Accedi per visualizzare questa pagina."
login_manager.login_message_category = "warning"
