"""
Hardloop-logboek: commando's voor een Telegram-bot (python-telegram-bot v20+).

Commando's
  /loop <invoer>   training vastleggen
  /ochtend <0-10>  pijnscore van de ochtend na de laatste training
  /vorige          laatste trainingen tonen
  /volgende        advies voor de volgende opbouwtraining, met keuzeknoppen
  /stap <nr>       zelf je volgende stap kiezen (bv. /stap 3)
  /loophulp        uitleg en voorbeelden

Voorbeelden
  /loop band 2x(2w+2l) 6/9kmh hr=128/141 pijn=1
  /loop band 12min 9.5kmh hr=135/148 pijn=0
  /loop duur buiten 35min 6.1km hr=142/151 zone=2 pijn=1
  /loop interval 6x(3l+2w) hr=152/171 pijn=2 voelde zwaar
  /loop band 3x(2w+2l) gisteren pijn=1

Omgevingsvariabelen
  HARDLOPEN_DB       PostgreSQL-verbinding, bv.
                     postgresql://user:wachtwoord@192.168.2.36:5432/fitnotes
  HARDLOPEN_CHAT_ID  (optioneel) jouw chat-id voor de ochtendvraag
  HARDLOPEN_ZONES    (optioneel) bovengrenzen zone 1-4, bv. 125,140,155,170
                     -> zone wordt dan uit je gemiddelde hartslag berekend
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import os
import re
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

# --------------------------------------------------------------------------
# Opbouwschema: (herhalingen, wandel_min, loop_min)
# Pas dit gerust aan (bijvoorbeeld in overleg met je fysio).
# --------------------------------------------------------------------------
SCHEMA: list[tuple[int, float, float]] = [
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
PIJN_OK = 3          # t/m deze score mag je door
PIJN_TERUG = 5       # boven deze score een stap terug
OK_SESSIES_NODIG = 2  # aantal goede trainingen op een stap voor je verder gaat


def schema_tekst(stap: int) -> str:
    n, w, l = SCHEMA[stap - 1]
    if w == 0:
        return f"{_fmt(l)} min aan één stuk lopen"
    return f"{n}x ({_fmt(w)} min wandelen + {_fmt(l)} min lopen)"


def schema_patroon(stap: int) -> str:
    """Patroon zoals je het bij /loop zou typen, bv. '3x(2w+2l)' of '10min'."""
    n, w, l = SCHEMA[stap - 1]
    return f"{_fmt(l)}min" if w == 0 else f"{n}x({_fmt(w)}w+{_fmt(l)}l)"


def schema_loopmin(stap: int) -> float:
    n, _, l = SCHEMA[stap - 1]
    return n * l


def _fmt(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else str(x).replace(".", ",")


# --------------------------------------------------------------------------
# Invoer verwerken
# --------------------------------------------------------------------------
class InvoerFout(ValueError):
    pass


@dataclass
class Sessie:
    soort: str = "opbouw"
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


_GETAL = r"(\d+(?:[.,]\d+)?)"
RE_PATROON = re.compile(
    rf"^(\d+)\s*x\s*\(\s*{_GETAL}\s*([wlr])\s*\+\s*{_GETAL}\s*([wlr])\s*\)$", re.I)
RE_MIN = re.compile(rf"^{_GETAL}\s*(?:m|min|minuten)$", re.I)
RE_MMSS = re.compile(r"^(\d{1,3}):(\d{2})$")
RE_KM = re.compile(rf"^{_GETAL}\s*km$", re.I)
RE_KMH = re.compile(rf"^{_GETAL}(?:/{_GETAL})?(?:kmh|km/h|km/u|kmu)$", re.I)
RE_KMH3 = re.compile(rf"^{_GETAL}/{_GETAL}km$", re.I)   # '6/9km' = snelheden
RE_KMH2 = re.compile(rf"^(?:kmh|kmu|snelheid)={_GETAL}(?:/{_GETAL})?$", re.I)
RE_HR = re.compile(r"^(?:hr|hs|hartslag)\s*[=:]\s*(\d{2,3})(?:\s*/\s*(\d{2,3}))?$", re.I)
RE_ZONE = re.compile(r"^(?:zone\s*[=:]?\s*|z)([1-5])$", re.I)
RE_PIJN = re.compile(r"^(?:pijn|p)\s*[=:]\s*(\d{1,2})$", re.I)
RE_DATUM = re.compile(r"^(\d{1,2})-(\d{1,2})(?:-(\d{4}))?$")

SOORTEN = {
    "band": ("opbouw", "band"), "opbouw": ("opbouw", None),
    "duur": ("duur", None), "duurloop": ("duur", None),
    "interval": ("interval", None), "intervallen": ("interval", None),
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

    for tok in _tokens(tekst.strip()):
        low = tok.lower()
        if low in SOORTEN and not soort_gezet:
            soort, loc = SOORTEN[low]
            s.soort = soort
            if loc:
                s.locatie = loc
            soort_gezet = True
        elif low in ("band", "loopband"):
            s.locatie = "band"
        elif low == "buiten":
            s.locatie = "buiten"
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
                raise InvoerFout("Patroon moet één l (lopen) en één w (wandelen/rust) hebben, bv. 2x(2w+2l)")
            loop_min, wandel_min = (a, b) if ea == "l" else (b, a)
            s.patroon = f"{n}x({_fmt(a)}{ea}+{_fmt(b)}{eb})"
            s.herhalingen = n
            if n < 1 or n > 50 or loop_min > 60 or wandel_min > 30:
                raise InvoerFout("Patroon klopt niet: tijden zijn in minuten (90 sec = 1.5).")
            s.loop_sec = round(loop_min * 60)
            s.wandel_sec = round(wandel_min * 60)
        elif m := RE_MIN.match(tok):
            duur_sec = round(_num(m[1]) * 60)
        elif m := RE_MMSS.match(tok):
            duur_sec = int(m[1]) * 60 + int(m[2])
        elif m := (RE_KMH.match(tok) or RE_KMH2.match(tok) or RE_KMH3.match(tok)):
            # '9kmh' = loopsnelheid, '6/9kmh' = wandel-/loopsnelheid
            if m[2]:
                s.wandel_kmh, s.snelheid_kmh = _num(m[1]), _num(m[2])
            else:
                s.snelheid_kmh = _num(m[1])
        elif m := RE_KM.match(tok):
            s.afstand_km = _num(m[1])
        elif m := RE_HR.match(tok):
            s.hr_gem = int(m[1])
            s.hr_max = int(m[2]) if m[2] else None
        elif m := RE_ZONE.match(tok):
            s.hr_zone = int(m[1])
        elif m := RE_PIJN.match(tok):
            s.pijn_tijdens = int(m[1])
        else:
            rest.append(tok)

    # Tijden berekenen
    if s.patroon:
        s.totaal_loop_sec = s.herhalingen * s.loop_sec
        s.totaal_sec = s.herhalingen * (s.loop_sec + s.wandel_sec)
    elif duur_sec:
        s.patroon = f"{_fmt(round(duur_sec / 60, 1))}min"
        s.herhalingen, s.loop_sec, s.wandel_sec = 1, duur_sec, 0
        s.totaal_loop_sec = s.totaal_sec = duur_sec
    else:
        raise InvoerFout("Geef een patroon (bv. 2x(2w+2l)) of een duur (bv. 30min) op.")

    if s.pijn_tijdens is not None and not 0 <= s.pijn_tijdens <= 10:
        raise InvoerFout("Pijnscore moet tussen 0 en 10 liggen.")
    for hr in (s.hr_gem, s.hr_max):
        if hr is not None and not 30 <= hr <= 230:
            raise InvoerFout(f"Hartslag {hr} lijkt niet te kloppen.")
    if s.hr_gem and s.hr_max and s.hr_max < s.hr_gem:
        raise InvoerFout("Maximale hartslag is lager dan de gemiddelde; schrijf hr=gem/max.")
    if s.datum > vandaag:
        raise InvoerFout("Datum ligt in de toekomst.")

    # Afstand berekenen uit loopbandsnelheid als die er niet is
    for v in (s.snelheid_kmh, s.wandel_kmh):
        if v is not None and not 2 <= v <= 30:
            raise InvoerFout(f"Snelheid {_fmt(v)} km/u lijkt niet te kloppen.")
    if s.wandel_kmh and not s.wandel_sec:
        raise InvoerFout("Wandelsnelheid opgegeven, maar er wordt niet gewandeld in dit patroon.")

    # Afstand (lopen + wandelen) berekenen uit loopbandsnelheden als die er niet is
    if s.afstand_km is None and s.snelheid_kmh:
        wandel_tot = (s.herhalingen or 0) * (s.wandel_sec or 0)
        km = s.snelheid_kmh * s.totaal_loop_sec / 3600
        if s.wandel_kmh:
            km += s.wandel_kmh * wandel_tot / 3600
        s.afstand_km = round(km, 2)

    # Zone uit gemiddelde hartslag als zones zijn ingesteld
    if s.hr_zone is None and s.hr_gem and zones:
        s.hr_zone = bereken_zone(s.hr_gem, zones)

    if s.soort == "opbouw":
        s.schema_stap, _ = benader_stap(s.herhalingen, s.wandel_sec, s.loop_sec)

    s.notitie = " ".join(rest) or None
    return s


def bereken_zone(hr: int, grenzen: list[int]) -> int:
    for i, g in enumerate(grenzen, start=1):
        if hr <= g:
            return i
    return min(len(grenzen) + 1, 5)


def zoek_stap(n: int, wandel_sec: int, loop_sec: int) -> Optional[int]:
    for i, (sn, sw, sl) in enumerate(SCHEMA, start=1):
        if sn == n and round(sw * 60) == wandel_sec and round(sl * 60) == loop_sec:
            return i
    return None


def benader_stap(n: int, wandel_sec: int, loop_sec: int) -> tuple[int, bool]:
    """Stap uit het schema die het best past bij wat je deed.
    Exacte match, anders de stap met de dichtstbijzijnde totale looptijd
    (bij gelijke afstand: zelfde soort - wel/niet wandelen - en dan de lagere stap).
    Geeft (stap, exact)."""
    exact = zoek_stap(n, wandel_sec, loop_sec)
    if exact:
        return exact, True
    loop_min = n * loop_sec / 60
    doorlopend = wandel_sec == 0
    beste = min(range(1, len(SCHEMA) + 1),
                key=lambda i: (abs(schema_loopmin(i) - loop_min),
                               (SCHEMA[i - 1][1] == 0) != doorlopend, i))
    return beste, False


# --------------------------------------------------------------------------
# Advies voor de volgende opbouwtraining (pijnmonitoringsmodel)
# --------------------------------------------------------------------------
@dataclass
class Advies:
    stap: Optional[int]           # geadviseerde volgende stap (None = schema klaar)
    tekst: str
    huidig: Optional[int] = None  # stap van je laatste opbouwtraining


def advies(opbouw: list[dict]) -> Advies:
    """opbouw: opbouwsessies, oud -> nieuw.
    Elke dict heeft 'schema_stap', 'pijn_tijdens', 'pijn_ochtend'.
    Het advies gaat uit van wat je de laatste keer écht deed, dus als je
    zelf een stap overslaat of terug gaat, rekent het advies daarmee verder."""
    met_stap = [r for r in opbouw if r.get("schema_stap")]
    if not met_stap:
        return Advies(1, f"Begin met stap 1: {schema_tekst(1)}.", None)

    laatste = met_stap[-1]
    stap = laatste["schema_stap"]
    tijdens, ochtend = laatste.get("pijn_tijdens"), laatste.get("pijn_ochtend")

    def A(nieuw, tekst):
        return Advies(nieuw, tekst, stap)

    if ochtend is None:
        return A(stap, f"De ochtendscore van je laatste training ontbreekt. Vul die eerst in "
                       f"met /ochtend <0-10>. Tot die tijd: herhaal stap {stap} "
                       f"({schema_tekst(stap)}).")

    slechtste = max(tijdens or 0, ochtend)
    if slechtste > PIJN_TERUG:
        nieuw = max(1, stap - 1)
        return A(nieuw, f"Pijn {slechtste}/10 is te veel. Advies: terug naar stap {nieuw} "
                        f"({schema_tekst(nieuw)}). Blijft het zo, overleg dan met je fysio.")
    if slechtste > PIJN_OK:
        return A(stap, f"Pijn {slechtste}/10. Advies: herhaal stap {stap} "
                       f"({schema_tekst(stap)}) tot het ≤{PIJN_OK} blijft.")

    # Tel goede trainingen op deze stap, van achteren naar voren
    goed = 0
    for r in reversed(met_stap):
        if r["schema_stap"] != stap:
            break
        t, o = r.get("pijn_tijdens"), r.get("pijn_ochtend")
        if o is None or max(t or 0, o) > PIJN_OK:
            break
        goed += 1

    if goed < OK_SESSIES_NODIG:
        nog = OK_SESSIES_NODIG - goed
        return A(stap, f"Goed gegaan. Advies: stap {stap} ({schema_tekst(stap)}) "
                       f"nog {nog}x voor je verder gaat.")
    if stap >= len(SCHEMA):
        return A(None, "Opbouwschema afgerond! Je kunt naar 2x per week: 1 duurloop in je "
                       "hartslagzone en 1 intervaltraining. Bouw de duurloop met max. "
                       "~10% per week op.")
    return A(stap + 1, f"Goed gegaan. Advies: door naar stap {stap + 1} "
                       f"({schema_tekst(stap + 1)}).")


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------
KOLOMMEN = ["datum", "soort", "locatie", "patroon", "herhalingen", "loop_sec", "wandel_sec",
            "totaal_loop_sec", "totaal_sec", "afstand_km", "snelheid_kmh", "wandel_kmh", "hr_gem", "hr_max",
            "hr_zone", "pijn_tijdens", "pijn_ochtend", "schema_stap", "notitie"]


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


def db_opbouw() -> list[dict]:
    with _cursor() as cur:
        cur.execute("SELECT schema_stap, pijn_tijdens, pijn_ochtend FROM hardloop_sessies "
                    "WHERE soort = 'opbouw' ORDER BY datum, id")
        return cur.fetchall()


def db_laatste_opbouw() -> Optional[dict]:
    with _cursor() as cur:
        cur.execute("SELECT * FROM hardloop_sessies WHERE soort = 'opbouw' "
                    "ORDER BY datum DESC, id DESC LIMIT 1")
        return cur.fetchone()


def snelheid_tekst(r: Optional[dict]) -> str:
    if not r or not r.get("snelheid_kmh"):
        return ""
    if r.get("wandel_kmh"):
        return (f" Vorige keer: wandelen {_fmt(float(r['wandel_kmh']))}, "
                f"lopen {_fmt(float(r['snelheid_kmh']))} km/u.")
    return f" Vorige keer: lopen {_fmt(float(r['snelheid_kmh']))} km/u."


def db_plan_zetten(stap: int, bron: str) -> None:
    with _cursor() as cur:
        cur.execute("INSERT INTO hardloop_plan (stap, bron) VALUES (%s, %s)", (stap, bron))


def db_plan() -> Optional[dict]:
    """Gekozen stap, alleen als die na je laatste opbouwtraining is gekozen."""
    with _cursor() as cur:
        cur.execute(
            "SELECT * FROM hardloop_plan WHERE aangemaakt > COALESCE("
            "  (SELECT max(aangemaakt) FROM hardloop_sessies WHERE soort = 'opbouw'),"
            "  '-infinity') ORDER BY id DESC LIMIT 1")
        return cur.fetchone()


def db_migreer() -> None:
    """Oude invoer bijwerken: ontbrekende schema-stappen invullen en
    snelheden die als notitie ('6/9km') zijn opgeslagen omzetten."""
    with _cursor() as cur:
        cur.execute("SELECT id, herhalingen, wandel_sec, loop_sec FROM hardloop_sessies "
                    "WHERE soort = 'opbouw' AND schema_stap IS NULL AND herhalingen IS NOT NULL")
        for r in cur.fetchall():
            stap, _ = benader_stap(r["herhalingen"], r["wandel_sec"] or 0, r["loop_sec"] or 0)
            cur.execute("UPDATE hardloop_sessies SET schema_stap = %s WHERE id = %s",
                        (stap, r["id"]))
        cur.execute("SELECT * FROM hardloop_sessies WHERE snelheid_kmh IS NULL "
                    "AND notitie ~* '^[0-9]+([.,][0-9]+)?/[0-9]+([.,][0-9]+)?km$'")
        for r in cur.fetchall():
            w, l = (_num(x) for x in r["notitie"][:-2].split("/"))
            km = l * r["totaal_loop_sec"] / 3600
            km += w * (r["totaal_sec"] - r["totaal_loop_sec"]) / 3600
            cur.execute("UPDATE hardloop_sessies SET wandel_kmh = %s, snelheid_kmh = %s, "
                        "afstand_km = COALESCE(afstand_km, %s), notitie = NULL WHERE id = %s",
                        (w, l, round(km, 2), r["id"]))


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
SOORT_NAAM = {"opbouw": "Opbouw", "duur": "Duurloop", "interval": "Interval"}


DAGEN = ["ma", "di", "wo", "do", "vr", "za", "zo"]


def _dag(d: date) -> str:
    return f"{DAGEN[d.weekday()]} {d:%d-%m}"


def _mmss(sec: int) -> str:
    m, s = divmod(int(sec), 60)
    return f"{m}:{s:02d}" if s else f"{m} min"


def beschrijf(r: dict | Sessie) -> str:
    g = (lambda k: r.get(k)) if isinstance(r, dict) else (lambda k: getattr(r, k))
    regels = [f"*{_dag(g('datum'))}* · {SOORT_NAAM[g('soort')]} ({g('locatie')})"]
    regels.append(f"{g('patroon')} → {_mmss(g('totaal_loop_sec'))} lopen, "
                  f"{_mmss(g('totaal_sec'))} totaal")
    extra = []
    if g("afstand_km"):
        extra.append(f"{_fmt(float(g('afstand_km')))} km")
    if g("wandel_kmh") and g("snelheid_kmh"):
        extra.append(f"wandelen {_fmt(float(g('wandel_kmh')))} / lopen "
                     f"{_fmt(float(g('snelheid_kmh')))} km/u")
    elif g("snelheid_kmh"):
        extra.append(f"lopen {_fmt(float(g('snelheid_kmh')))} km/u")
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
    "`/loop band 2x(2w+2l) 6/9kmh hr=128/141 pijn=1`\n"
    "`/loop band 12min 9.5kmh hr=135/148 pijn=0`\n"
    "`/loop duur buiten 35min 6.1km hr=142/151 zone=2 pijn=1`\n"
    "`/loop interval 6x(3l+2w) hr=152/171 pijn=2`\n\n"
    "• soort: `band`/`opbouw`, `duur`, `interval`\n"
    "• `w` = wandelen/rust, `l` = lopen (minuten, 1.5 mag)\n"
    "• `9kmh` = loopsnelheid, `6/9kmh` (of `6/9km`) = wandelen/lopen\n"
    "• `hr=gem/max`, `zone=2`, `pijn=0-10`\n"
    "• `gisteren` of `4-12` voor een andere datum\n"
    "• overige tekst wordt een notitie\n\n"
    "`/ochtend 1` pijn de ochtend erna\n"
    "`/vorige` laatste trainingen\n"
    "`/volgende` advies + kiezen (knoppen)\n"
    "`/stap 3` zelf je volgende stap kiezen\n\n"
    "Heb je een stap gekozen, dan mag je bij /loop het patroon weglaten:\n"
    "`/loop band 6/9kmh hr=120 pijn=0`"
)


# --------------------------------------------------------------------------
# Telegram-handlers
# --------------------------------------------------------------------------
def _zones() -> Optional[list[int]]:
    z = os.environ.get("HARDLOPEN_ZONES")
    return [int(x) for x in z.split(",")] if z else None


async def cmd_loop(update, context):
    tekst = " ".join(context.args)
    if not tekst:
        await update.message.reply_text(HULP, parse_mode="Markdown")
        return
    plan = None
    try:
        s = parse_invoer(tekst, zones=_zones())
    except InvoerFout as e:
        # Geen patroon opgegeven? Dan de gekozen stap gebruiken.
        plan = await asyncio.to_thread(db_plan) if "Geef een patroon" in str(e) else None
        try:
            s = parse_invoer(f"{tekst} {schema_patroon(plan['stap'])}", zones=_zones()) if plan else None
        except InvoerFout:
            s = None
        if s is None or s.soort != "opbouw":
            await update.message.reply_text(f"⚠️ {e}\nZie /loophulp")
            return
    await asyncio.to_thread(db_opslaan, s)
    antwoord = "✅ Opgeslagen\n\n" + beschrijf(s)
    if s.soort == "opbouw":
        if plan:
            antwoord += f"\n\n(Patroon van je gekozen stap {plan['stap']} gebruikt.)"
        _, exact = benader_stap(s.herhalingen, s.wandel_sec, s.loop_sec)
        if not exact:
            antwoord += (f"\n\nStaat niet precies in het schema; telt als stap {s.schema_stap} "
                         f"({_fmt(schema_loopmin(s.schema_stap))} min lopen, het dichtst bij je "
                         f"{_fmt(s.totaal_loop_sec / 60)} min).")
        if s.pijn_tijdens is None:
            antwoord += "\n\nLet op: geen pijnscore opgegeven."
        antwoord += "\n\nStuur morgenochtend je pijnscore met /ochtend <0-10>."
    await update.message.reply_text(antwoord, parse_mode="Markdown")


def knoppen(adv: Advies, lijst: bool = False):
    """Keuzeknoppen rond je huidige stap; het advies krijgt een ✅."""
    from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup
    adv_nr = adv.stap or 0

    def knop(nr: int, label: str):
        merk = "✅ " if nr == adv_nr else ""
        return B(f"{merk}{label}", callback_data=f"stap:{nr}:{'a' if nr == adv_nr else 'e'}")

    if lijst:
        nrs = list(range(1, len(SCHEMA) + 1))
        rijen = [[knop(n, str(n)) for n in nrs[i:i + 4]] for i in range(0, len(nrs), 4)]
        return InlineKeyboardMarkup(rijen)

    h = adv.huidig
    if h is None:
        rij = [knop(1, "Stap 1")]
    else:
        rij = []
        if h > 1:
            rij.append(knop(h - 1, f"⬅️ Stap {h - 1}"))
        rij.append(knop(h, f"🔁 Stap {h}"))
        if h < len(SCHEMA):
            rij.append(knop(h + 1, f"➡️ Stap {h + 1}"))
    return InlineKeyboardMarkup([rij, [B("📋 Andere stap", callback_data=f"stap:lijst:{adv_nr}")]])


def _keuze_tekst(stap: int, bron: str, adv: Optional[Advies] = None) -> str:
    t = f"📌 Volgende training: stap {stap} ({bron}): {schema_tekst(stap)}."
    if bron == "eigen keuze" and adv and adv.stap and stap > adv.stap:
        t += (f"\nDat is sneller dan het advies (stap {adv.stap}). Prima, maar let goed op "
              f"je pijn tijdens het lopen en je ochtendscore.")
    t += "\nLoggen kan straks zonder patroon, bv. `/loop band 6/9kmh hr=120 pijn=0`."
    return t


async def _advies_met_knoppen(reply, kop: str = "", vorige: Optional[dict] = None):
    adv = advies(await asyncio.to_thread(db_opbouw))
    vorige = vorige or await asyncio.to_thread(db_laatste_opbouw)
    plan = await asyncio.to_thread(db_plan)
    tekst = kop
    if plan:
        tekst += _keuze_tekst(plan["stap"], plan["bron"]) + "\n\nAndere keuze maken?"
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
    kop = f"✅ Ochtendscore {score} opgeslagen bij {_dag(r['datum'])}."
    if r["soort"] == "opbouw":
        await _advies_met_knoppen(update.message.reply_text, kop + "\n\n", vorige=r)
    else:
        await update.message.reply_text(kop)


async def cmd_vorige(update, context):
    n = int(context.args[0]) if context.args and context.args[0].isdigit() else 3
    rijen = await asyncio.to_thread(db_laatste, min(n, 10))
    if not rijen:
        await update.message.reply_text("Nog geen trainingen vastgelegd.")
        return
    await update.message.reply_text("\n\n".join(beschrijf(r) for r in rijen),
                                    parse_mode="Markdown")


async def cmd_volgende(update, context):
    await _advies_met_knoppen(update.message.reply_text)


async def cmd_stap(update, context):
    try:
        stap = int(context.args[0])
        assert 1 <= stap <= len(SCHEMA)
    except (IndexError, ValueError, AssertionError):
        regels = "\n".join(f"{i}: {schema_tekst(i)}" for i in range(1, len(SCHEMA) + 1))
        await update.message.reply_text(f"Gebruik: /stap <1-{len(SCHEMA)}>\n\n{regels}")
        return
    adv = advies(await asyncio.to_thread(db_opbouw))
    bron = "advies" if stap == adv.stap else "eigen keuze"
    await asyncio.to_thread(db_plan_zetten, stap, bron)
    await update.message.reply_text(_keuze_tekst(stap, bron, adv), parse_mode="Markdown")


async def knop_stap(update, context):
    q = update.callback_query
    toegestaan = os.environ.get("HARDLOPEN_CHAT_ID")
    if toegestaan and str(q.message.chat.id) != toegestaan:
        await q.answer()
        return
    _, keuze, extra = q.data.split(":")
    adv = advies(await asyncio.to_thread(db_opbouw))
    if keuze == "lijst":
        await q.answer()
        await q.edit_message_reply_markup(reply_markup=knoppen(adv, lijst=True))
        return
    stap = int(keuze)
    bron = "advies" if extra == "a" else "eigen keuze"
    await asyncio.to_thread(db_plan_zetten, stap, bron)
    await q.answer(f"Stap {stap} gekozen")
    basis = (q.message.text or "").rsplit("\n\n", 1)[0]   # vraag onderaan weghalen
    basis = basis.split("📌")[0].rstrip()                    # eerdere keuze weghalen
    keuze_tekst = _keuze_tekst(stap, bron, adv)
    await q.edit_message_text(f"{basis}\n\n{keuze_tekst}" if basis else keuze_tekst,
                              parse_mode="Markdown")


async def cmd_loophulp(update, context):
    await update.message.reply_text(HULP, parse_mode="Markdown")


async def job_ochtendvraag(context):
    r = await asyncio.to_thread(db_open_ochtend)
    if r:
        await context.bot.send_message(
            chat_id=context.job.chat_id,
            text=f"Goedemorgen! Hoe voelt je knie na de training van gisteren "
                 f"({r['patroon']})? Stuur /ochtend <0-10>.")


def db_schema(pad: str) -> None:
    """Maakt de tabel aan als die nog niet bestaat (veilig om vaker te draaien)."""
    with open(pad, encoding="utf-8") as f, _cursor() as cur:
        cur.execute(f.read())


def registreer(application, ochtend_tijd: time = time(8, 30)) -> None:
    """Voegt de commando's toe. Met HARDLOPEN_CHAT_ID reageert de bot alleen op jou."""
    from telegram.ext import CallbackQueryHandler, CommandHandler, filters

    chat_id = os.environ.get("HARDLOPEN_CHAT_ID")
    alleen_ik = filters.Chat(chat_id=int(chat_id)) if chat_id else filters.ALL
    for naam, functie in [("loop", cmd_loop), ("ochtend", cmd_ochtend), ("vorige", cmd_vorige),
                          ("volgende", cmd_volgende), ("stap", cmd_stap),
                          ("loophulp", cmd_loophulp)]:
        application.add_handler(CommandHandler(naam, functie, filters=alleen_ik))
    application.add_handler(CallbackQueryHandler(knop_stap, pattern=r"^stap:"))

    if chat_id and application.job_queue:
        application.job_queue.run_daily(
            job_ochtendvraag,
            time=ochtend_tijd.replace(tzinfo=ZoneInfo("Europe/Amsterdam")),
            chat_id=int(chat_id), name="hardlopen_ochtendvraag")
