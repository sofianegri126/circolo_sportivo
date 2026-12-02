"""
Imposta password hashate (bcrypt) sugli utenti di prova gia' presenti nel DB.

Il seed.sql non puo' contenere hash validi (il salt e' casuale), quindi li
generiamo qui con la STESSA funzione usata dal sito (Utente.imposta_password).

Uso (dalla cartella principale del progetto, con il venv attivo):

    python scripts/init_passwords.py                    # solo utenti senza hash valido
    python scripts/init_passwords.py --password Altra123!
    python scripts/init_passwords.py --all              # sovrascrive TUTTE le password

Senza --all vengono toccati soltanto gli utenti la cui password NON e' gia' un
hash bcrypt (cioe' non inizia per $2a$/$2b$/$2y$): lo script e' ripetibile senza rischi.
"""
import argparse
import os
import sys

# Rende importabile il pacchetto `app` anche lanciando lo script da scripts/
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app          # noqa: E402
from app.extensions import db       # noqa: E402
from app.models import Utente       # noqa: E402

PREFISSI_BCRYPT = ("$2a$", "$2b$", "$2y$")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--password", default="password123",
                        help="password in chiaro da assegnare (default: password123)")
    parser.add_argument("--all", action="store_true",
                        help="sovrascrive anche le password gia' hashate")
    args = parser.parse_args()

    if not 8 <= len(args.password.encode("utf-8")) <= 72:
        sys.exit("La password deve avere tra 8 e 72 caratteri.")

    app = create_app()
    with app.app_context():
        aggiornati = []
        for utente in Utente.query.order_by(Utente.id_utente).all():
            gia_hashata = (utente.password or "").startswith(PREFISSI_BCRYPT)
            if args.all or not gia_hashata:
                utente.imposta_password(args.password)
                aggiornati.append(utente)

        db.session.commit()

        if not aggiornati:
            print("Nessun utente da aggiornare (tutte le password sono gia' hashate).")
            return
        print(f"Aggiornate {len(aggiornati)} password. Credenziali di test:")
        for u in aggiornati:
            print(f"  {u.ruolo:<15} {u.email}  /  {args.password}")


if __name__ == "__main__":
    main()
