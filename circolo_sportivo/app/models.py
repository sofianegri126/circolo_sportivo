"""
Modelli SQLAlchemy: mappano le 14 tabelle GIA' ESISTENTI in PostgreSQL.

Regole importanti:
  * NON si usa db.create_all(): lo schema e' gestito dallo script SQL.
  * I tipi ENUM esistono gia' nel DB -> create_type=False, cosi' SQLAlchemy
    li usa senza tentare di ricrearli.
  * I valori degli ENUM sono semplici stringhe Python (es. 'cliente').
  * Gli importi sono Numeric -> in Python diventano Decimal (mai float per i soldi).
"""
from datetime import date

from flask_login import UserMixin
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import ENUM

from app.extensions import bcrypt, db


def pg_enum(nome_tipo, *valori):
    """Crea un ENUM PostgreSQL GIA' esistente nel DB (create_type=False)."""
    return ENUM(*valori, name=nome_tipo, create_type=False)


# I nomi (name=...) devono coincidere con i CREATE TYPE dello schema SQL.
RUOLO_UTENTE = pg_enum("ruolo_utente", "cliente", "staff_tecnico", "amministratore")
TIPOLOGIA_CAMPO = pg_enum("tipologia_campo", "tennis", "padel")
STATO_CAMPO = pg_enum("stato_campo", "disponibile", "in_manutenzione")
TIPO_PRENOTAZIONE = pg_enum("tipo_prenotazione", "partita_libera", "lezione", "torneo")
STATO_PAGAMENTO_PRENOTAZIONE = pg_enum(
    "stato_pagamento_prenotazione", "in_attesa", "pagato", "annullato")
METODO_PAGAMENTO = pg_enum("metodo_pagamento", "crediti", "segreteria", "carta")
LIVELLO_CORSO = pg_enum("livello_corso", "principiante", "agonista", "under")
DISCIPLINA = pg_enum("disciplina", "tennis", "padel")
STATO_PAGAMENTO_ISCRIZIONE = pg_enum("stato_pagamento_iscrizione", "in_attesa", "pagato")
TIPO_GARA = pg_enum("tipo_gara", "singolo", "doppio")
TURNO_TORNEO = pg_enum("turno_torneo", "ottavi", "quarti", "semifinale", "finale")
STATO_MATCH = pg_enum("stato_match", "programmata", "in_corso", "conclusa")
TIPO_CERTIFICATO = pg_enum("tipo_certificato", "agonistico", "non_agonistico")
RUOLO_TECNICO = pg_enum("ruolo_tecnico", "maestro", "preparatore_atletico")
RUOLO_SEGRETERIA = pg_enum("ruolo_segreteria", "direzione", "segreteria", "superadmin")
TIPOLOGIA_TESSERAMENTO = pg_enum(
    "tipologia_tesseramento", "socio_ordinario", "socio_agonista", "non_socio")
STATO_INVITO = pg_enum("stato_invito", "in_attesa", "accettato", "rifiutato")
CATEGORIA_DOCUMENTO = pg_enum(
    "categoria_documento", "regolamento", "modulistica", "privacy", "safeguarding")
CATEGORIA_NEWS = pg_enum("categoria_news", "news", "torneo_sociale", "open_day", "altro")


# =====================================================================
# UTENTI: superclasse + 3 sottoclassi ISA
# =====================================================================
class Utente(UserMixin, db.Model):
    """Superclasse: contiene credenziali e ruolo. E' l'oggetto che Flask-Login
    conserva in sessione. UserMixin fornisce is_authenticated, is_active, ..."""
    __tablename__ = "utente"

    id_utente = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.Text, nullable=False)
    cognome = db.Column(db.Text, nullable=False)
    email = db.Column(db.Text, nullable=False, unique=True)
    telefono = db.Column(db.Text)
    ruolo = db.Column(RUOLO_UTENTE, nullable=False, default="cliente")
    password = db.Column(db.Text, nullable=False)  # contiene l'HASH bcrypt

    # Relazioni 1-a-1 verso le sottoclassi (al massimo una e' valorizzata)
    cliente = db.relationship("Cliente", back_populates="utente", uselist=False,
                              passive_deletes=True)
    staff = db.relationship("StaffTecnico", back_populates="utente", uselist=False,
                            passive_deletes=True)
    amministratore = db.relationship("Amministratore", back_populates="utente",
                                     uselist=False, passive_deletes=True)

    def get_id(self):
        # Flask-Login cerca "id" di default: la nostra PK si chiama id_utente.
        return str(self.id_utente)

    @property
    def nome_completo(self):
        return f"{self.nome} {self.cognome}"

    def imposta_password(self, password_in_chiaro):
        """Calcola l'hash bcrypt (con salt casuale incluso) e lo salva."""
        self.password = bcrypt.generate_password_hash(password_in_chiaro).decode("utf-8")

    def verifica_password(self, password_in_chiaro):
        """True se la password corrisponde all'hash salvato.

        Se nel DB c'e' un valore che non e' un hash bcrypt valido (es. un
        segnaposto del seed) bcrypt solleva ValueError: lo trattiamo come
        'password errata' invece di far crollare il server.
        """
        try:
            return bcrypt.check_password_hash(self.password, password_in_chiaro)
        except ValueError:
            return False

    def __repr__(self):
        return f"<Utente {self.id_utente} {self.email} ({self.ruolo})>"


class Cliente(db.Model):
    """Sottoclasse ISA: la PK e' anche FK verso utente (ON DELETE CASCADE)."""
    __tablename__ = "cliente"

    id_utente = db.Column(db.Integer, db.ForeignKey("utente.id_utente", ondelete="CASCADE"),
                          primary_key=True)
    data_nascita = db.Column(db.Date)
    certificato_medico_scadenza = db.Column(db.Date)
    tipo_certificato = db.Column(TIPO_CERTIFICATO)
    certificato_promemoria_inviato_il = db.Column(db.Date, nullable=True)
    notifica_certificato_pendente = db.Column(db.Boolean, nullable=False, default=False)
    notifica_certificato_inviata_il = db.Column(db.DateTime, nullable=True)
    numero_tessera_fitp = db.Column(db.Text)
    codice_fiscale = db.Column(db.String(16), unique=True)
    classifica_fitp = db.Column(db.Text)
    consenso_privacy = db.Column(db.Boolean, nullable=False, default=False)

    utente = db.relationship("Utente", back_populates="cliente")
    tesseramenti = db.relationship("Tesseramento", back_populates="cliente")
    movimenti = db.relationship("MovimentoCredito", back_populates="cliente")
    iscrizioni = db.relationship("IscrizioneCorso", back_populates="cliente")

    # ---- Regole di business legate al cliente ----
    def saldo_crediti(self):
        """Il saldo NON e' salvato: e' sempre la somma dei movimenti (ricariche
        positive, spese negative). Cosi' non puo' andare fuori sincrono."""
        totale = (db.session.query(func.coalesce(func.sum(MovimentoCredito.importo), 0))
                  .filter(MovimentoCredito.id_cliente == self.id_utente)
                  .scalar())
        return totale

    def tesseramento_attivo(self, giorno=None):
        """Tesseramento da socio pagato e non scaduto alla data indicata (o None).
        Serve per decidere se applicare la tariffa socio o non socio."""
        giorno = giorno or date.today()
        return (Tesseramento.query
                .filter(Tesseramento.id_cliente == self.id_utente,
                        Tesseramento.tipologia != "non_socio",
                        Tesseramento.data_pagamento.isnot(None),
                        Tesseramento.scadenza >= giorno)
                .order_by(Tesseramento.scadenza.desc())
                .first())

    def ha_certificato_valido(self, data_riferimento=None) -> bool:
        """True solo se il file PDF e' caricato e la scadenza >= data_riferimento."""
        from app.services import certificato_esiste

        rif = data_riferimento or date.today()
        return bool(
            certificato_esiste(self.id_utente)
            and self.certificato_medico_scadenza is not None
            and self.certificato_medico_scadenza >= rif
        )

    def certificato_valido(self, giorno=None) -> bool:
        """Alias retrocompatibile di ha_certificato_valido()."""
        return self.ha_certificato_valido(giorno)

    def giorni_alla_scadenza_certificato(self, data_riferimento=None):
        """Giorni mancanti alla scadenza del certificato (None se data non impostata)."""
        if self.certificato_medico_scadenza is None:
            return None
        rif = data_riferimento or date.today()
        return (self.certificato_medico_scadenza - rif).days

    def certificato_in_scadenza(self, giorni: int = 30, data_riferimento=None) -> bool:
        """True se il certificato e' valido alla data di riferimento e scade entro `giorni` giorni."""
        rif = data_riferimento or date.today()
        residui = self.giorni_alla_scadenza_certificato(rif)
        return bool(
            self.ha_certificato_valido(rif)
            and residui is not None
            and 0 <= residui <= giorni
        )


class StaffTecnico(db.Model):
    """Sottoclasse ISA: maestri, istruttori, preparatori atletici."""
    __tablename__ = "staff_tecnico"

    id_utente = db.Column(db.Integer, db.ForeignKey("utente.id_utente", ondelete="CASCADE"),
                          primary_key=True)
    qualifica_fitp = db.Column(db.Text)
    bio = db.Column(db.Text)
    ruolo_tecnico = db.Column(RUOLO_TECNICO, nullable=False)
    foto_url = db.Column(db.Text)

    utente = db.relationship("Utente", back_populates="staff")
    corsi = db.relationship("Corso", back_populates="istruttore")


class Amministratore(db.Model):
    """Sottoclasse ISA: direzione e segreteria."""
    __tablename__ = "amministratore"

    id_utente = db.Column(db.Integer, db.ForeignKey("utente.id_utente", ondelete="CASCADE"),
                          primary_key=True)
    ruolo_segreteria = db.Column(RUOLO_SEGRETERIA, nullable=False)

    utente = db.relationship("Utente", back_populates="amministratore")
    news = db.relationship("News", back_populates="autore")


# =====================================================================
# CAMPI, CORSI, PRENOTAZIONI
# =====================================================================
class Campo(db.Model):
    __tablename__ = "campo"

    id_campo = db.Column(db.Integer, primary_key=True)
    nome_campo = db.Column(db.Text, nullable=False)
    tipologia = db.Column(TIPOLOGIA_CAMPO, nullable=False)
    coperto = db.Column(db.Boolean, nullable=False, default=False)
    stato = db.Column(STATO_CAMPO, nullable=False, default="disponibile")
    tariffa_oraria_socio = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    tariffa_oraria_non_socio = db.Column(db.Numeric(10, 2), nullable=False, default=0)

    prenotazioni = db.relationship("PrenotazioneCampo", back_populates="campo")

    @property
    def prenotabile(self):
        return self.stato == "disponibile"


class Corso(db.Model):
    __tablename__ = "corso"

    id_corso = db.Column(db.Integer, primary_key=True)
    titolo = db.Column(db.Text, nullable=False)
    livello = db.Column(LIVELLO_CORSO, nullable=False)
    durata_minuti = db.Column(db.Integer, nullable=False)
    posti_disponibili = db.Column(db.Integer, nullable=False)
    id_istruttore = db.Column(db.Integer, db.ForeignKey("staff_tecnico.id_utente",
                                                         ondelete="RESTRICT"), nullable=False)
    disciplina = db.Column(DISCIPLINA, nullable=False)
    data_inizio = db.Column(db.Date, nullable=False)
    data_fine = db.Column(db.Date, nullable=False)
    costo_corso = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    giorni_orari_abituali = db.Column(db.Text)

    istruttore = db.relationship("StaffTecnico", back_populates="corsi")
    iscrizioni = db.relationship("IscrizioneCorso", back_populates="corso")


class PrenotazioneCampo(db.Model):
    """Una riga = una fascia oraria su un campo. Il vincolo EXCLUDE del DB
    impedisce le sovrapposizioni: l'errore arriva come IntegrityError."""
    __tablename__ = "prenotazione_campo"

    id_prenotazione = db.Column(db.Integer, primary_key=True)
    data = db.Column(db.Date, nullable=False)
    ora_inizio = db.Column(db.Time, nullable=False)
    ora_fine = db.Column(db.Time, nullable=False)
    tipo_prenotazione = db.Column(TIPO_PRENOTAZIONE, nullable=False)
    id_utente = db.Column(db.Integer, db.ForeignKey("utente.id_utente", ondelete="RESTRICT"),
                          nullable=False)
    id_campo = db.Column(db.Integer, db.ForeignKey("campo.id_campo", ondelete="RESTRICT"),
                         nullable=False)
    importo_totale = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    stato_pagamento = db.Column(STATO_PAGAMENTO_PRENOTAZIONE, nullable=False,
                                default="in_attesa")
    extra_luce = db.Column(db.Boolean, nullable=False, default=False)
    extra_riscaldamento = db.Column(db.Boolean, nullable=False, default=False)
    id_corso = db.Column(db.Integer, db.ForeignKey("corso.id_corso", ondelete="RESTRICT"))
    metodo_pagamento = db.Column(METODO_PAGAMENTO)
    id_maestro = db.Column(db.Integer, db.ForeignKey("staff_tecnico.id_utente",
                                                      ondelete="RESTRICT"))

    utente = db.relationship("Utente", foreign_keys=[id_utente])
    campo = db.relationship("Campo", back_populates="prenotazioni")
    corso = db.relationship("Corso", foreign_keys=[id_corso])
    maestro = db.relationship("StaffTecnico", foreign_keys=[id_maestro])
    partecipanti = db.relationship("PartecipantePrenotazione", back_populates="prenotazione")

    @property
    def annullata(self):
        return self.stato_pagamento == "annullato"


class PartecipantePrenotazione(db.Model):
    """Tabella di associazione prenotazione <-> clienti invitati (PK composta)."""
    __tablename__ = "partecipante_prenotazione"

    id_prenotazione = db.Column(db.Integer, db.ForeignKey("prenotazione_campo.id_prenotazione",
                                                           ondelete="CASCADE"), primary_key=True)
    id_cliente = db.Column(db.Integer, db.ForeignKey("cliente.id_utente", ondelete="CASCADE"),
                           primary_key=True)
    stato_invito = db.Column(STATO_INVITO, nullable=False, default="in_attesa")
    quota_individuale = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    pagato = db.Column(db.Boolean, nullable=False, default=False)

    prenotazione = db.relationship("PrenotazioneCampo", back_populates="partecipanti")
    cliente = db.relationship("Cliente")


# =====================================================================
# ECONOMIA: crediti, tesseramenti, iscrizioni ai corsi
# =====================================================================
class MovimentoCredito(db.Model):
    """Registro dei movimenti del borsellino: importo > 0 ricarica, < 0 spesa."""
    __tablename__ = "movimento_credito"

    id_movimento = db.Column(db.Integer, primary_key=True)
    id_cliente = db.Column(db.Integer, db.ForeignKey("cliente.id_utente", ondelete="RESTRICT"),
                           nullable=False)
    data_ora = db.Column(db.DateTime(timezone=True), nullable=False, server_default=func.now())
    importo = db.Column(db.Numeric(10, 2), nullable=False)
    causale = db.Column(db.Text)
    id_prenotazione = db.Column(db.Integer, db.ForeignKey("prenotazione_campo.id_prenotazione",
                                                           ondelete="RESTRICT"))

    cliente = db.relationship("Cliente", back_populates="movimenti")
    prenotazione = db.relationship("PrenotazioneCampo")


class Tesseramento(db.Model):
    __tablename__ = "tesseramento"

    id_tesseramento = db.Column(db.Integer, primary_key=True)
    id_cliente = db.Column(db.Integer, db.ForeignKey("cliente.id_utente", ondelete="RESTRICT"),
                           nullable=False)
    anno_sportivo = db.Column(db.Text, nullable=False)  # es. '2026/2027'
    tipologia = db.Column(TIPOLOGIA_TESSERAMENTO, nullable=False)
    data_pagamento = db.Column(db.Date)
    importo = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    scadenza = db.Column(db.Date)

    cliente = db.relationship("Cliente", back_populates="tesseramenti")


class IscrizioneCorso(db.Model):
    __tablename__ = "iscrizione_corso"

    id_iscrizione = db.Column(db.Integer, primary_key=True)
    id_cliente = db.Column(db.Integer, db.ForeignKey("cliente.id_utente", ondelete="RESTRICT"),
                           nullable=False)
    id_corso = db.Column(db.Integer, db.ForeignKey("corso.id_corso", ondelete="RESTRICT"),
                         nullable=False)
    data_iscrizione = db.Column(db.Date, nullable=False, server_default=func.current_date())
    stato_pagamento = db.Column(STATO_PAGAMENTO_ISCRIZIONE, nullable=False, default="in_attesa")
    note = db.Column(db.String(120))

    cliente = db.relationship("Cliente", back_populates="iscrizioni")
    corso = db.relationship("Corso", back_populates="iscrizioni")


# =====================================================================
# TORNEI
# =====================================================================
class Torneo(db.Model):
    __tablename__ = "torneo"

    id_torneo = db.Column(db.Integer, primary_key=True)
    nome_torneo = db.Column(db.Text, nullable=False)
    edizione = db.Column(db.Text)
    categoria = db.Column(db.Text)
    data_inizio = db.Column(db.Date, nullable=False)
    data_fine = db.Column(db.Date, nullable=False)
    quota_iscrizione = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    regolamento_url = db.Column(db.Text)
    tipo_gara = db.Column(TIPO_GARA, nullable=False)

    partecipazioni = db.relationship("PartecipazioneTorneo", back_populates="torneo")
    partite = db.relationship("PartitaTorneo", back_populates="torneo")


class PartecipazioneTorneo(db.Model):
    """Iscrizione a un torneo: 1 cliente (singolo) o 2 clienti (doppio)."""
    __tablename__ = "partecipazione_torneo"

    id_partecipazione = db.Column(db.Integer, primary_key=True)
    id_cliente1 = db.Column(db.Integer, db.ForeignKey("cliente.id_utente", ondelete="RESTRICT"),
                            nullable=False)
    id_cliente2 = db.Column(db.Integer, db.ForeignKey("cliente.id_utente", ondelete="RESTRICT"))
    id_torneo = db.Column(db.Integer, db.ForeignKey("torneo.id_torneo", ondelete="CASCADE"),
                          nullable=False)

    # Due FK verso la stessa tabella cliente: serve foreign_keys per disambiguare
    cliente1 = db.relationship("Cliente", foreign_keys=[id_cliente1])
    cliente2 = db.relationship("Cliente", foreign_keys=[id_cliente2])
    torneo = db.relationship("Torneo", back_populates="partecipazioni")


class PartitaTorneo(db.Model):
    __tablename__ = "partita_torneo"

    id_partita = db.Column(db.Integer, primary_key=True)
    id_torneo = db.Column(db.Integer, db.ForeignKey("torneo.id_torneo", ondelete="CASCADE"),
                          nullable=False)
    id_campo = db.Column(db.Integer, db.ForeignKey("campo.id_campo", ondelete="SET NULL"))
    turno = db.Column(TURNO_TORNEO, nullable=False)
    data_ora_programmata = db.Column(db.DateTime(timezone=True))
    id_partecipazione_1 = db.Column(db.Integer, db.ForeignKey(
        "partecipazione_torneo.id_partecipazione", ondelete="SET NULL"))
    id_partecipazione_2 = db.Column(db.Integer, db.ForeignKey(
        "partecipazione_torneo.id_partecipazione", ondelete="SET NULL"))
    risultato = db.Column(db.Text)
    stato_match = db.Column(STATO_MATCH, nullable=False, default="programmata")
    id_vincitore = db.Column(db.Integer, db.ForeignKey(
        "partecipazione_torneo.id_partecipazione", ondelete="SET NULL"))
    id_prenotazione = db.Column(db.Integer, db.ForeignKey(
        "prenotazione_campo.id_prenotazione", ondelete="SET NULL"))

    torneo = db.relationship("Torneo", back_populates="partite")
    campo = db.relationship("Campo")
    partecipazione_1 = db.relationship("PartecipazioneTorneo", foreign_keys=[id_partecipazione_1])
    partecipazione_2 = db.relationship("PartecipazioneTorneo", foreign_keys=[id_partecipazione_2])
    vincitore = db.relationship("PartecipazioneTorneo", foreign_keys=[id_vincitore])
    prenotazione = db.relationship("PrenotazioneCampo")


# =====================================================================
# CONTENUTI DEL SITO
# =====================================================================
class DocumentoCircolo(db.Model):
    __tablename__ = "documento_circolo"

    id_documento = db.Column(db.Integer, primary_key=True)
    titolo = db.Column(db.Text, nullable=False)
    categoria = db.Column(CATEGORIA_DOCUMENTO, nullable=False)
    file_pdf_url = db.Column(db.Text, nullable=False)
    data_aggiornamento = db.Column(db.Date, nullable=False, server_default=func.current_date())


class News(db.Model):
    __tablename__ = "news"

    id_news = db.Column(db.Integer, primary_key=True)
    titolo = db.Column(db.Text, nullable=False)
    sottotitolo = db.Column(db.Text)
    contenuto = db.Column(db.Text)
    immagine_url = db.Column(db.Text)
    data_pubblicazione = db.Column(db.DateTime(timezone=True), nullable=False,
                                   server_default=func.now())
    categoria = db.Column(CATEGORIA_NEWS, nullable=False, default="news")
    id_amministratore = db.Column(db.Integer, db.ForeignKey("amministratore.id_utente",
                                                             ondelete="RESTRICT"), nullable=False)

    autore = db.relationship("Amministratore", back_populates="news")
