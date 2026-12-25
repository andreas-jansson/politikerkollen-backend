# Politikerkollen – backend

Hämtar öppna data om riksdagens ledamöter, lagrar dem i PostgreSQL och erbjuder dem via ett läs-API.
Webbplatsen finns i repot `politikerkollen-frontend`, där även projektbeskrivningen (PROJECT_SPEC.md) ligger.

## Kom igång

Kräver Python 3.12. Ingen databas behöver installeras: utan `DATABASE_URL` startas en PostgreSQL 16 i `.devdb/`.

```sh
python3.12 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/alembic upgrade head
.venv/bin/python -m app.cli import      # cirka 7 minuter första gången
.venv/bin/uvicorn app.main:app --port 8000 --reload
```

API-dokumentation: http://localhost:8000/docs. Tester: `.venv/bin/pytest`. Lint: `.venv/bin/ruff check .`

Med Docker: `docker compose up -d` och sedan `docker compose exec api python -m app.cli import`.

## Import

```sh
python -m app.cli import                                  # allt, riksmötena 2025/26 och 2026/27
python -m app.cli import --session 2024/25 --only votes   # äldre voteringar
python -m app.cli import --only members --only election   # bara personer och val
python -m app.cli import --only pay                       # bara arvodesregler
python -m app.cli import --only findings                  # bara konstaterade fel, första gången cirka 3 minuter
```

- Kan köras om när som helst utan dubbletter. En avbruten import kan bara startas igen.
- Om en källa är nere loggas felet, övriga källor körs vidare och befintlig data ligger kvar. Kommandot
  avslutas då med felkod 1.
- Schemalägg dagligen i produktion, till exempel `0 5 * * *` i cron. Valmyndigheten uppdaterar sin fil varje natt.
- Varje svar sparas oförändrat i `RAW_DATA_DIR` under sin sha256 och varje uppgift pekar på sitt källdokument.

## Källor

| Källa | Innehåll | Villkor |
|---|---|---|
| [Riksdagens öppna data](https://data.riksdagen.se/) | Personer, uppdrag, voteringar, motioner, interpellationer, frågor, kammarens protokoll, betänkanden | Fri, ange "Källa: Sveriges riksdag". Det ska framgå att riksdagen inte står bakom tjänsten. Bilder: "Foto: Sveriges riksdag" |
| [Valmyndigheten](https://www.val.se/valresultat-och-statistik/statistik-och-data) | Invalda i riksdagen 2026, efterträdare, personröster | Fri, ange Valmyndigheten |
| [Ledamöternas arvoden](https://www.riksdagen.se/sv/ledamoter-och-partier/ledamoternas-arvoden-och-villkor/ledamoternas-arvoden/), [Statsrådsarvodesnämnden](https://www.riksdagen.se/sv/kontakt-och-besok/riksdagens-myndigheter-och-namnder/statsradsarvodesnamnden/) | Beslutade månadsarvoden sedan 2006 respektive 1994 | Webbsidor, ange källa |
| [Lag 2016:1108](https://data.riksdagen.se/dokument/sfs-2016-1108.html), [lag 1989:185](https://data.riksdagen.se/dokument/sfs-1989-185.html) | Tillägg i procent av ledamotsarvodet | Fri |

Inget av API:erna kräver nyckel eller kostar något. Kontrollerat 2026-12-24.

## Viktiga regler i koden

- **Identitet:** riksdagens `intressent_id` avgör vem någon är. Valmyndighetens rader kopplas bara när namn, parti,
  valkrets, kön och födelseår stämmer och exakt en person passar (`app/importers/matching.py`). Övriga får
  `match_status = 'review'` och visas inte.
- **Historik:** uppdrag raderas aldrig. De som försvinner ur källan får `withdrawn_at`.
- **Okänt är inte noll:** saknade värden är `NULL` och räknas per import i `import_run.missing_fields`.
- **Arvoden:** `app/pay.py` räknar vad dagens roller ger rätt till per månad före skatt, inte vad som har betalats ut.
  För lediga görs ingen beräkning, eftersom riksdagen inte anger skälet. Om en webbsida eller lagtext har ändrats så
  att den inte går att tolka avbryts importen och de tidigare beloppen behålls. Läs då om källan och uppdatera
  `app/connectors/arvoden.py`. Procentsatserna gäller nuvarande lag, så beräkningen kan inte användas bakåt i tiden.
- **Frånvaro:** `/absence` jämför bara tjänstgörande ledamöter med minst 100 voteringar. Övriga får `share = null`.
- **Konstaterade fel** har två källor. Talmannens meddelanden läses automatiskt ur kammarens protokoll
  (`app/importers/findings.py`) och kopplas bara när namn, parti och plats i kammaren den dagen ger exakt en person.
  Ett meddelande som inte går att tolka säkert räknas som fel på datakällesidan, visas inte och försöks igen vid nästa
  import. Konstitutionsutskottets anmärkningar läses av en människa och förs in i `app/ku_findings.py`. Importen
  kontrollerar att varje citat står ordagrant i betänkandet. **Varje juni kommer ett nytt KU20 som måste läsas och
  läggas till, även i `REVIEWED`.** Bara anmärkningar om egna ekonomiska intressen är med.
- **Dataminimering:** föräldrar, bostadsort och folkbokföringskommun sparas inte i databasen. De finns kvar i
  rådatafilerna, som därför inte ska publiceras.

## Produktion

Sätt `ENVIRONMENT=production`, `DATABASE_URL` och `CORS_ORIGINS` (se `.env.example`). Kör `alembic upgrade head` före
ny version. Säkerhetskopiera databasen med `pg_dump`. `/health` svarar 200 när databasen nås.
