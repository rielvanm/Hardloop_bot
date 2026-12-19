from datetime import date

import pytest

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from hardlopen import InvoerFout, advies, bereken_zone, beschrijf, parse_invoer

D = date(2026, 12, 5)


def test_opbouw_band():
    s = parse_invoer("band 2x(2w+2l) hr=128/141 pijn=1", D)
    assert (s.soort, s.locatie, s.herhalingen, s.loop_sec, s.wandel_sec) == ("opbouw", "band", 2, 120, 120)
    assert (s.totaal_loop_sec, s.totaal_sec, s.schema_stap) == (240, 480, 1)
    assert (s.hr_gem, s.hr_max, s.pijn_tijdens) == (128, 141, 1)


def test_spaties_en_volgorde():
    s = parse_invoer("band 3x (1 w + 3 l) hr = 130 / 150 pijn = 0", D)
    assert s.schema_stap == 3 and s.hr_max == 150 and s.pijn_tijdens == 0


def test_aaneengesloten_met_snelheid():
    s = parse_invoer("band 12min 9.5kmh pijn=0", D)
    assert s.schema_stap == 6 and s.afstand_km == 1.9


def test_duurloop_buiten():
    s = parse_invoer("duur buiten 35min 6,1km hr=142/151 zone=2 pijn=1 lekker gelopen", D)
    assert (s.soort, s.locatie, s.totaal_sec, s.afstand_km, s.hr_zone) == ("duur", "buiten", 2100, 6.1, 2)
    assert s.notitie == "lekker gelopen" and s.schema_stap is None


def test_interval_en_zone_berekend():
    with pytest.raises(InvoerFout):
        parse_invoer("interval 6x(3l+90r)", D)  # 90 = minuten -> fout
    s = parse_invoer("interval 6x(3l+1.5r) hr=152/171", D, zones=[125, 140, 155, 170])
    assert s.wandel_sec == 90 and s.totaal_loop_sec == 1080 and s.hr_zone == 3


def test_datum():
    assert parse_invoer("band 2x(2w+2l) gisteren", D).datum == date(2026, 12, 4)
    assert parse_invoer("band 2x(2w+2l) 4-12", D).datum == date(2026, 12, 4)


def test_mmss():
    assert parse_invoer("duur 32:30", D).totaal_sec == 1950


@pytest.mark.parametrize("tekst", ["band", "band 2x(2l+2l)", "band 2x(2w+2l) pijn=12",
                                   "duur 30min hr=160/140", "band 2x(2w+2l) 9-12"])
def test_fouten(tekst):
    with pytest.raises(InvoerFout):
        parse_invoer(tekst, D)


def r(stap, t, o):
    return {"schema_stap": stap, "pijn_tijdens": t, "pijn_ochtend": o}


def test_advies():
    assert advies([]).stap == 1
    assert "ontbreekt" in advies([r(1, 1, None)]).tekst
    assert "nog 1x" in advies([r(1, None, 1)]).tekst     # tijdens onbekend mag
    assert "nog 1x" in advies([r(1, 1, 1)]).tekst
    assert advies([r(1, 1, 1), r(1, 2, 0)]).stap == 2
    assert advies([r(1, 1, 1), r(1, 4, 0)]).stap == 1          # herhalen
    assert advies([r(2, 1, 1), r(3, 6, 2)]).stap == 2          # terug
    assert advies([r(1, 0, 0), r(1, 5, 0), r(1, 1, 0)]).stap == 1  # telling opnieuw
    assert advies([r(11, 0, 0), r(11, 0, 0)]).stap is None


def test_zone():
    assert [bereken_zone(h, [125, 140, 155, 170]) for h in (120, 140, 141, 171)] == [1, 2, 3, 5]


def test_beschrijf():
    t = beschrijf(parse_invoer("duur 35min 6.1km hr=142/151 zone=2 pijn=1", D))
    assert "♥ 142/151" in t and "zone 2" in t


def test_snelheden():
    s = parse_invoer("band 2x(2w+2l) 6/9kmh pijn=0", D)
    assert (s.wandel_kmh, s.snelheid_kmh, s.afstand_km) == (6, 9, 1.0)   # 0,6 + 0,4 km
    s = parse_invoer("band 2x(2w+2l) kmh=6/9", D)
    assert (s.wandel_kmh, s.snelheid_kmh) == (6, 9)
    s = parse_invoer("band 2x(2w+2l) 6 / 9,5 km/u", D)
    assert (s.wandel_kmh, s.snelheid_kmh) == (6, 9.5)
    s = parse_invoer("band 12min 9kmh", D)
    assert (s.wandel_kmh, s.snelheid_kmh, s.afstand_km) == (None, 9, 1.8)
    assert "wandelen 6 / lopen 9 km/u" in beschrijf(parse_invoer("band 2x(2w+2l) 6/9kmh", D))
    with pytest.raises(InvoerFout):
        parse_invoer("band 12min 6/9kmh", D)   # geen wandelstuk
    with pytest.raises(InvoerFout):
        parse_invoer("band 2x(2w+2l) 90kmh", D)


def test_snelheid_als_km():
    s = parse_invoer("band 4x(2w+2l) 6/9 km hr=103 pijn=0", D)
    assert (s.wandel_kmh, s.snelheid_kmh, s.notitie) == (6, 9, None)
    assert parse_invoer("duur 30min 5km", D).afstand_km == 5     # gewone afstand blijft


def test_stap_benaderen():
    from hardlopen import benader_stap
    assert benader_stap(3, 120, 120) == (2, True)
    assert benader_stap(4, 120, 120) == (3, False)    # 8 min lopen -> stap 3 (9 min)
    assert benader_stap(1, 0, 660) == (5, False)      # 11 min: gelijk tussen 10 en 12 -> lager
    assert parse_invoer("band 4x(2w+2l)", D).schema_stap == 3


def test_advies_huidig_en_overslaan():
    # stap 2 overgeslagen naar stap 3-niveau, goed gegaan -> verder rekenen vanaf 3
    a = advies([r(1, 0, 1), r(2, 0, 0), r(3, 0, 0)])
    assert (a.huidig, a.stap) == (3, 3) and "nog 1x" in a.tekst
    a = advies([r(3, 0, 0), r(3, 0, 0)])
    assert (a.huidig, a.stap) == (3, 4)
    assert advies([]).huidig is None


def test_knoppen():
    from hardlopen import Advies, knoppen
    kb = knoppen(Advies(4, "x", 3)).inline_keyboard
    labels = [b.text for b in kb[0]]
    assert labels == ["⬅️ Stap 2", "🔁 Stap 3", "✅ ➡️ Stap 4"]
    assert kb[0][2].callback_data == "stap:4:a" and kb[0][0].callback_data == "stap:2:e"
    assert [b.text for b in knoppen(Advies(1, "x", 1)).inline_keyboard[0]] == ["✅ 🔁 Stap 1", "➡️ Stap 2"]
    lijst = knoppen(Advies(4, "x", 3), lijst=True).inline_keyboard
    assert sum(len(rij) for rij in lijst) == 11
