"""
Hardloop-logboek: commando's voor een Telegram-bot (python-telegram-bot v20+).

Twee trajecten, elk met een eigen opbouwschema en eigen advies:
  duur      duurloop buiten: van run/walk naar 30 min aan één stuk
  interval  loopband: eerst de snelheid terug naar 12,5 km/u, dan meer herhalingen

Commando's
  /loop <invoer>       training vastleggen
  /ochtend <0-10>      pijnscore van de ochtend na de laatste training
  /vorige              laatste trainingen tonen
  /volgende            advies voor beide trajecten, met keuzeknoppen
  /stap <traject> <nr> zelf je volgende stap kiezen (bv. /stap interval 3)
  /schema              beide schema's tonen
  /loophulp            uitleg en voorbeelden

Voorbeelden
  /loop interval 4x(2l+2w) 6/9.5kmh hr=110/124 pijn=0
  /loop band 6/10kmh hr=118 pijn=0             (patroon van gekozen stap)
  /loop duur 3x(2w+2l) hr=120/135 pijn=1      (duur = standaard buiten)
  /loop duur 20min 3.1km hr=142/151 zone=2 pijn=1

Omgevingsvariabelen
  HARDLOPEN_DB       PostgreSQL-verbinding
  HARDLOPEN_CHAT_ID  (optioneel) jouw chat-id; de bot reageert dan alleen op jou
  HARDLOPEN_ZONES    (optioneel) bovengrenzen zone 1-4; standaard 125,137,148,160
"""

from __future__ import annotations

import asyncio
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

# --------------------------------------------------------------------------
# Schema's. Pas ze gerust aan (bijvoorbeeld in overleg met je fysio).
# --------------------------------------------------------------------------
# Duurloop buiten: (herhalingen, wandel_min, loop_min)
DUUR_SCHEMA: list[tuple[int, float, float]] = [
    (2, 2, 2),    # 1: 4 min lopen
    (3, 2, 2),    # 2: 6 min
    (3, 1, 3),    # 3: 9 min
    (2, 1, 5),    # 4: 10 min
    (1, 0, 10),   # 5: 10 min aan één stuk
    (1, 0, 12),   # 6
    (1, 0, 15),   # 7
    (1, 0, 18),   # 8
    (1, 0, 20),   # 9
    (1, 0, 25),   # 10
    (1, 0, 30),   # 11
]

# Interval loopband: (herhalingen, werk_min, km/u), met steeds 2 min wandelen ertussen.
# Eerst de snelheid terug (0,5 km/u per stap), daarna pas meer volume.
INTERVAL_RUST_MIN = 2
INTERVAL_SCHEMA: list[tuple[int, float, float]] = [
    (4, 2, 9.0),    # 1
    (4, 2, 9.5),    # 2
    (4, 2, 10.0),   # 3
    (4, 2, 10.5),   # 4
    (4, 2, 11.0),   # 5
    (4, 2, 11.5),   # 6
    (4, 2, 12.0),   # 7  niveau april
    (4, 2, 12.5),   # 8  niveau januari
    (5, 2, 12.5),   # 9
    (6, 2, 12.5),   # 10
    (4, 3, 12.5),   # 11
    (5, 3, 12.5),   # 12
]

TRAJECTEN = ("duur", "interval")
TRAJECT_NAAM = {"duur": "🏃 Duurloop (buiten)", "interval": "⚡ Interval (loopband)"}
STANDAARD_LOCATIE = {"duur": "buiten", "interval": "band"}

# Hartslagzones: bovengrenzen zone 1-4 (zone 1 ≤125, zone 2 126-137, zone 3 138-148,
# zone 4 149-160, zone 5 ≥161). Overschrijven kan met HARDLOPEN_ZONES=125,137,148,160.
ZONES = [125, 137, 148, 160]
# Doel per traject (bpm):
#   duur:     gemiddeld in zone 2 en de max er ook niet bovenuit
#   interval: max in zone 3, hooguit de onderkant van zone 4
HR_DOEL = {"duur": (126, 137), "interval": (138, 152)}

PIJN_OK = 3           # t/m deze score mag je door
PIJN_TERUG = 5        # boven deze score een stap terug
OK_SESSIES_NODIG = 2  # aantal goede trainingen op een stap voor je verder gaat


def aantal_stappen(soort: str) -> int:
    return len(DUUR_SCHEMA if soort == "duur" else INTERVAL_SCHEMA)


def _fmt(x: float) -> str:
    x = float(x)
    return str(int(x)) if x.is_integer() else str(round(x, 2)).replace(".", ",")


def schema_tekst(soort: str, stap: int) -> str:
    if soort == "interval":
        n, werk, kmh = INTERVAL_SCHEMA[stap - 1]
        return f"{n}x {_fmt(werk)} min op {_fmt(kmh)} km/u ({INTERVAL_RUST_MIN} min wandelen ertussen)"
    n, w, l = DUUR_SCHEMA[stap - 1]
    if w == 0:
        return f"{_fmt(l)} min aan één stuk lopen"
    return f"{n}x ({_fmt(w)} min wandelen + {_fmt(l)} min lopen)"


def schema_patroon(soort: str, stap: int) -> str:
    """Patroon zoals je het bij /loop zou typen."""
    if soort == "interval":
        n, werk, _ = INTERVAL_SCHEMA[stap - 1]
        return f"{n}x({_fmt(werk)}l+{INTERVAL_RUST_MIN}w)".replace(",", ".")
    n, w, l = DUUR_SCHEMA[stap - 1]
    return (f"{_fmt(l)}min" if w == 0 else f"{n}x({_fmt(w)}w+{_fmt(l)}l)").replace(",", ".")


def schema_kmh(soort: str, stap: int) -> Optional[float]:
    return INTERVAL_SCHEMA[stap - 1][2] if soort == "interval" else None


def schema_overzicht(soort: str) -> str:
    return "\n".join(f"{i}: {schema_tekst(soort, i)}" for i in range(1, aantal_stappen(soort) + 1))


# --------------------------------------------------------------------------
# Invoer verwerken
# --------------------------------------------------------------------------
class InvoerFout(ValueError):
    pass


@dataclass
class Sessie:
    soort: str = "interval"
    locatie: str = "band"
    datum: date = field(default_factory=date.today)
    patroon: Optional[str] = None
    herhalingen: Optional[int] = None
    loop_sec: Optional[int] = None
    wandel_sec: Optional[int] = None
    totaal_loop_sec: int = 0
    totaal_sec: int = 0
    afstand_km: Optional[float] = None
    snelheid_kmh: Optional[float] = None   # loopsnelheid
    wandel_kmh: Optional[float] = None     # wandelsnelheid
    hr_gem: Optional[int] = None
    hr_max: Optional[int] = None
    hr_zone: Optional[int] = None
    pijn_tijdens: Optional[int] = None
    pijn_ochtend: Optional[int] = None
    schema_stap: Optional[int] = None
    notitie: Optional[str] = None
    afstand_opgegeven: bool = False


_GETAL = r"(\d+(?:[.,]\d+)?)"
RE_PATROON = re.compile(
    rf"^(\d+)\s*x\s*\(\s*{_GETAL}\s*([wlr])\s*\+\s*{_GETAL}\s*([wlr])\s*\)$", re.I)
RE_MIN = re.compile(rf"^{_GETAL}\s*(?:m|min|minuten)$", re.I)
RE_MMSS = re.compile(r"^(\d{1,3}):(\d{2})$")
RE_KM = re.compile(rf"^{_GETAL}\s*km$", re.I)
RE_KMH = re.compile(rf"^{_GETAL}(?:/{_GETAL})?(?:kmh|km/h|km/u|kmu)$", re.I)
RE_KMH2 = re.compile(rf"^(?:kmh|kmu|snelheid)={_GETAL}(?:/{_GETAL})?$", re.I)
RE_KMH3 = re.compile(rf"^{_GETAL}/{_GETAL}km$", re.I)   # '6/9km' = snelheden
RE_HR = re.compile(r"^(?:hr|hs|hartslag)\s*[=:]\s*(\d{2,3})(?:\s*/\s*(\d{2,3}))?$", re.I)
RE_ZONE = re.compile(r"^(?:zone\s*[=:]?\s*|z)([1-5])$", re.I)
RE_PIJN = re.compile(r"^(?:pijn|p)\s*[=:]\s*(\d{1,2})$", re.I)
RE_DATUM = re.compile(r"^(\d{1,2})-(\d{1,2})(?:-(\d{4}))?$")

# trefwoord -> (soort, locatie of None)
SOORTEN = {
    "interval": ("interval", None), "intervallen": ("interval", None),
    "band": ("interval", "band"), "loopband": ("interval", "band"),
    "duur": ("duur", None), "duurloop": ("duur", None), "opbouw": ("duur", None),
}


def _num(s: str) -> float:
    return float(s.replace(",", "."))


def _tokens(tekst: str) -> list[str]:
    # Spaties binnen haakjes en rond = / weghalen, zodat '2x (2w + 2l)' één token is
    tekst = re.sub(r"\(([^)]*)\)", lambda m: "(" + m.group(1).replace(" ", "") + ")", tekst)
    tekst = re.sub(r"\s*x\s*\(", "x(", tekst)
    tekst = re.sub(r"\s*([=/:])\s*", r"\1", tekst)
    tekst = re.sub(r"(\d)\s+(min|km/h|km/u|kmh|km)\b", r"\1\2", tekst, flags=re.I)
    return tekst.split()


def parse_invoer(tekst: str, vandaag: Optional[date] = None,
                 zones: Optional[list[int]] = None) -> Sessie:
    vandaag = vandaag or date.today()
    s = Sessie(datum=vandaag)
    rest: list[str] = []
    duur_sec: Optional[int] = None
    soort_gezet = False
    locatie: Optional[str] = None

    for tok in _tokens(tekst.strip()):
        low = tok.lower()
        if low in SOORTEN and not soort_gezet:
            s.soort, loc = SOORTEN[low]
            locatie = loc or locatie
            soort_gezet = True
        elif low in ("band", "loopband"):
            locatie = "band"
        elif low == "buiten":
            locatie = "buiten"
            if not soort_gezet:
                s.soort, soort_gezet = "duur", True
        elif low == "gisteren":
            s.datum = vandaag - timedelta(days=1)
        elif low == "eergisteren":
            s.datum = vandaag - timedelta(days=2)
        elif m := RE_DATUM.match(tok):
            d, mnd, j = int(m[1]), int(m[2]), int(m[3] or vandaag.year)
            try:
                s.datum = date(j, mnd, d)
            except ValueError:
                raise InvoerFout(f"Ongeldige datum: {tok}")
        elif m := RE_PATROON.match(tok):
            n, a, ea, b, eb = int(m[1]), _num(m[2]), m[3].lower(), _num(m[4]), m[5].lower()
            if (ea == "l") == (eb == "l"):
                raise InvoerFout("Patroon moet één l (lopen) en één w (wandelen/rust) hebben, bv. 4x(2l+2w)")
            loop_min, wandel_min = (a, b) if ea == "l" else (b, a)
            if n < 1 or n > 50 or loop_min > 60 or wandel_min > 30:
                raise InvoerFout("Patroon klopt niet: tijden zijn in minuten (90 sec = 1.5).")
            s.patroon = f"{n}x({_fmt(a)}{ea}+{_fmt(b)}{eb})".replace(",", ".")
            s.herhalingen = n
            s.loop_sec = round(loop_min * 60)
            s.wandel_sec = round(wandel_min * 60)
        elif m := RE_MIN.match(tok):
            duur_sec = round(_num(m[1]) * 60)
        elif m := RE_MMSS.match(tok):
            duur_sec = int(m[1]) * 60 + int(m[2])
        elif m := (RE_KMH.match(tok) or RE_KMH2.match(tok) or RE_KMH3.match(tok)):
            # '9kmh' = loopsnelheid, '6/9kmh' (of '6/9km') = wandel-/loopsnelheid
            if m[2]:
                s.wandel_kmh, s.snelheid_kmh = _num(m[1]), _num(m[2])
            else:
                s.snelheid_kmh = _num(m[1])
        elif m := RE_KM.match(tok):
            s.afstand_km = _num(m[1])
            s.afstand_opgegeven = True
        elif m := RE_HR.match(tok):
            s.hr_gem = int(m[1])
            s.hr_max = int(m[2]) if m[2] else None
        elif m := RE_ZONE.match(tok):
            s.hr_zone = int(m[1])
        elif m := RE_PIJN.match(tok):
            s.pijn_tijdens = int(m[1])
        else:
            rest.append(tok)

    s.locatie = locatie or STANDAARD_LOCATIE[s.soort]

    if s.patroon:
        s.totaal_loop_sec = s.herhalingen * s.loop_sec
        s.totaal_sec = s.herhalingen * (s.loop_sec + s.wandel_sec)
    elif duur_sec:
        s.patroon = f"{_fmt(round(duur_sec / 60, 1))}min".replace(",", ".")
        s.herhalingen, s.loop_sec, s.wandel_sec = 1, duur_sec, 0
        s.totaal_loop_sec = s.totaal_sec = duur_sec
    else:
        raise InvoerFout("Geef een patroon (bv. 4x(2l+2w)) of een duur (bv. 30min) op.")

    if s.pijn_tijdens is not None and not 0 <= s.pijn_tijdens <= 10:
        raise InvoerFout("Pijnscore moet tussen 0 en 10 liggen.")
    for hr in (s.hr_gem, s.hr_max):
        if hr is not None and not 30 <= hr <= 230:
            raise InvoerFout(f"Hartslag {hr} lijkt niet te kloppen.")
    if s.hr_gem and s.hr_max and s.hr_max < s.hr_gem:
        raise InvoerFout("Maximale hartslag is lager dan de gemiddelde; schrijf hr=gem/max.")
    if s.datum > vandaag:
        raise InvoerFout("Datum ligt in de toekomst.")
    for v in (s.snelheid_kmh, s.wandel_kmh):
        if v is not None and not 2 <= v <= 30:
            raise InvoerFout(f"Snelheid {_fmt(v)} km/u lijkt niet te kloppen.")
    if s.wandel_kmh and not s.wandel_sec:
        raise InvoerFout("Wandelsnelheid opgegeven, maar er wordt niet gewandeld in dit patroon.")

    bereken_afstand(s)
    # Zone: bij duur uit je gemiddelde, bij interval uit je max
    # (het gemiddelde van een interval bevat ook de wandelstukken)
    hr_voor_zone = s.hr_max if s.soort == "interval" and s.hr_max else s.hr_gem
    if s.hr_zone is None and hr_voor_zone and zones:
        s.hr_zone = bereken_zone(hr_voor_zone, zones)
    s.schema_stap, _ = benader_stap(s.soort, s.herhalingen, s.wandel_sec, s.loop_sec,
                                    s.snelheid_kmh)
    s.notitie = " ".join(rest) or None
    return s


def bereken_afstand(s: Sessie) -> None:
    """Afstand (lopen + wandelen) uit de loopbandsnelheden, als die niet is opgegeven."""
    if s.afstand_opgegeven or not s.snelheid_kmh:
        return
    km = s.snelheid_kmh * s.totaal_loop_sec / 3600
    if s.wandel_kmh:
        km += s.wandel_kmh * (s.totaal_sec - s.totaal_loop_sec) / 3600
    s.afstand_km = round(km, 2)


def bereken_zone(hr: int, grenzen: list[int]) -> int:
    for i, g in enumerate(grenzen, start=1):
        if hr <= g:
            return i
    return min(len(grenzen) + 1, 5)


def hartslag_check(soort: str, hr_gem: Optional[int], hr_max: Optional[int]
                   ) -> Optional[tuple[str, str]]:
    """Vergelijkt je hartslag met het doel van het traject.
    Geeft (status, tekst) met status 'hoog', 'goed' of 'laag', of None zonder hartslag."""
    if not hr_gem and not hr_max:
        return None
    onder, boven = HR_DOEL[soort]
    if soort == "duur":
        piek = hr_max or hr_gem
        if piek > boven:
            wat = f"max {hr_max}" if hr_max else f"gem. {hr_gem}"
            return "hoog", (f"❤️ {wat}: boven zone 2 (≤{boven}). Je liep te snel; "
                            f"loop de volgende keer rustiger.")
        if hr_gem and hr_gem < onder:
            return "laag", (f"❤️ gem. {hr_gem}: onder zone 2 ({onder}-{boven}). Je mag iets "
                            f"sneller, als de knie het toelaat.")
        return "goed", f"❤️ In zone 2 ({onder}-{boven}). ✅"
    # interval: de max zegt het meest (het gemiddelde bevat ook de wandelstukken)
    if not hr_max:
        return "goed" if hr_gem <= boven else "hoog", (
            f"❤️ gem. {hr_gem}. Geef bij interval ook je max op (hr=gem/max); "
            f"die moet in zone 3 blijven, hooguit {boven}.")
    if hr_max > boven:
        return "hoog", (f"❤️ max {hr_max}: boven de onderkant van zone 4 (≤{boven}). "
                        f"De snelheid is te hoog; ga voorlopig niet sneller.")
    if hr_max >= onder:
        return "goed", f"❤️ max {hr_max}: zone 3 / onderkant zone 4 ({onder}-{boven}). ✅"
    return "laag", (f"❤️ max {hr_max}: onder zone 3 ({onder}-{boven}). Er is ruimte; de "
                    f"snelheid mag omhoog als de knie het toelaat.")


def benader_stap(soort: str, n: int, wandel_sec: int, loop_sec: int,
                 kmh: Optional[float] = None) -> tuple[int, bool]:
    """Stap uit het schema die het best past bij wat je deed. Geeft (stap, exact).

    duur:     exacte match, anders dichtstbijzijnde totale looptijd
              (bij gelijke afstand: zelfde soort - wel/niet wandelen - en dan de lagere stap)
    interval: exacte match (herhalingen, werktijd, snelheid), anders de kleinste 'afstand':
              0,5 km/u verschil telt even zwaar als 2 min meer/minder werktijd.
              Zonder snelheid telt alleen de werktijd.
    """
    wandel_sec = wandel_sec or 0
    loop_min = n * loop_sec / 60
    if soort == "interval":
        def afstand(i):
            sn, sw, sk = INTERVAL_SCHEMA[i - 1]
            d = abs(loop_min - sn * sw) / 2
            if kmh is not None:
                d += abs(kmh - sk) / 0.5
            return d
        for i, (sn, sw, sk) in enumerate(INTERVAL_SCHEMA, start=1):
            if sn == n and round(sw * 60) == loop_sec and kmh is not None and abs(kmh - sk) < 0.05:
                return i, True
        return min(range(1, len(INTERVAL_SCHEMA) + 1), key=lambda i: (afstand(i), i)), False

    for i, (sn, sw, sl) in enumerate(DUUR_SCHEMA, start=1):
        if sn == n and round(sw * 60) == wandel_sec and round(sl * 60) == loop_sec:
            return i, True
    doorlopend = wandel_sec == 0
    beste = min(range(1, len(DUUR_SCHEMA) + 1),
                key=lambda i: (abs(DUUR_SCHEMA[i - 1][0] * DUUR_SCHEMA[i - 1][2] - loop_min),
                               (DUUR_SCHEMA[i - 1][1] == 0) != doorlopend, i))
    return beste, False


# --------------------------------------------------------------------------
# Advies (pijnmonitoringsmodel), per traject
# --------------------------------------------------------------------------
@dataclass
class Advies:
    soort: str
    stap: Optional[int]           # geadviseerde volgende stap (None = schema klaar)
    tekst: str
    huidig: Optional[int] = None  # stap van je laatste training in dit traject


def advies(soort: str, rijen: list[dict]) -> Advies:
    """rijen: trainingen van dit traject, oud -> nieuw, met 'schema_stap',
    'pijn_tijdens' en 'pijn_ochtend'. Het advies gaat uit van wat je de laatste
    keer écht deed; sla je zelf een stap over of ga je terug, dan rekent het
    advies daarmee verder."""
    met_stap = [r for r in rijen if r.get("schema_stap")]
    if not met_stap:
        return Advies(soort, 1, f"Begin met stap 1: {schema_tekst(soort, 1)}.", None)

    laatste = met_stap[-1]
    stap = laatste["schema_stap"]
    tijdens, ochtend = laatste.get("pijn_tijdens"), laatste.get("pijn_ochtend")

    def A(nieuw, tekst):
        return Advies(soort, nieuw, tekst, stap)

    if ochtend is None:
        return A(stap, f"De ochtendscore van je laatste training ontbreekt. Vul die eerst in "
                       f"met /ochtend <0-10>. Tot die tijd: herhaal stap {stap} "
                       f"({schema_tekst(soort, stap)}).")

    hr = hartslag_check(soort, laatste.get("hr_gem"), laatste.get("hr_max"))
    hr_hoog = bool(hr and hr[0] == "hoog")

    slechtste = max(tijdens or 0, ochtend)
    if slechtste > PIJN_TERUG:
        nieuw = max(1, stap - 1)
        return A(nieuw, f"Pijn {slechtste}/10 is te veel. Advies: terug naar stap {nieuw} "
                        f"({schema_tekst(soort, nieuw)}). Blijft het zo, overleg dan met je fysio.")
    if slechtste > PIJN_OK:
        return A(stap, f"Pijn {slechtste}/10. Advies: herhaal stap {stap} "
                       f"({schema_tekst(soort, stap)}) tot het ≤{PIJN_OK} blijft.")

    if soort == "interval" and hr_hoog:
        return A(stap, f"Pijn is goed, maar je hartslag kwam te hoog (max boven "
                       f"{HR_DOEL['interval'][1]}). Advies: herhaal stap {stap} "
                       f"({schema_tekst(soort, stap)}) en ga pas sneller als je max lager blijft.")

    goed = 0
    for r in reversed(met_stap):
        if r["schema_stap"] != stap:
            break
        t, o = r.get("pijn_tijdens"), r.get("pijn_ochtend")
        if o is None or max(t or 0, o) > PIJN_OK:
            break
        h = hartslag_check(soort, r.get("hr_gem"), r.get("hr_max"))
        if soort == "interval" and h and h[0] == "hoog":
            break
        goed += 1

    noot = " Let op: vorige keer zat je boven zone 2, dus loop rustiger." if hr_hoog else ""

    if goed < OK_SESSIES_NODIG:
        nog = OK_SESSIES_NODIG - goed
        return A(stap, f"Goed gegaan. Advies: stap {stap} ({schema_tekst(soort, stap)}) "
                       f"nog {nog}x voor je verder gaat.{noot}")
    if stap >= aantal_stappen(soort):
        if soort == "duur":
            return A(None, "Duurloopschema afgerond! Bouw de duurloop nu verder op met "
                           "max. ~10% per week, in je hartslagzone.")
        return A(None, "Intervalschema afgerond: je zit boven je niveau van voor de blessure. "
                       "Varieer nu met snelheid of langere blokken, één ding tegelijk.")
    return A(stap + 1, f"Goed gegaan. Advies: door naar stap {stap + 1} "
                       f"({schema_tekst(soort, stap + 1)}).{noot}")


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------
KOLOMMEN = ["datum", "soort", "locatie", "patroon", "herhalingen", "loop_sec", "wandel_sec",
            "totaal_loop_sec", "totaal_sec", "afstand_km", "snelheid_kmh", "wandel_kmh",
            "hr_gem", "hr_max", "hr_zone", "pijn_tijdens", "pijn_ochtend", "schema_stap",
            "notitie"]


@contextmanager
def _cursor():
    import psycopg2
    import psycopg2.extras
    dsn = os.environ.get("HARDLOPEN_DB")
    if not dsn:
        raise RuntimeError("HARDLOPEN_DB is niet ingesteld")
    conn = psycopg2.connect(dsn, cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        with conn, conn.cursor() as cur:  # commit bij succes, rollback bij fout
            yield cur
    finally:
        conn.close()


def db_schema(pad: str) -> None:
    """Maakt de tabellen aan als die nog niet bestaan (veilig om vaker te draaien)."""
    with open(pad, encoding="utf-8") as f, _cursor() as cur:
        cur.execute(f.read())


def db_opslaan(s: Sessie) -> int:
    with _cursor() as cur:
        cur.execute(
            f"INSERT INTO hardloop_sessies ({', '.join(KOLOMMEN)}) "
            f"VALUES ({', '.join(['%s'] * len(KOLOMMEN))}) RETURNING id",
            [getattr(s, k) for k in KOLOMMEN])
        return cur.fetchone()["id"]


def db_laatste(n: int = 3) -> list[dict]:
    with _cursor() as cur:
        cur.execute("SELECT * FROM hardloop_sessies ORDER BY datum DESC, id DESC LIMIT %s", (n,))
        return cur.fetchall()


def db_traject(soort: str) -> list[dict]:
    with _cursor() as cur:
        cur.execute("SELECT schema_stap, pijn_tijdens, pijn_ochtend, hr_gem, hr_max "
                    "FROM hardloop_sessies WHERE soort = %s ORDER BY datum, id", (soort,))
        return cur.fetchall()


def db_laatste_van(soort: str) -> Optional[dict]:
    with _cursor() as cur:
        cur.execute("SELECT * FROM hardloop_sessies WHERE soort = %s "
                    "ORDER BY datum DESC, id DESC LIMIT 1", (soort,))
        return cur.fetchone()


def db_plan_zetten(soort: str, stap: int, bron: str) -> None:
    with _cursor() as cur:
        cur.execute("INSERT INTO hardloop_plan (soort, stap, bron) VALUES (%s, %s, %s)",
                    (soort, stap, bron))


def db_plan(soort: str) -> Optional[dict]:
    """Gekozen stap van dit traject, alleen als die na je laatste training is gekozen."""
    with _cursor() as cur:
        cur.execute(
            "SELECT * FROM hardloop_plan WHERE soort = %s AND aangemaakt > COALESCE("
            "  (SELECT max(aangemaakt) FROM hardloop_sessies WHERE soort = %s), '-infinity') "
            "ORDER BY id DESC LIMIT 1", (soort, soort))
        return cur.fetchone()


def db_migreer() -> None:
    """Oude invoer bijwerken (veilig om vaker te draaien):
    - 'opbouw' splitsen: loopband -> interval, buiten -> duur (stap opnieuw bepalen)
    - snelheden die als notitie ('6/9km') zijn opgeslagen omzetten
    - ontbrekende schema-stappen invullen"""
    with _cursor() as cur:
        cur.execute("UPDATE hardloop_sessies SET schema_stap = NULL, "
                    "soort = CASE WHEN locatie = 'band' THEN 'interval' ELSE 'duur' END "
                    "WHERE soort = 'opbouw'")
        cur.execute("SELECT * FROM hardloop_sessies WHERE snelheid_kmh IS NULL "
                    "AND notitie ~* '^[0-9]+([.,][0-9]+)?/[0-9]+([.,][0-9]+)?km$'")
        for r in cur.fetchall():
            w, l = (_num(x) for x in r["notitie"][:-2].split("/"))
            km = l * r["totaal_loop_sec"] / 3600 + w * (r["totaal_sec"] - r["totaal_loop_sec"]) / 3600
            cur.execute("UPDATE hardloop_sessies SET wandel_kmh = %s, snelheid_kmh = %s, "
                        "afstand_km = COALESCE(afstand_km, %s), notitie = NULL WHERE id = %s",
                        (w, l, round(km, 2), r["id"]))
        cur.execute("SELECT id, soort, herhalingen, wandel_sec, loop_sec, snelheid_kmh "
                    "FROM hardloop_sessies WHERE schema_stap IS NULL AND herhalingen IS NOT NULL")
        for r in cur.fetchall():
            kmh = float(r["snelheid_kmh"]) if r["snelheid_kmh"] is not None else None
            stap, _ = benader_stap(r["soort"], r["herhalingen"], r["wandel_sec"] or 0,
                                   r["loop_sec"] or 0, kmh)
            cur.execute("UPDATE hardloop_sessies SET schema_stap = %s WHERE id = %s",
                        (stap, r["id"]))


def db_ochtend_invullen(score: int) -> Optional[dict]:
    """Zet de ochtendscore op de laatste training zonder ochtendscore (max. 3 dagen oud)."""
    with _cursor() as cur:
        cur.execute(
            "UPDATE hardloop_sessies SET pijn_ochtend = %s WHERE id = ("
            "  SELECT id FROM hardloop_sessies WHERE pijn_ochtend IS NULL "
            "  AND datum >= CURRENT_DATE - 3 ORDER BY datum DESC, id DESC LIMIT 1"
            ") RETURNING *", (score,))
        return cur.fetchone()


def db_open_ochtend() -> Optional[dict]:
    with _cursor() as cur:
        cur.execute("SELECT * FROM hardloop_sessies WHERE pijn_ochtend IS NULL "
                    "AND datum = CURRENT_DATE - 1 ORDER BY id DESC LIMIT 1")
        return cur.fetchone()


# --------------------------------------------------------------------------
# Tekst voor Telegram
# --------------------------------------------------------------------------
SOORT_NAAM = {"duur": "Duurloop", "interval": "Interval", "opbouw": "Opbouw"}
DAGEN = ["ma", "di", "wo", "do", "vr", "za", "zo"]


def _dag(d: date) -> str:
    return f"{DAGEN[d.weekday()]} {d:%d-%m}"


def _mmss(sec: int) -> str:
    m, s = divmod(int(sec), 60)
    return f"{m}:{s:02d}" if s else f"{m} min"


def snelheid_tekst(r: Optional[dict]) -> str:
    if not r or not r.get("snelheid_kmh"):
        return ""
    if r.get("wandel_kmh"):
        return (f" Vorige keer: wandelen {_fmt(r['wandel_kmh'])}, "
                f"lopen {_fmt(r['snelheid_kmh'])} km/u.")
    return f" Vorige keer: lopen {_fmt(r['snelheid_kmh'])} km/u."


def beschrijf(r: dict | Sessie) -> str:
    g = (lambda k: r.get(k)) if isinstance(r, dict) else (lambda k: getattr(r, k))
    regels = [f"*{_dag(g('datum'))}* · {SOORT_NAAM.get(g('soort'), g('soort'))} ({g('locatie')})"]
    regels.append(f"{g('patroon')} → {_mmss(g('totaal_loop_sec'))} lopen, "
                  f"{_mmss(g('totaal_sec'))} totaal")
    extra = []
    if g("afstand_km"):
        extra.append(f"{_fmt(g('afstand_km'))} km")
    if g("wandel_kmh") and g("snelheid_kmh"):
        extra.append(f"wandelen {_fmt(g('wandel_kmh'))} / lopen {_fmt(g('snelheid_kmh'))} km/u")
    elif g("snelheid_kmh"):
        extra.append(f"lopen {_fmt(g('snelheid_kmh'))} km/u")
    if g("hr_gem"):
        extra.append(f"♥ {g('hr_gem')}" + (f"/{g('hr_max')}" if g("hr_max") else ""))
    if g("hr_zone"):
        extra.append(f"zone {g('hr_zone')}")
    if extra:
        regels.append(" · ".join(extra))
    p = [f"tijdens {g('pijn_tijdens') if g('pijn_tijdens') is not None else '–'}",
         f"ochtend {g('pijn_ochtend') if g('pijn_ochtend') is not None else '–'}"]
    regels.append("Pijn: " + ", ".join(p))
    if g("schema_stap"):
        regels.append(f"Schema-stap {g('schema_stap')}")
    if g("notitie"):
        regels.append(f"_{g('notitie')}_")
    return "\n".join(regels)


HULP = (
    "*Training vastleggen*\n"
    "`/loop interval 4x(2l+2w) 6/9.5kmh hr=110/124 pijn=0`\n"
    "`/loop duur 3x(2w+2l) hr=120/135 pijn=1`\n"
    "`/loop duur 20min 3.1km hr=142/151 zone=2 pijn=1`\n\n"
    "• traject: `interval` (of `band`) en `duur` (of `buiten`)\n"
    "• `l` = lopen, `w` = wandelen/rust (minuten, 1.5 mag)\n"
    "• `9kmh` = loopsnelheid, `6/9kmh` (of `6/9km`) = wandelen/lopen\n"
    "• `hr=gem/max`, `pijn=0-10` (zone wordt berekend)\n"
    "• doel: duurloop zone 2 (ook je max), interval max zone 3 (≤152)\n"
    "• `gisteren` of `4-12` voor een andere datum\n"
    "• overige tekst wordt een notitie\n\n"
    "`/ochtend 1` pijn de ochtend erna\n"
    "`/volgende` advies + kiezen (knoppen)\n"
    "`/stap interval 3` of `/stap duur 2` zelf kiezen\n"
    "`/schema` beide schema's\n"
    "`/vorige` laatste trainingen\n\n"
    "Heb je een stap gekozen, dan mag je bij /loop het patroon (en bij interval "
    "de snelheid) weglaten: `/loop interval hr=115 pijn=0`"
)


# --------------------------------------------------------------------------
# Telegram-handlers
# --------------------------------------------------------------------------
def _zones() -> list[int]:
    z = os.environ.get("HARDLOPEN_ZONES", "").strip()
    return [int(x) for x in z.split(",")] if z else ZONES


async def cmd_loop(update, context):
    tekst = " ".join(context.args)
    if not tekst:
        await update.message.reply_text(HULP, parse_mode="Markdown")
        return
    plan = None
    try:
        s = parse_invoer(tekst, zones=_zones())
    except InvoerFout as e:
        if "Geef een patroon" not in str(e):
            await update.message.reply_text(f"⚠️ {e}\nZie /loophulp")
            return
        # Geen patroon: het patroon van de gekozen stap gebruiken
        soort = SOORTEN.get(tekst.split()[0].lower(), ("interval", None))[0]
        if tekst.split()[0].lower() == "buiten":
            soort = "duur"
        plan = await asyncio.to_thread(db_plan, soort)
        if not plan:
            await update.message.reply_text(
                f"⚠️ {e}\nOf kies eerst een stap met /volgende, dan mag het patroon weg.")
            return
        s = parse_invoer(f"{tekst} {schema_patroon(soort, plan['stap'])}", zones=_zones())
        if s.soort == "interval" and s.snelheid_kmh is None:
            s.snelheid_kmh = schema_kmh(soort, plan["stap"])
            bereken_afstand(s)

    if s.soort == "interval":
        # Zonder snelheid: uitgaan van de snelheid van je vorige interval
        kmh = s.snelheid_kmh
        if kmh is None:
            vorige = await asyncio.to_thread(db_laatste_van, "interval")
            kmh = float(vorige["snelheid_kmh"]) if vorige and vorige.get("snelheid_kmh") else None
        s.schema_stap, _ = benader_stap("interval", s.herhalingen, s.wandel_sec, s.loop_sec, kmh)

    await asyncio.to_thread(db_opslaan, s)
    antwoord = "✅ Opgeslagen\n\n" + beschrijf(s)
    if plan:
        antwoord += f"\n\n(Patroon van je gekozen stap {plan['stap']} gebruikt.)"
    _, exact = benader_stap(s.soort, s.herhalingen, s.wandel_sec, s.loop_sec, s.snelheid_kmh)
    if not exact:
        antwoord += (f"\n\nStaat niet precies in het {SOORT_NAAM[s.soort].lower()}schema; "
                     f"telt als stap {s.schema_stap} ({schema_tekst(s.soort, s.schema_stap)}).")
    hr = hartslag_check(s.soort, s.hr_gem, s.hr_max)
    if hr:
        antwoord += f"\n\n{hr[1]}"
    else:
        doel = "max in zone 3" if s.soort == "interval" else "in zone 2"
        antwoord += f"\n\nTip: geef je hartslag op (hr=gem/max), dan check ik of je {doel} bleef."
    if s.pijn_tijdens is None:
        antwoord += "\n\nLet op: geen pijnscore opgegeven."
    antwoord += "\n\nStuur morgenochtend je pijnscore met /ochtend <0-10>."
    await update.message.reply_text(antwoord, parse_mode="Markdown")


def knoppen(adv: Advies, lijst: bool = False):
    """Keuzeknoppen rond je huidige stap; het advies krijgt een ✅."""
    from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup
    adv_nr = adv.stap or 0
    sr = adv.soort

    def knop(nr: int, label: str):
        merk = "✅ " if nr == adv_nr else ""
        return B(f"{merk}{label}", callback_data=f"stap:{sr}:{nr}:{'a' if nr == adv_nr else 'e'}")

    if lijst:
        nrs = list(range(1, aantal_stappen(sr) + 1))
        return InlineKeyboardMarkup([[knop(n, str(n)) for n in nrs[i:i + 4]]
                                     for i in range(0, len(nrs), 4)])
    h = adv.huidig
    if h is None:
        rij = [knop(1, "Stap 1")]
    else:
        rij = []
        if h > 1:
            rij.append(knop(h - 1, f"⬅️ Stap {h - 1}"))
        rij.append(knop(h, f"🔁 Stap {h}"))
        if h < aantal_stappen(sr):
            rij.append(knop(h + 1, f"➡️ Stap {h + 1}"))
    return InlineKeyboardMarkup([rij, [B("📋 Andere stap", callback_data=f"stap:{sr}:lijst:{adv_nr}")]])


def _keuze_tekst(soort: str, stap: int, bron: str, adv: Optional[Advies] = None) -> str:
    t = f"📌 Volgende {SOORT_NAAM[soort].lower()}: stap {stap} ({bron}): {schema_tekst(soort, stap)}."
    if bron == "eigen keuze" and adv and adv.stap and stap > adv.stap:
        t += (f"\nDat is sneller dan het advies (stap {adv.stap}). Prima, maar let goed op "
              f"je pijn tijdens het lopen en je ochtendscore.")
    voorbeeld = "/loop interval hr=115 pijn=0" if soort == "interval" else "/loop duur hr=120 pijn=0"
    t += f"\nLoggen kan straks zonder patroon: `{voorbeeld}`"
    return t


async def _advies_met_knoppen(reply, soort: str, kop: str = ""):
    adv = advies(soort, await asyncio.to_thread(db_traject, soort))
    vorige = await asyncio.to_thread(db_laatste_van, soort)
    plan = await asyncio.to_thread(db_plan, soort)
    tekst = kop + f"*{TRAJECT_NAAM[soort]}*\n"
    if plan:
        tekst += _keuze_tekst(soort, plan["stap"], plan["bron"]) + "\n\nAndere keuze maken?"
    else:
        tekst += f"➡️ {adv.tekst}{snelheid_tekst(vorige)}\n\nWat wil je doen?"
    await reply(tekst, reply_markup=knoppen(adv), parse_mode="Markdown")


async def cmd_ochtend(update, context):
    try:
        score = int(context.args[0])
        assert 0 <= score <= 10
    except (IndexError, ValueError, AssertionError):
        await update.message.reply_text("Gebruik: /ochtend <0-10>")
        return
    r = await asyncio.to_thread(db_ochtend_invullen, score)
    if not r:
        await update.message.reply_text("Geen recente training zonder ochtendscore gevonden.")
        return
    kop = f"✅ Ochtendscore {score} opgeslagen bij {_dag(r['datum'])}.\n\n"
    if r["soort"] in TRAJECTEN:
        await _advies_met_knoppen(update.message.reply_text, r["soort"], kop)
    else:
        await update.message.reply_text(kop.strip())


async def cmd_vorige(update, context):
    n = int(context.args[0]) if context.args and context.args[0].isdigit() else 3
    rijen = await asyncio.to_thread(db_laatste, min(n, 10))
    if not rijen:
        await update.message.reply_text("Nog geen trainingen vastgelegd.")
        return
    await update.message.reply_text("\n\n".join(beschrijf(r) for r in rijen),
                                    parse_mode="Markdown")


def _traject_uit(args) -> Optional[str]:
    if not args:
        return None
    w = args[0].lower()
    if w in ("buiten",):
        return "duur"
    return SOORTEN.get(w, (None, None))[0]


async def cmd_volgende(update, context):
    soort = _traject_uit(context.args)
    for sr in ([soort] if soort else TRAJECTEN):
        await _advies_met_knoppen(update.message.reply_text, sr)


async def cmd_schema(update, context):
    soort = _traject_uit(context.args)
    doel = {"duur": f"Hartslag: zone 2 ({HR_DOEL['duur'][0]}-{HR_DOEL['duur'][1]}), ook je max",
            "interval": f"Hartslag: max in zone 3, hooguit {HR_DOEL['interval'][1]}"}
    delen = [f"*{TRAJECT_NAAM[sr]}*\n{doel[sr]}\n{schema_overzicht(sr)}"
             for sr in ([soort] if soort else TRAJECTEN)]
    await update.message.reply_text("\n\n".join(delen), parse_mode="Markdown")


async def cmd_stap(update, context):
    soort = _traject_uit(context.args)
    try:
        assert soort
        stap = int(context.args[1])
        assert 1 <= stap <= aantal_stappen(soort)
    except (IndexError, ValueError, AssertionError):
        await update.message.reply_text(
            "Gebruik: /stap interval <nr> of /stap duur <nr>\n\n"
            f"Interval:\n{schema_overzicht('interval')}\n\nDuurloop:\n{schema_overzicht('duur')}")
        return
    adv = advies(soort, await asyncio.to_thread(db_traject, soort))
    bron = "advies" if stap == adv.stap else "eigen keuze"
    await asyncio.to_thread(db_plan_zetten, soort, stap, bron)
    await update.message.reply_text(_keuze_tekst(soort, stap, bron, adv), parse_mode="Markdown")


async def knop_stap(update, context):
    q = update.callback_query
    toegestaan = os.environ.get("HARDLOPEN_CHAT_ID")
    if toegestaan and str(q.message.chat.id) != toegestaan:
        await q.answer()
        return
    delen = q.data.split(":")
    if len(delen) != 4:                 # knop uit een oude versie van de bot
        await q.answer("Deze knop is verouderd, stuur /volgende")
        return
    _, soort, keuze, extra = delen
    adv = advies(soort, await asyncio.to_thread(db_traject, soort))
    if keuze == "lijst":
        await q.answer()
        await q.edit_message_reply_markup(reply_markup=knoppen(adv, lijst=True))
        return
    stap = int(keuze)
    bron = "advies" if extra == "a" else "eigen keuze"
    await asyncio.to_thread(db_plan_zetten, soort, stap, bron)
    await q.answer(f"Stap {stap} gekozen")
    basis = (q.message.text or "").rsplit("\n\n", 1)[0]   # vraag onderaan weghalen
    basis = basis.split("📌")[0].rstrip()                 # eerdere keuze weghalen
    keuze_tekst = _keuze_tekst(soort, stap, bron, adv)
    await q.edit_message_text(f"{basis}\n\n{keuze_tekst}" if basis else keuze_tekst,
                              parse_mode="Markdown")


async def cmd_loophulp(update, context):
    await update.message.reply_text(HULP, parse_mode="Markdown")


async def job_ochtendvraag(context):
    r = await asyncio.to_thread(db_open_ochtend)
    if r:
        await context.bot.send_message(
            chat_id=context.job.chat_id,
            text=f"Goedemorgen! Hoe voelt je knie na de {SOORT_NAAM.get(r['soort'], '').lower()} "
                 f"van gisteren ({r['patroon']})? Stuur /ochtend <0-10>.")


def registreer(application, ochtend_tijd: time = time(8, 30)) -> None:
    """Voegt de commando's toe. Met HARDLOPEN_CHAT_ID reageert de bot alleen op jou."""
    from telegram.ext import CallbackQueryHandler, CommandHandler, filters

    chat_id = os.environ.get("HARDLOPEN_CHAT_ID")
    alleen_ik = filters.Chat(chat_id=int(chat_id)) if chat_id else filters.ALL
    for naam, functie in [("loop", cmd_loop), ("ochtend", cmd_ochtend), ("vorige", cmd_vorige),
                          ("volgende", cmd_volgende), ("stap", cmd_stap), ("schema", cmd_schema),
                          ("loophulp", cmd_loophulp)]:
        application.add_handler(CommandHandler(naam, functie, filters=alleen_ik))
    application.add_handler(CallbackQueryHandler(knop_stap, pattern=r"^stap:"))

    if chat_id and application.job_queue:
        application.job_queue.run_daily(
            job_ochtendvraag,
            time=ochtend_tijd.replace(tzinfo=ZoneInfo("Europe/Amsterdam")),
            chat_id=int(chat_id), name="hardlopen_ochtendvraag")
