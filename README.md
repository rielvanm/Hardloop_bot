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

## Gebruik

```
/loop band 2x(2w+2l) 6/9kmh hr=128/141 pijn=1
/loop band 12min 9.5kmh hr=135/148 pijn=0
/loop duur buiten 35min 6.1km hr=142/151 zone=2 pijn=1
/loop interval 6x(3l+1.5w) hr=152/171 pijn=2 laatste blok zwaar
/ochtend 0
/volgende
/stap 4
/vorige 5
```

- `w` staat voor wandelen of rust, `l` voor lopen. Tijden zijn in minuten, dus 90 seconden is `1.5`.
- `9kmh` is je loopsnelheid, `6/9kmh` (of `6/9km`) is wandelen/lopen. De afstand wordt dan uitgerekend.
- Met `hr=gem/max` geef je je hartslag op, met `zone=2` je zone en met `pijn=0-10` je pijnscore.
- Met `gisteren` of `4-12` leg je een training van een andere dag vast.
- Alle tekst die de bot niet herkent, wordt opgeslagen als notitie.

## Advies en zelf kiezen
Na `/ochtend` en bij `/volgende` geeft de bot een advies met knoppen: **⬅️ stap terug**, **🔁 herhalen**, **➡️ verder** of **📋 andere stap**. Het advies heeft een ✅, maar jij beslist. Je keuze geldt voor je volgende training, en dan mag je bij `/loop` het patroon weglaten (`/loop band 6/9kmh hr=120 pijn=0`). Met `/stap 4` kies je zonder knoppen.

Doe je iets dat niet precies in het schema staat, bijvoorbeeld 4x(2w+2l)? Dan telt het als de stap met de dichtstbijzijnde looptijd, en het advies rekent vanaf daar verder. Sla je een stap over of ga je terug, dan past het advies zich dus vanzelf aan.

## Advies (pijnmonitoring)
- Je gaat pas een stap verder na **2 trainingen** waarbij de pijn tijdens het lopen en de ochtend erna **≤ 3** was.
- Bij een pijnscore van 4 of 5 herhaal je de stap.
- Bij een pijnscore boven 5 ga je een stap terug.

Het schema en deze grenzen staan bovenin `hardlopen.py`.

## Bijwerken
```bash
cd ~/hardloopbot && git pull && docker compose up -d --build
```

## Tests
```bash
pip install -r requirements.txt pytest && python -m pytest tests
```
