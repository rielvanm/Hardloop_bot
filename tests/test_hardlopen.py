import os
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from hardlopen import (Advies, InvoerFout, advies, benader_stap, bereken_zone, beschrijf,
                       knoppen, parse_invoer, schema_patroon, schema_tekst)

D = date(2026, 12, 19)


# ---------- invoer ----------
def test_interval_band():
    s = parse_invoer("band 4x(2w+2l) 6/9kmh hr=103 pijn=0", D)
    assert (s.soort, s.locatie, s.herhalingen, s.loop_sec, s.wandel_sec) == ("interval", "band", 4, 120, 120)
    assert (s.wandel_kmh, s.snelheid_kmh, s.afstand_km, s.schema_stap) == (6, 9, 2.0, 1)


def test_interval_woord_en_km_notatie():
    s = parse_invoer("interval 4x(2l+2w) 6/9.5 km hr=110/124 pijn=0", D)
    assert (s.soort, s.locatie, s.snelheid_kmh, s.notitie, s.schema_stap) == ("interval", "band", 9.5, None, 2)


def test_duur_standaard_buiten():
    s = parse_invoer("duur 3x(2w+2l) hr=120/135 pijn=1", D)
    assert (s.soort, s.locatie, s.schema_stap) == ("duur", "buiten", 2)
    s = parse_invoer("buiten 20min 3.1km hr=142/151 zone=2", D)
    assert (s.soort, s.totaal_sec, s.afstand_km, s.hr_zone, s.schema_stap) == ("duur", 1200, 3.1, 2, 9)
    assert parse_invoer("duur band 10min 9kmh", D).locatie == "band"


def test_spaties_datum_mmss_notitie():
    s = parse_invoer("duur 3x (1 w + 3 l) gisteren pijn = 0 lekker", D)
    assert s.schema_stap == 3 and s.datum == date(2026, 12, 18) and s.notitie == "lekker"
    assert parse_invoer("duur 32:30", D).totaal_sec == 1950


@pytest.mark.parametrize("tekst", ["band", "band 2x(2l+2l)", "band 2x(2w+2l) pijn=12",
                                   "duur 30min hr=160/140", "band 2x(2w+2l) 31-12",
                                   "interval 6x(3l+90w)", "duur 12min 6/9kmh",
                                   "band 2x(2w+2l) 90kmh"])
def test_fouten(tekst):
    with pytest.raises(InvoerFout):
        parse_invoer(tekst, D)


def test_zone():
    assert [bereken_zone(h, [125, 140, 155, 170]) for h in (120, 140, 141, 171)] == [1, 2, 3, 5]
    assert parse_invoer("duur 30min hr=150", D, zones=[125, 140, 155, 170]).hr_zone == 3


# ---------- stappen ----------
def test_benader_duur():
    assert benader_stap("duur", 3, 120, 120) == (2, True)
    assert benader_stap("duur", 4, 120, 120) == (3, False)   # 8 min -> 9 min
    assert benader_stap("duur", 1, 0, 660) == (5, False)     # 11 min doorlopend -> stap 5


def test_benader_interval():
    assert benader_stap("interval", 4, 120, 120, 9.0) == (1, True)
    assert benader_stap("interval", 4, 120, 120, 10.0) == (3, True)
    assert benader_stap("interval", 4, 120, 120, 10.2) == (3, False)
    assert benader_stap("interval", 3, 120, 120, 12.5) == (8, False)   # zoals 16 januari
    assert benader_stap("interval", 2, 120, 120, 9.0) == (1, False)
    assert benader_stap("interval", 6, 120, 120, 12.5) == (10, True)
    assert benader_stap("interval", 4, 120, 120, None)[0] == 1          # zonder snelheid


def test_schema_teksten():
    assert schema_patroon("interval", 2) == "4x(2l+2w)"
    assert schema_patroon("duur", 5) == "10min"
    assert "9,5 km/u" in schema_tekst("interval", 2)


# ---------- advies ----------
def r(stap, t, o):
    return {"schema_stap": stap, "pijn_tijdens": t, "pijn_ochtend": o}


@pytest.mark.parametrize("soort", ["duur", "interval"])
def test_advies(soort):
    assert advies(soort, []).stap == 1 and advies(soort, []).huidig is None
    assert "ontbreekt" in advies(soort, [r(1, 1, None)]).tekst
    assert "nog 1x" in advies(soort, [r(1, None, 1)]).tekst
    assert advies(soort, [r(1, 1, 1), r(1, 2, 0)]).stap == 2
    assert advies(soort, [r(1, 1, 1), r(1, 4, 0)]).stap == 1
    assert advies(soort, [r(2, 1, 1), r(3, 6, 2)]).stap == 2
    a = advies(soort, [r(1, 0, 1), r(3, 0, 0), r(3, 0, 0)])        # stap overgeslagen
    assert (a.huidig, a.stap) == (3, 4)


def test_advies_einde():
    assert advies("duur", [r(11, 0, 0), r(11, 0, 0)]).stap is None
    assert advies("interval", [r(12, 0, 0), r(12, 0, 0)]).stap is None


def test_knoppen():
    kb = knoppen(Advies("interval", 4, "x", 3)).inline_keyboard
    assert [b.text for b in kb[0]] == ["⬅️ Stap 2", "🔁 Stap 3", "✅ ➡️ Stap 4"]
    assert kb[0][2].callback_data == "stap:interval:4:a"
    assert kb[1][0].callback_data == "stap:interval:lijst:4"
    assert sum(len(x) for x in knoppen(Advies("interval", 4, "x", 3), lijst=True).inline_keyboard) == 12
    assert sum(len(x) for x in knoppen(Advies("duur", 1, "x", None), lijst=True).inline_keyboard) == 11
    assert all(len(b.callback_data) <= 64 for x in kb for b in x)


def test_beschrijf():
    t = beschrijf(parse_invoer("duur 35min 6.1km hr=142/151 zone=2 pijn=1", D))
    assert "Duurloop (buiten)" in t and "♥ 142/151" in t and "zone 2" in t
    t = beschrijf(parse_invoer("band 4x(2l+2w) 6/9kmh", D))
    assert "Interval (band)" in t and "wandelen 6 / lopen 9 km/u" in t


# ---------- hartslag ----------
def test_zones_maarten():
    from hardlopen import ZONES
    assert [bereken_zone(h, ZONES) for h in (124, 125, 126, 137, 138, 148, 149, 160, 161)] == \
        [1, 1, 2, 2, 3, 3, 4, 4, 5]


def test_hartslag_check_duur():
    from hardlopen import hartslag_check as hc
    assert hc("duur", None, None) is None
    assert hc("duur", 132, 136)[0] == "goed"
    assert hc("duur", 132, 141)[0] == "hoog"       # gem goed, maar max erboven
    assert hc("duur", 140, None)[0] == "hoog"
    assert hc("duur", 118, 124)[0] == "laag"


def test_hartslag_check_interval():
    from hardlopen import hartslag_check as hc
    assert hc("interval", 104, None)[0] == "goed" and "max" in hc("interval", 104, None)[1]
    assert hc("interval", 120, 136)[0] == "laag"
    assert hc("interval", 125, 145)[0] == "goed"
    assert hc("interval", 128, 152)[0] == "goed"
    assert hc("interval", 130, 155)[0] == "hoog"


def rh(stap, t, o, gem=None, mx=None):
    return {"schema_stap": stap, "pijn_tijdens": t, "pijn_ochtend": o, "hr_gem": gem, "hr_max": mx}


def test_advies_hartslag_interval():
    # pijn prima, maar max te hoog -> niet sneller
    a = advies("interval", [rh(3, 0, 0, 130, 145), rh(3, 0, 0, 135, 156)])
    assert a.stap == 3 and "hartslag" in a.tekst
    # te hoge training telt niet als goede training
    assert advies("interval", [rh(3, 0, 0, 130, 156), rh(3, 0, 0, 128, 146)]).stap == 3
    assert advies("interval", [rh(3, 0, 0, 130, 146), rh(3, 0, 0, 128, 146)]).stap == 4


def test_advies_hartslag_duur():
    a = advies("duur", [rh(3, 0, 0, 132, 136), rh(3, 0, 0, 134, 142)])
    assert a.stap == 4 and "rustiger" in a.tekst      # tijd mag omhoog, wel rustiger lopen


def test_zone_automatisch():
    from hardlopen import _zones
    os.environ.pop("HARDLOPEN_ZONES", None)
    assert parse_invoer("duur 20min hr=131/136", D, zones=_zones()).hr_zone == 2
    os.environ["HARDLOPEN_ZONES"] = ""
    assert _zones() == [125, 137, 148, 160]


def test_zone_interval_uit_max():
    from hardlopen import ZONES
    assert parse_invoer("interval 4x(2l+2w) hr=118/146", D, zones=ZONES).hr_zone == 3
    assert parse_invoer("interval 4x(2l+2w) hr=118", D, zones=ZONES).hr_zone == 1
