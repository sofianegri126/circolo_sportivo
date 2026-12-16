# Circolo Tennis e Padel di Fabbrico (1970) — Gestionale Web

Applicazione web gestionale per il **Circolo Tennis e Padel di Fabbrico (fondato nel 1970)**, progettata per il corso di Tecnologie Web (A.A. 2026-27).

**Stack tecnologico:** Python 3 · Flask (Application Factory + Blueprints) · Flask-SQLAlchemy · PostgreSQL 15+ · Flask-Login · Flask-Bcrypt · Jinja2 · Bootstrap 5 · Leaflet.js · JavaScript (Fetch API) · Open-Meteo API · `qrcode[pil]` · `smtplib`

---

## Dominio applicativo

Il gestionale modella le attività operative del circolo sportivo di Fabbrico (RE), dotato di **3 campi reali** (orario `09:00–22:00`):
1. **ID 1 — Campo 1 - Tennis Erba Sintetica (Scoperto)**
2. **ID 2 — Campo 2 - Tennis Erba Sintetica (Coperto)**
3. **ID 3 — Campo 3 - Padel (Scoperto)**

L'accesso al sistema è unificato tramite la tabella `utente` con tre ruoli distinti (struttura ISA 1:1 su PostgreSQL):
- **Cliente (`cliente`)**: consulta i campi, prenota partite libere pagando con crediti (l'organizzatore salda l'intero importo e registra le quote individuali degli invitati), visualizza il QR Code della prenotazione, carica il certificato medico PDF, si iscrive a corsi e tornei.
- **Staff Tecnico (`staff_tecnico`)**: consulta la propria agenda lezioni e i corsi assegnati su `/staff/agenda` e pianifica nuove lezioni in campo.
- **Amministratore (`amministratore`)**: accede alla dashboard `/admin` per gestire lo stato dei campi (`disponibile` / `in_manutenzione`), ricaricare i crediti ai clienti, verificare i certificati medici PDF, aggiornare i risultati dei tornei e pubblicare news.

---

## Architettura e scelte progettuali (Trade-Off)

L'applicazione segue il pattern **Application Factory** (`create_app()` in `app/__init__.py`) con separazione modulare in **6 Blueprint**:
- `main`: pagine pubbliche (`/`, `/campi`, `/circolo` / `/il-circolo`, `/documenti`)
- `auth`: autenticazione e registrazione (`/auth/login`, `/auth/register`, `/auth/logout`)
- `prenotazioni`: tabellone, anteprima live, prenotazione/annullamento, dettaglio QR/SMTP, area personale e certificati (`/prenotazioni`, `/prenotazioni/<id>`, `/area-personale`, `/certificato/<id_cliente>`)
- `corsi_tornei`: catalogo e iscrizioni (`/corsi`, `/tornei`)
- `staff`: agenda maestri e pianificazione lezioni (`/staff/agenda`)
- `admin`: pannello segreteria/direzione (`/admin`)

### Motivazione delle scelte tecnologiche
- **Flask + Blueprints vs Django:** scelto per avere controllo diretto sulle transazioni SQLAlchemy, sui decoratori RBAC custom (`@ruolo_richiesto`) e sulla struttura dei moduli senza rigidità imposte dal framework.
- **PostgreSQL vs SQLite / MySQL:** richiede un setup server più articolato, ma garantisce nativamente i tipi intervallo `tsrange`, i vincoli di esclusione `EXCLUDE USING gist` e il locking pessimistico transazionale.
- **Jinja2 SSR + Fetch mirata vs SPA (React/Vue):** permette di mantenere un unico codebase con controlli di autorizzazione e validazione centralizzati lato server (senza gestire JWT o CORS), riservando chiamate asincrone `Fetch` al solo calcolo preventivo live.

### Integrità transazionale e concorrenza (`SELECT FOR UPDATE` + `EXCLUDE`)
- **Prevenzione race condition sul saldo crediti (`SELECT ... FOR UPDATE`)**: durante creazione e annullamento prenotazione (`app/blueprints/prenotazioni.py`), la riga del `Cliente` viene bloccata con `.with_for_update()` prima di calcolare il saldo dalla somma dei `MovimentoCredito`. Due richieste simultanee dello stesso utente vengono serializzate dal DB impedendo la doppia spesa dello stesso credito.
- **Prevenzione sovrapposizioni orarie (`EXCLUDE USING gist`)**: il database PostgreSQL applica il vincolo `excl_prenotazione_sovrapposizione` su `(id_campo WITH =, tsrange(data + ora_inizio, data + ora_fine) WITH &&) WHERE (stato_pagamento <> 'annullato')`. Anche sotto carico concorrente, eventuali collisioni generano `IntegrityError` (`SQLSTATE 23P01`), gestito con `rollback()` e messaggio utente dedicato.
- **Sicurezza applicativa**: password hashate con `bcrypt` (controllo 8–72 byte), protezione CSRF su tutte le richieste mutative (`hmac.compare_digest`), controllo ruoli lato server (`@ruolo_richiesto`), cookie `HttpOnly` e `SameSite=Lax`, validazione sicura dei redirect (`url_sicuro`).

---

## Funzionalità avanzate

1. **Motore tariffario dinamico con API Open-Meteo e Fetch API (`booking_rules.py` / `services.py`)**: interroga Open-Meteo sulle coordinate geografiche di Fabbrico per ricavare l'orario reale del tramonto e le condizioni meteo (con fallback astronomico locale in caso di offline). Sui campi scoperti aggiunge automaticamente il supplemento illuminazione (`+3,00 €`) dopo il tramonto o in caso di maltempo; sul campo coperto la luce è inclusa e viene applicato il riscaldamento invernale (`+4,00 €`) da ottobre a marzo. La pagina `/prenotazioni` aggiorna il preventivo in tempo reale tramite `Fetch API` senza ricaricare la pagina.
2. **Mappa interattiva Leaflet.js (`/circolo`)**: mappa OpenStreetMap centrata su Fabbrico (RE) (`44.8722, 10.8085`) con marker e informazioni di contatto del circolo.
3. **QR Code Base64 e notifica email `smtplib` (`/prenotazioni/<id>`)**: generazione lato server in RAM di un QR Code PNG in Base64 (`data:image/png;base64,...`) per l'accesso al campo e invio email di conferma tramite `smtplib`. Se le variabili `SMTP_*` non sono configurate in `.env`, il servizio applica un **fallback sicuro** registrando la simulazione senza interrompere il flusso utente.
4. **Upload e fruizione protetta dei certificati medici PDF**: i file PDF (validati per estensione `.pdf` e header binario `%PDF-`, max 5 MB) vengono salvati in `uploads/certificati/` (**fuori** da `app/static/`). La rotta `/certificato/<id_cliente>` verifica lato server l'identità e consente il download esclusivamente al cliente proprietario o al ruolo `amministratore` (restituendo `403 Forbidden` a qualsiasi altro utente).

---


## Struttura del progetto

```text
circolo_sportivo/
├── run.py                    # Avvio server di sviluppo
├── config.py                 # Configurazione da .env (DB, upload, SMTP)
├── requirements.txt          # Dipendenze Python (incl. qrcode[pil])
├── .env.example              # Template variabili d'ambiente
├── .gitignore                # Esclude .env, venv/, __pycache__/, uploads/
├── scripts/
│   └── init_passwords.py     # Inizializza hash bcrypt sugli utenti seed
├── uploads/
│   └── certificati/          # Certificati PDF protetti (fuori da static/)
└── app/
    ├── __init__.py           # Application factory, CSRF, filtri Jinja
    ├── extensions.py         # Istanza SQLAlchemy, Bcrypt, LoginManager
    ├── models.py             # Modelli ORM mappati sullo schema PostgreSQL
    ├── booking_rules.py      # Regole pure di calcolo tariffe e fasce
    ├── services.py           # QR Code Base64, smtplib con fallback, PDF upload
    ├── utils.py              # Decoratore @ruolo_richiesto e url_sicuro
    ├── blueprints/           # main, auth, prenotazioni, corsi_tornei, staff, admin
    ├── templates/            # Template Jinja2 (Bootstrap 5 + Leaflet)
    └── static/
        ├── css/style.css     # Palette Fabbrico 1970 (#14532d, #059669, #1f2937)
        └── img/              # logo_fabbrico.png, tennis_fabbrico.jpg, padel_fabbrico.jpg
```

---

## Guida all'avvio

```bash
# 1. Crea e attiva l'ambiente virtuale
python -m venv venv
venv\Scripts\activate            # Windows   (Linux/macOS: source venv/bin/activate)
pip install -r requirements.txt

# 2. Configura le variabili d'ambiente (.env NON va su Git)
copy .env.example .env           # Linux/macOS: cp .env.example .env
# Modifica .env inserendo DATABASE_URL (o DB_*), SECRET_KEY e opzionalmente SMTP_*

# 3. Assicurati che il database PostgreSQL `circolo_sportivo` sia avviato e popolato
# 4. Genera gli hash bcrypt per gli utenti di prova (default: password123)
python scripts/init_passwords.py

# 5. Avvia il server Flask
python run.py                    # http://127.0.0.1:5000
```

---

## Dichiarazione sull'uso degli strumenti AI

Durante lo sviluppo di questo progetto sono stati utilizzati strumenti di intelligenza artificiale generativa (assistenti di programmazione e generazione immagini) come supporto alla progettazione architetturale, alla scrittura e revisione di moduli Flask/SQLAlchemy, al debugging delle query e alla creazione degli asset grafici del circolo (`logo_fabbrico.png`, `tennis_fabbrico.jpg`, `padel_fabbrico.jpg`). Tutte le scelte di modello dati, i vincoli di integrità PostgreSQL, la logica di sicurezza (controllo accessi, CSRF, transazioni atomiche) e i test end-to-end sulle rotte sono stati verificati, integrati e collaudati direttamente sul codice e sul database reale.
