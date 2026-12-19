-- Hardloop-logboek voor de knie-opbouw
-- Uitvoeren in dezelfde PostgreSQL-database als FitNotes:
--   psql -U <gebruiker> -d <database> -f schema.sql

CREATE TABLE IF NOT EXISTS hardloop_sessies (
    id              SERIAL PRIMARY KEY,
    datum           DATE        NOT NULL DEFAULT CURRENT_DATE,
    aangemaakt      TIMESTAMPTZ NOT NULL DEFAULT now(),
    soort           TEXT        NOT NULL CHECK (soort IN ('opbouw', 'duur', 'interval')),
    locatie         TEXT        NOT NULL DEFAULT 'band' CHECK (locatie IN ('band', 'buiten')),
    patroon         TEXT,                 -- bv. '2x(2w+2l)' zoals ingevoerd
    herhalingen     INTEGER,
    loop_sec        INTEGER,              -- hardlooptijd per herhaling
    wandel_sec      INTEGER,              -- wandel-/rusttijd per herhaling
    totaal_loop_sec INTEGER     NOT NULL, -- totale tijd hardlopen
    totaal_sec      INTEGER     NOT NULL, -- totale duur incl. wandelen
    afstand_km      NUMERIC(5,2),
    snelheid_kmh    NUMERIC(4,1),         -- loopsnelheid (loopband)
    wandel_kmh      NUMERIC(4,1),         -- wandelsnelheid (loopband)
    hr_gem          INTEGER CHECK (hr_gem BETWEEN 30 AND 230),
    hr_max          INTEGER CHECK (hr_max BETWEEN 30 AND 230),
    hr_zone         INTEGER CHECK (hr_zone BETWEEN 1 AND 5),
    pijn_tijdens    INTEGER CHECK (pijn_tijdens BETWEEN 0 AND 10),
    pijn_ochtend    INTEGER CHECK (pijn_ochtend BETWEEN 0 AND 10),
    schema_stap     INTEGER,              -- stap uit het opbouwschema (alleen bij 'opbouw')
    notitie         TEXT
);

-- Voor als de tabel al bestond zonder wandelsnelheid
ALTER TABLE hardloop_sessies ADD COLUMN IF NOT EXISTS wandel_kmh NUMERIC(4,1);

CREATE INDEX IF NOT EXISTS hardloop_sessies_datum_idx ON hardloop_sessies (datum);

-- Eerste training (vrijdag 4 december 2026): wandelen 6 km/u, lopen 9 km/u.
-- Pijnscores waren niet bekend; vul ze aan als je ze nog weet.
INSERT INTO hardloop_sessies
    (datum, soort, locatie, patroon, herhalingen, loop_sec, wandel_sec,
     totaal_loop_sec, totaal_sec, afstand_km, snelheid_kmh, wandel_kmh,
     schema_stap, notitie)
SELECT '2026-12-04', 'opbouw', 'band', '2x(2w+2l)', 2, 120, 120, 240, 480,
       1.00, 9.0, 6.0, 1, 'Eerste training na blessure'
WHERE NOT EXISTS (SELECT 1 FROM hardloop_sessies WHERE datum = '2026-12-04');

-- Bestond de training van 4-12 al zonder snelheden? Dan worden ze hier aangevuld.
UPDATE hardloop_sessies SET snelheid_kmh = 9.0, wandel_kmh = 6.0, afstand_km = 1.00
WHERE datum = '2026-12-04' AND soort = 'opbouw' AND snelheid_kmh IS NULL;

-- Gekozen volgende stap per traject (via de knoppen of /stap).
-- Geldt tot je volgende training in dat traject.
CREATE TABLE IF NOT EXISTS hardloop_plan (
    id          SERIAL PRIMARY KEY,
    aangemaakt  TIMESTAMPTZ NOT NULL DEFAULT now(),
    soort       TEXT,
    stap        INTEGER     NOT NULL,
    bron        TEXT        NOT NULL CHECK (bron IN ('advies', 'eigen keuze'))
);
ALTER TABLE hardloop_plan ADD COLUMN IF NOT EXISTS soort TEXT;
-- Keuzes uit de versie zonder trajecten vervallen
UPDATE hardloop_plan SET soort = 'oud' WHERE soort IS NULL;
