"""
Regole di business delle prenotazioni:
  - Fasce orarie (09:00 - 22:00, durata 1-3 ore)
  - Calcolo automatico servizi di campo (riscaldamento invernale su coperto,
    illuminazione interna inclusa su coperto, illuminazione esterna su scoperti
    tramite orario tramonto/meteo Open-Meteo per Fabbrico con fallback locale)
  - Calcolo importi e divisione quote in Decimal
"""
import json
import re
import urllib.request
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal

# ---- Parametri del circolo (modificabili in un solo punto) ----
ORA_APERTURA = 9            # primo slot: 09:00
ORA_CHIUSURA = 22           # ultimo slot termina alle 22:00
DURATA_MAX_ORE = 3          # durata massima prenotazione (1-3 ore)
DURATE_CONSENTITE = (Decimal("1"), Decimal("2"), Decimal("3"))
GIORNI_ANTICIPO_MAX = 60    # si prenota al massimo 60 giorni in anticipo
MAX_INVITATI = 3            # oltre all'organizzatore (4 giocatori in totale)
EXTRA_LUCE = Decimal("3.00")            # supplemento illuminazione su campi scoperti
EXTRA_RISCALDAMENTO = Decimal("4.00")   # supplemento riscaldamento su campo coperto (Ott-Mar)

CENTESIMO = Decimal("0.01")

# Coordinate ufficiali Fabbrico (RE) per Open-Meteo
FABBRICO_LAT = 44.87
FABBRICO_LON = 10.80
MESI_RISCALDAMENTO = frozenset({10, 11, 12, 1, 2, 3})

# Codici meteo WMO (Open-Meteo) associati a maltempo / scarsa visibilita'
CODICI_METEO_SCARSA_VISIBILITA = frozenset({
    45, 48,             # nebbia
    55, 57,             # pioviggine fitta
    63, 65, 67,         # pioggia moderata/forte
    73, 75, 77,         # neve
    81, 82, 85, 86,     # rovesci intensi
    95, 96, 99,         # temporali
})

# Fallback tabellare mensile dell'ora media del tramonto a Fabbrico (Europe/Rome)
TRAMONTO_MENSILE_FABBRICO = {
    1: time(17, 0),
    2: time(17, 45),
    3: time(18, 25),
    4: time(20, 0),
    5: time(20, 40),
    6: time(21, 5),
    7: time(21, 0),
    8: time(20, 20),
    9: time(19, 25),
    10: time(18, 25),
    11: time(16, 50),
    12: time(16, 35),
}

# Cache giornaliera in memoria delle risposte Open-Meteo
_METEO_CACHE: dict[date, dict] = {}


def ore_slot():
    """Ore di inizio prenotabili: 9, 10, ..., 21."""
    return list(range(ORA_APERTURA, ORA_CHIUSURA))


def ore_slot_str():
    """Chiavi orarie formattate 'HH:00' per il tabellone: '09:00', ..., '21:00'."""
    return [f"{h:02d}:00" for h in ore_slot()]


def parse_ora_inizio(valore) -> time | None:
    """Converte '10', 10 o '10:30' in datetime.time (None se non valido)."""
    if isinstance(valore, time):
        return valore
    if isinstance(valore, int):
        if 0 <= valore <= 23:
            return time(valore, 0)
        return None
    testo = str(valore or "").strip()
    if not testo:
        return None
    if ":" in testo:
        parti = testo.split(":", 1)
        try:
            hh, mm = int(parti[0]), int(parti[1])
            if 0 <= hh <= 23 and mm in (0, 30):
                return time(hh, mm)
        except ValueError:
            return None
        return None
    try:
        hh = int(testo)
        if 0 <= hh <= 23:
            return time(hh, 0)
    except ValueError:
        return None
    return None


def parse_durata(valore) -> Decimal | None:
    """Converte '1', '1.5', '1,5', '2', '3' in Decimal ammesso (None se non valido)."""
    if valore is None:
        return None
    try:
        dec = Decimal(str(valore).strip().replace(",", ".")).normalize()
    except Exception:
        return None
    for d in DURATE_CONSENTITE:
        if dec == d:
            return d
    return None


def calcola_ora_fine(t_inizio: time, durata_ore: Decimal) -> time:
    """Restituisce l'ora di fine (solo su fasce gia' validate <= ORA_CHIUSURA)."""
    minuti = int((Decimal(str(durata_ore)) * 60).to_integral_value(ROUND_HALF_UP))
    dt = datetime.combine(date.today(), t_inizio) + timedelta(minutes=minuti)
    return dt.time()


def fascia_valida(ora_inizio, durata_ore):
    """True se la fascia sta dentro l'orario di apertura (09:00-22:00) e durata ammessa."""
    t_inizio = parse_ora_inizio(ora_inizio)
    dur = parse_durata(durata_ore)
    if t_inizio is None or dur is None:
        return False
    start_min = t_inizio.hour * 60 + t_inizio.minute
    dur_min = int((dur * 60).to_integral_value(ROUND_HALF_UP))
    return (
        ORA_APERTURA * 60 <= start_min
        and start_min + dur_min <= ORA_CHIUSURA * 60
    )


def _to_time(valore) -> time:
    """Converte int (ora intera), stringa 'HH:MM' o datetime.time in datetime.time."""
    if isinstance(valore, time):
        return valore
    t = parse_ora_inizio(valore)
    if t is not None:
        return t
    return time(int(valore), 0)


def ottieni_meteo_fabbrico(data_prenotazione: date) -> dict:
    """Interroga Open-Meteo per Fabbrico (44.87, 10.80) con cache giornaliera
    e fallback tabellare mensile in caso di assenza di rete, timeout o date lontane."""
    if data_prenotazione in _METEO_CACHE:
        return _METEO_CACHE[data_prenotazione]

    iso = data_prenotazione.isoformat()
    url = (
        f"https://api.open-meteo.com/v1/forecast"
        f"?latitude={FABBRICO_LAT}&longitude={FABBRICO_LON}"
        f"&daily=sunset,weather_code&timezone=Europe%2FRome"
        f"&start_date={iso}&end_date={iso}"
    )

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "CT-Fabbrico-1970/1.0"})
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        daily = payload.get("daily") or {}
        sunsets = daily.get("sunset") or []
        codes = daily.get("weather_code") or []
        if sunsets and sunsets[0]:
            ora_str = sunsets[0].split("T")[1][:5]
            hh, mm = map(int, ora_str.split(":"))
            wcode = int(codes[0]) if codes and codes[0] is not None else None
            risultato = {
                "tramonto": time(hh, mm),
                "weather_code": wcode,
                "fonte": "open_meteo",
            }
            _METEO_CACHE[data_prenotazione] = risultato
            return risultato
    except Exception:
        pass

    return {
        "tramonto": TRAMONTO_MENSILE_FABBRICO[data_prenotazione.month],
        "weather_code": None,
        "fonte": "fallback_mensile",
    }


def calcola_servizi_campo(campo, data_prenotazione: date, ora_inizio, ora_fine) -> dict:
    """Calcola automaticamente illuminazione, riscaldamento e relativi supplementi.

    Regole:
      - Campo coperto: illuminazione interna sempre inclusa (True, supplemento 0 €);
        riscaldamento attivo solo nei mesi Ottobre - Marzo (+EXTRA_RISCALDAMENTO).
      - Campi scoperti: riscaldamento mai disponibile (False, 0 €);
        illuminazione attiva (+EXTRA_LUCE) se la fascia si estende dopo il tramonto
        di Fabbrico o in caso di maltempo/scarsa visibilita' rilevato da Open-Meteo.
    """
    t_inizio = _to_time(ora_inizio)
    t_fine = _to_time(ora_fine)
    coperto = bool(getattr(campo, "coperto", False))

    if coperto:
        riscaldamento = data_prenotazione.month in MESI_RISCALDAMENTO
        costo_luce = Decimal("0.00")
        costo_riscaldamento = EXTRA_RISCALDAMENTO if riscaldamento else Decimal("0.00")
        return {
            "campo_coperto": True,
            "illuminazione": True,
            "illuminazione_inclusa": True,
            "illuminazione_motivo": "Illuminazione interna inclusa automaticamente",
            "riscaldamento": riscaldamento,
            "riscaldamento_motivo": (
                "Attivo: periodo Ottobre - Marzo"
                if riscaldamento
                else "Non attivo: periodo Aprile - Settembre"
            ),
            "tramonto": None,
            "fonte_meteo": None,
            "costo_luce": costo_luce,
            "costo_riscaldamento": costo_riscaldamento,
        }

    meteo = ottieni_meteo_fabbrico(data_prenotazione)
    tramonto = meteo["tramonto"]
    wcode = meteo["weather_code"]
    dopo_tramonto = (t_fine > tramonto) or (t_inizio >= tramonto)
    maltempo = wcode in CODICI_METEO_SCARSA_VISIBILITA if wcode is not None else False
    illuminazione = dopo_tramonto or maltempo

    if dopo_tramonto:
        motivo_luce = f"Attiva (dopo il tramonto delle {tramonto.strftime('%H:%M')})"
    elif maltempo:
        motivo_luce = "Attiva (condizioni meteo con scarsa visibilità)"
    else:
        motivo_luce = f"Non necessaria (luce diurna · tramonto alle {tramonto.strftime('%H:%M')})"

    return {
        "campo_coperto": False,
        "illuminazione": illuminazione,
        "illuminazione_inclusa": False,
        "illuminazione_motivo": motivo_luce,
        "riscaldamento": False,
        "riscaldamento_motivo": None,
        "tramonto": tramonto.strftime("%H:%M"),
        "fonte_meteo": meteo["fonte"],
        "costo_luce": EXTRA_LUCE if illuminazione else Decimal("0.00"),
        "costo_riscaldamento": Decimal("0.00"),
    }


def calcola_quota_campo(tariffa_oraria, durata_ore, campo=None, socio: bool = True) -> Decimal:
    """Calcola la quota base oraria del campo (tariffa oraria x ore)."""
    dur = Decimal(str(durata_ore))
    return (Decimal(tariffa_oraria) * dur).quantize(CENTESIMO, rounding=ROUND_HALF_UP)


def calcola_importo(tariffa_oraria, durata_ore, extra_luce=False, extra_riscaldamento=False):
    """importo = tariffa oraria x ore + supplementi (compatibilita' con calcolo diretto)."""
    importo = Decimal(tariffa_oraria) * Decimal(str(durata_ore))
    if extra_luce:
        importo += EXTRA_LUCE
    if extra_riscaldamento:
        importo += EXTRA_RISCALDAMENTO
    return importo.quantize(CENTESIMO, rounding=ROUND_HALF_UP)


def calcola_importo_con_servizi(
    tariffa_oraria,
    durata_ore,
    servizi: dict,
    campo=None,
    socio: bool = True,
) -> Decimal:
    """Calcola l'importo totale ufficiale usando il dizionario restituito da calcola_servizi_campo()."""
    importo = (
        calcola_quota_campo(tariffa_oraria, durata_ore, campo=campo, socio=socio)
        + servizi["costo_luce"]
        + servizi["costo_riscaldamento"]
    )
    return importo.quantize(CENTESIMO, rounding=ROUND_HALF_UP)


def dividi_quota(importo_totale, n_partecipanti):
    """Divide l'importo tra i partecipanti lavorando in centesimi interi."""
    centesimi = int((Decimal(importo_totale) * 100).to_integral_value(ROUND_HALF_UP))
    base, resto = divmod(centesimi, n_partecipanti)
    return Decimal(base + resto) / 100, Decimal(base) / 100


def parse_data(testo):
    """'2026-12-03' -> date(2026, 12, 3); None se vuoto o non valido."""
    try:
        return date.fromisoformat(testo)
    except (TypeError, ValueError):
        return None


_GIORNI_SETTIMANA_IT = {
    "lunedì": 0, "lunedi": 0, "lun": 0,
    "martedì": 1, "martedi": 1, "mar": 1,
    "mercoledì": 2, "mercoledi": 2, "mer": 2,
    "giovedì": 3, "giovedi": 3, "gio": 3,
    "venerdì": 4, "venerdi": 4, "ven": 4,
    "sabato": 5, "sab": 5,
    "domenica": 6, "dom": 6,
}
_REGEX_GIORNI_IT = re.compile(
    r"\b(" + "|".join(_GIORNI_SETTIMANA_IT.keys()) + r")\b",
    re.IGNORECASE,
)
_REGEX_FASCIA_ORARIA = re.compile(r"(\d{1,2}):(\d{2})\s*[–—-]\s*(\d{1,2}):(\d{2})")
_REGEX_ORA_SINGOLA = re.compile(r"\b(\d{1,2}):(\d{2})\b")


def _intervalli_si_sovrappongono(a_inizio: time, a_fine: time, b_inizio: time, b_fine: time) -> bool:
    """True se due intervalli semiaperti [inizio, fine) sullo stesso giorno si sovrappongono."""
    return a_inizio < b_fine and b_inizio < a_fine


def _parse_orario_corso(corso, campi) -> tuple[set[int], time, time, list[int]] | None:
    """Estrae (giorni_settimana, ora_inizio, ora_fine, id_campi) da un record Corso."""
    testo = (corso.giorni_orari_abituali or "").strip()
    if not testo:
        return None
    testo_low = testo.lower()

    giorni = {_GIORNI_SETTIMANA_IT[m.group(1).lower()] for m in _REGEX_GIORNI_IT.finditer(testo_low)}
    if not giorni:
        return None

    m_range = _REGEX_FASCIA_ORARIA.search(testo)
    if m_range:
        h1, m1, h2, m2 = map(int, m_range.groups())
        if not (0 <= h1 <= 23 and 0 <= m1 <= 59 and 0 <= h2 <= 23 and 0 <= m2 <= 59):
            return None
        ora_inizio = time(h1, m1)
        ora_fine = time(h2, m2)
    else:
        m_start = _REGEX_ORA_SINGOLA.search(testo)
        if not m_start:
            return None
        h1, m1 = map(int, m_start.groups())
        if not (0 <= h1 <= 23 and 0 <= m1 <= 59):
            return None
        ora_inizio = time(h1, m1)
        durata_min = int(corso.durata_minuti or 60)
        ora_fine = (datetime.combine(date.today(), ora_inizio) + timedelta(minutes=durata_min)).time()

    if ora_fine <= ora_inizio:
        return None

    campi_match = [c.id_campo for c in campi if c.nome_campo and c.nome_campo.lower() in testo_low]
    if not campi_match:
        candidati = [c for c in campi if c.tipologia == corso.disciplina]
        if "coperto" in testo_low:
            coperti = [c for c in candidati if c.coperto]
            if coperti:
                candidati = coperti
        elif "scoperto" in testo_low:
            scoperti = [c for c in candidati if not c.coperto]
            if scoperti:
                candidati = scoperti
        campi_match = [c.id_campo for c in candidati]

    if not campi_match:
        return None
    return giorni, ora_inizio, ora_fine, campi_match


def _corsi_attivi_per_data(data_selezionata: date, campi) -> list[tuple[object, int, time, time]]:
    """Restituisce tutte le occorrenze (corso, id_campo, ora_inizio, ora_fine) attive nella data."""
    from app.models import Corso

    corsi = (
        Corso.query
        .filter(
            Corso.data_inizio <= data_selezionata,
            Corso.data_fine >= data_selezionata,
        )
        .order_by(Corso.id_corso)
        .all()
    )
    weekday = data_selezionata.weekday()
    occorrenze = []
    for corso in corsi:
        parsed = _parse_orario_corso(corso, campi)
        if parsed is None:
            continue
        giorni, ora_inizio, ora_fine, id_campi = parsed
        if weekday not in giorni:
            continue
        for id_campo in id_campi:
            occorrenze.append((corso, id_campo, ora_inizio, ora_fine))
    return occorrenze


def _slot_base(stato="libero", etichetta="Libero", dettaglio=None, id_prenotazione=None, id_corso=None) -> dict:
    return {
        "stato": stato,
        "etichetta": etichetta,
        "dettaglio": dettaglio,
        "id_prenotazione": id_prenotazione,
        "id_corso": id_corso,
    }


def get_stato_tabellone(data_selezionata: date, current_user=None, campi=None) -> dict[tuple[int, str], dict]:
    """Costruisce la mappa completa (id_campo, 'HH:00') -> stato occupazione per `data_selezionata`.

    Fonti di occupazione considerate su tutto l'intervallo [ora_inizio, ora_fine):
      1. Manutenzione campo -> 'manutenzione'
      2. Prenotazioni attive (stato_pagamento != 'annullato') ->
         'torneo', 'corso' (se lezione legata a corso), 'occupato' (lezione individuale o altri),
         oppure 'tua_prenotazione' (se titolare o invitato)
      3. Corsi attivi nel periodo [data_inizio, data_fine] e giorno della settimana -> 'corso'
      4. Partite di torneo programmate nella data -> 'torneo'
    """
    from sqlalchemy import func
    from sqlalchemy.orm import joinedload, selectinload
    from app.models import Campo, PartitaTorneo, PrenotazioneCampo

    if campi is None:
        campi = Campo.query.order_by(Campo.id_campo).all()

    slot_ore = ore_slot()
    tabellone: dict[tuple[int, str], dict] = {}
    for c in campi:
        for h in slot_ore:
            ora_str = f"{h:02d}:00"
            if not c.prenotabile:
                tabellone[(c.id_campo, ora_str)] = _slot_base(
                    stato="manutenzione",
                    etichetta="Manutenzione",
                    dettaglio=f"{c.nome_campo} in manutenzione",
                )
            else:
                tabellone[(c.id_campo, ora_str)] = _slot_base()

    mio_id = (
        current_user.id_utente
        if current_user is not None and getattr(current_user, "is_authenticated", False)
        else None
    )

    prenotazioni = (
        PrenotazioneCampo.query
        .options(
            joinedload(PrenotazioneCampo.corso),
            selectinload(PrenotazioneCampo.partecipanti),
        )
        .filter(
            PrenotazioneCampo.data == data_selezionata,
            PrenotazioneCampo.stato_pagamento != "annullato",
        )
        .all()
    )

    for p in prenotazioni:
        invitati_ids = {pa.id_cliente for pa in p.partecipanti}
        is_mia = mio_id is not None and (p.id_utente == mio_id or mio_id in invitati_ids)
        for h in slot_ore:
            ora_str = f"{h:02d}:00"
            chiave = (p.id_campo, ora_str)
            if chiave not in tabellone or tabellone[chiave]["stato"] == "manutenzione":
                continue
            slot_inizio = time(h, 0)
            slot_fine = time(h + 1, 0)
            if not _intervalli_si_sovrappongono(p.ora_inizio, p.ora_fine, slot_inizio, slot_fine):
                continue

            if p.tipo_prenotazione == "torneo":
                tabellone[chiave] = _slot_base(
                    stato="torneo",
                    etichetta="Torneo",
                    dettaglio="Torneo sociale",
                    id_prenotazione=p.id_prenotazione,
                )
            elif p.tipo_prenotazione == "lezione" and p.id_corso is not None:
                titolo_corso = p.corso.titolo if p.corso else "Corso"
                tabellone[chiave] = _slot_base(
                    stato="corso",
                    etichetta="Corso",
                    dettaglio=titolo_corso,
                    id_prenotazione=p.id_prenotazione,
                    id_corso=p.id_corso,
                )
            elif p.tipo_prenotazione == "lezione":
                tabellone[chiave] = _slot_base(
                    stato="occupato",
                    etichetta="Occupato",
                    dettaglio="Lezione staff",
                    id_prenotazione=p.id_prenotazione,
                )
            elif is_mia:
                tabellone[chiave] = _slot_base(
                    stato="tua_prenotazione",
                    etichetta="Tua prenotazione",
                    dettaglio="La tua prenotazione",
                    id_prenotazione=p.id_prenotazione,
                )
            else:
                tabellone[chiave] = _slot_base(
                    stato="occupato",
                    etichetta="Occupato",
                    dettaglio="Campo prenotato",
                    id_prenotazione=p.id_prenotazione,
                )

    for corso, id_campo, c_inizio, c_fine in _corsi_attivi_per_data(data_selezionata, campi):
        for h in slot_ore:
            ora_str = f"{h:02d}:00"
            chiave = (id_campo, ora_str)
            if chiave not in tabellone or tabellone[chiave]["stato"] != "libero":
                continue
            if _intervalli_si_sovrappongono(c_inizio, c_fine, time(h, 0), time(h + 1, 0)):
                tabellone[chiave] = _slot_base(
                    stato="corso",
                    etichetta="Corso",
                    dettaglio=corso.titolo,
                    id_corso=corso.id_corso,
                )

    partite = (
        PartitaTorneo.query
        .options(joinedload(PartitaTorneo.torneo))
        .filter(
            PartitaTorneo.id_campo.isnot(None),
            PartitaTorneo.data_ora_programmata.isnot(None),
        )
        .all()
    )
    for pt in partite:
        dt = pt.data_ora_programmata
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        if dt.date() != data_selezionata:
            continue
        m_inizio = dt.time()
        m_fine = (dt + timedelta(minutes=90)).time()
        nome_torneo = pt.torneo.nome_torneo if pt.torneo else "Torneo"
        for h in slot_ore:
            ora_str = f"{h:02d}:00"
            chiave = (pt.id_campo, ora_str)
            if chiave not in tabellone or tabellone[chiave]["stato"] != "libero":
                continue
            if _intervalli_si_sovrappongono(m_inizio, m_fine, time(h, 0), time(h + 1, 0)):
                tabellone[chiave] = _slot_base(
                    stato="torneo",
                    etichetta="Torneo",
                    dettaglio=nome_torneo,
                )

    return tabellone


def verifica_disponibilita_slot(
    campo,
    data_selezionata: date,
    t_inizio: time,
    t_fine: time,
    exclude_corso_id: int | None = None,
) -> tuple[bool, str | None, str]:
    """Verifica anti-collisione su [t_inizio, t_fine) contro manutenzione, prenotazioni, corsi e tornei."""
    from sqlalchemy import func
    from sqlalchemy.orm import joinedload
    from app.models import Campo, PartitaTorneo, PrenotazioneCampo

    if campo is None:
        return False, "Campo inesistente.", "occupato"
    if not campo.prenotabile:
        return False, f"{campo.nome_campo} non è prenotabile (in manutenzione).", "manutenzione"

    prenotazioni = (
        PrenotazioneCampo.query
        .options(joinedload(PrenotazioneCampo.corso))
        .filter(
            PrenotazioneCampo.id_campo == campo.id_campo,
            PrenotazioneCampo.data == data_selezionata,
            PrenotazioneCampo.stato_pagamento != "annullato",
        )
        .all()
    )
    for p in prenotazioni:
        if _intervalli_si_sovrappongono(p.ora_inizio, p.ora_fine, t_inizio, t_fine):
            if p.tipo_prenotazione == "torneo":
                return False, "Campo occupato da un torneo in questa fascia oraria.", "torneo"
            if p.tipo_prenotazione == "lezione" and p.id_corso is not None:
                titolo = p.corso.titolo if p.corso else "Corso"
                return False, f"Campo occupato da un corso ({titolo}) in questa fascia oraria.", "corso"
            if p.tipo_prenotazione == "lezione":
                return False, "Campo occupato da una lezione dello staff in questa fascia oraria.", "occupato"
            return False, "Campo già prenotato in questa fascia oraria.", "occupato"

    campi_tutti = Campo.query.order_by(Campo.id_campo).all()
    for corso, id_campo, c_inizio, c_fine in _corsi_attivi_per_data(data_selezionata, campi_tutti):
        if id_campo != campo.id_campo:
            continue
        if exclude_corso_id is not None and corso.id_corso == exclude_corso_id:
            continue
        if _intervalli_si_sovrappongono(c_inizio, c_fine, t_inizio, t_fine):
            return False, f"Campo occupato da un corso ({corso.titolo}) in questa fascia oraria.", "corso"

    partite = (
        PartitaTorneo.query
        .options(joinedload(PartitaTorneo.torneo))
        .filter(
            PartitaTorneo.id_campo == campo.id_campo,
            PartitaTorneo.data_ora_programmata.isnot(None),
        )
        .all()
    )
    for pt in partite:
        dt = pt.data_ora_programmata
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        if dt.date() != data_selezionata:
            continue
        m_inizio = dt.time()
        m_fine = (dt + timedelta(minutes=90)).time()
        if _intervalli_si_sovrappongono(m_inizio, m_fine, t_inizio, t_fine):
            nome_torneo = pt.torneo.nome_torneo if pt.torneo else "Torneo"
            return False, f"Campo occupato da una partita di torneo ({nome_torneo}) in questa fascia oraria.", "torneo"

    return True, None, "libero"
