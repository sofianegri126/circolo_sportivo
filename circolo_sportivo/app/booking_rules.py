"""
Regole di business delle prenotazioni:
  - Fasce orarie (09:00 - 22:00, durata 1-3 ore)
  - Calcolo automatico servizi di campo (riscaldamento invernale su coperto,
    illuminazione interna inclusa su coperto, illuminazione esterna su scoperti
    tramite orario tramonto/meteo Open-Meteo per Fabbrico con fallback locale)
  - Calcolo importi e divisione quote in Decimal
"""
import json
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
