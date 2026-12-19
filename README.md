# Hardloopbot 👟

Een eigen Telegram-bot voor de opbouw na een knieblessure. Hij houdt je hardlooptrainingen bij (patroon, loopbandsnelheid, hartslag en pijnscore), slaat ze op in je FitNotes-PostgreSQL en geeft advies voor de volgende stap. In Grafana zie je de voortgang.

## Installeren op de Pi (192.168.2.36)

### 1. Nieuwe bot aanmaken in Telegram
1. Open een chat met **@BotFather** en stuur `/newbot`.
2. Kies een naam (bijvoorbeeld *Hardloopbot*) en een gebruikersnaam die eindigt op `bot`.
3. Bewaar de **token** die je krijgt (iets als `123456:ABC...`).

### 2. Code ophalen
```bash
cd ~
git clone https://github.com/rielvanm/Hardloop_bot.git hardloopbot
cd hardloopbot
```

### 3. Gegevens van de database opzoeken
```bash
docker ps --format '{{.Names}}\t{{.Ports}}' | grep -i postgres
docker exec <postgres-container> env | grep POSTGRES
```
De eerste regel geeft de naam van de container. Daarachter moet `0.0.0.0:5432->5432/tcp` staan. Met de tweede regel vind je de gebruiker (`POSTGRES_USER`), het wachtwoord (`POSTGRES_PASSWORD`) en de database (`POSTGRES_DB`).

### 4. Instellingen invullen
```bash
cp .env.example .env
nano .env
```
Vul `TELEGRAM_TOKEN` en `HARDLOPEN_DB` in. `HARDLOPEN_CHAT_ID` laat je voorlopig leeg. Opslaan doe je met `Ctrl+O`, Enter, `Ctrl+X`.

### 5. Starten
```bash
docker compose up -d --build
docker logs hardloopbot
```
In de log moet `Database OK` en `Hardloopbot gestart` staan. De tabel wordt automatisch aangemaakt, met je training van vrijdag 4 december al erin.

### 6. Bot aan jou koppelen
Stuur `/start` naar je nieuwe bot. Je krijgt dan je chat-id terug. Zet die in `.env` achter `HARDLOPEN_CHAT_ID=` en herstart de bot:
```bash
nano .env
docker compose up -d --force-recreate
```
Vanaf nu reageert de bot alleen op jou, en vraagt hij elke ochtend om 8:30 naar je pijnscore als je de dag ervoor hebt gelopen.

### 7. Grafana-dashboard
Ga in Grafana naar **Dashboards → New → Import**, upload `grafana_hardlopen.json` en kies je PostgreSQL-datasource.

## Twee trajecten

| Traject | Waar | Opbouw |
|---|---|---|
| ⚡ **Interval** | loopband | 4x 2 min op 9 km/u, met 0,5 km/u per stap naar 12,5 km/u (je niveau van voor de blessure); daarna 5x en 6x 2 min, en 4x en 5x 3 min |
| 🏃 **Duurloop** | buiten | van 2x(2w+2l) naar 30 min aan één stuk |

Elk traject heeft een eigen advies en eigen knoppen. Met `/schema` zie je beide schema's.

## Gebruik

```
/loop interval 4x(2l+2w) 6/9.5kmh hr=110/124 pijn=0
/loop duur 3x(2w+2l) hr=120/135 pijn=1
/loop duur 20min 3.1km hr=142/151 zone=2 pijn=1
/ochtend 0
/volgende
/stap interval 3
/schema
/vorige 5
```

- `interval` of `band` is een intervaltraining, standaard op de loopband. `duur` of `buiten` is een duurloop, standaard buiten.
- `l` staat voor lopen, `w` voor wandelen of rust. Tijden zijn in minuten, dus 90 seconden is `1.5`.
- `9kmh` is je loopsnelheid, `6/9kmh` (of `6/9km`) is wandelen/lopen. De afstand wordt dan uitgerekend.
- Met `hr=gem/max` geef je je hartslag op en met `pijn=0-10` je pijnscore. Bij interval is vooral je max belangrijk.
- Met `gisteren` of `4-12` leg je een training van een andere dag vast.
- Alle tekst die de bot niet herkent, wordt opgeslagen als notitie.

## Hartslagzones

| Zone | Hartslag |
|---|---|
| 🔵 1 | ≤ 125 |
| 🟢 2 | 126–137 |
| 🟡 3 | 138–148 |
| 🟠 4 | 149–160 |
| 🔴 5 | ≥ 161 |

- **Duurloop:** je gemiddelde hoort in zone 2 te liggen, en je max mag er ook niet bovenuit (≤ 137).
- **Interval:** je max hoort in zone 3 te liggen, hooguit de onderkant van zone 4 (≤ 152). Het gemiddelde zegt hier weinig, omdat de wandelstukken erin meetellen.

Na elke `/loop` krijg je een hartslagcheck. Kwam je bij interval boven de 152, dan adviseert de bot de stap te herhalen in plaats van sneller te gaan. Zo'n training telt dan ook niet mee als goede training. Bij de duurloop krijg je alleen het advies om rustiger te lopen; de tijd mag gewoon omhoog. De zone wordt automatisch berekend: bij duur uit je gemiddelde, bij interval uit je max. De grenzen staan bovenin `hardlopen.py` (`ZONES` en `HR_DOEL`).

## Advies en zelf kiezen
Na `/ochtend` en bij `/volgende` geeft de bot per traject een advies met knoppen: **⬅️ stap terug**, **🔁 herhalen**, **➡️ verder** of **📋 andere stap**. Het advies heeft een ✅, maar jij beslist. Je keuze geldt voor je volgende training in dat traject. Daarna mag je bij `/loop` het patroon weglaten, en bij interval ook de snelheid (`/loop interval hr=115 pijn=0`).

Doe je iets dat niet precies in het schema staat, dan telt het als de stap die er het dichtst bij ligt. Bij interval weegt 0,5 km/u verschil even zwaar als 2 min meer of minder werktijd. Het advies rekent verder vanaf wat je echt deed.

## Advies (pijnmonitoring)
- Je gaat pas een stap verder na **2 trainingen** waarbij de pijn tijdens het lopen en de ochtend erna **≤ 3** was.
- Bij een pijnscore van 4 of 5 herhaal je de stap.
- Bij een pijnscore boven 5 ga je een stap terug.

Beide schema's en deze grenzen staan bovenin `hardlopen.py`.

## Bijwerken
```bash
cd ~/hardloopbot && git pull && docker compose up -d --build
```

## Tests
```bash
pip install -r requirements.txt pytest && python -m pytest tests
```
