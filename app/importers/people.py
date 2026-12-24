import hashlib
import re
import unicodedata
from datetime import date

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.connectors.http import Fetched, SourceDataError
from app.connectors.riksdagen import RiksdagenClient, as_list
from app.importers.runs import Progress, clean, import_run, parse_date
from app.models import Assignment, Party, Person

PARTIES = {
    "S": "Socialdemokraterna",
    "M": "Moderaterna",
    "SD": "Sverigedemokraterna",
    "C": "Centerpartiet",
    "V": "Vänsterpartiet",
    "KD": "Kristdemokraterna",
    "L": "Liberalerna",
    "MP": "Miljöpartiet",
    "-": "Partilös",
}
# Dataminimering: "Föräldrar" och "Bostadsort" finns i källan men hör inte till uppdraget.
BIOGRAPHY_SECTIONS = [
    "Uppdrag inom riksdag och regering",
    "Uppdrag inom statliga myndigheter m.m.",
    "Kommunala uppdrag",
    "Uppdrag inom förenings- och näringsliv",
    "Anställningar",
    "Utbildning",
]
MIN_MEMBERS = 300
# Personer med plats i kammaren eller regeringen från och med mandatperioden 2022-2026 tas med.
RELEVANT_SINCE = date(2022, 9, 26)
SEAT_CATEGORIES = {"kammaruppdrag", "talmansuppdrag", "Departement"}


def sort_key(last: str, first: str) -> str:
    """Svensk bokstavsordning oberoende av databasens collation: å, ä, ö efter z."""
    text = f"{last}, {first}".lower()
    text = text.translate(str.maketrans({"å": "{", "ä": "|", "æ": "|", "ö": "}", "ø": "}"}))
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def make_slug(first: str, last: str, riksdag_id: str) -> str:
    text = f"{first} {last}".lower().translate(str.maketrans("åäöæø", "aaoao"))
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    suffix = hashlib.sha256(riksdag_id.encode()).hexdigest()[:6]
    return f"{re.sub(r'[^a-z0-9]+', '-', text).strip('-')}-{suffix}"


def ensure_parties(session: Session, codes: set[str]) -> None:
    rows = [{"code": c, "name": PARTIES.get(c, c)} for c in codes if c]
    if rows:
        session.execute(insert(Party).values(rows).on_conflict_do_nothing())


def _assignments(raw: dict) -> list[dict]:
    return as_list((raw.get("personuppdrag") or {}).get("uppdrag"))


def is_relevant(raw: dict) -> bool:
    return any(
        a.get("typ") in SEAT_CATEGORIES and (parse_date(a.get("tom")) or date.max) >= RELEVANT_SINCE
        for a in _assignments(raw)
    )


def is_on_leave(raw: dict, today: date) -> bool:
    return any(
        a.get("typ") == "kammaruppdrag"
        and a.get("roll_kod") == "Riksdagsledamot"
        and a.get("status") == "Ledig"
        and (parse_date(a.get("from")) or date.min) <= today <= (parse_date(a.get("tom")) or date.max)
        for a in _assignments(raw)
    )


def _biography(raw: dict) -> list[dict]:
    found = {
        entry.get("kod"): "\n".join(t for t in as_list(entry.get("uppgift")) if isinstance(t, str) and t.strip())
        for entry in as_list((raw.get("personuppgift") or {}).get("uppgift"))
        if entry.get("typ") == "biografi"
    }
    return [{"section": s, "text": found[s]} for s in BIOGRAPHY_SECTIONS if found.get(s)]


def upsert_person(session: Session, raw: dict, fetched: Fetched, progress: Progress, current: bool):
    if not progress.require(raw, "intressent_id", "tilltalsnamn", "efternamn"):
        return None
    riksdag_id = raw["intressent_id"]
    first, last = raw["tilltalsnamn"].strip(), raw["efternamn"].strip()
    party = clean(raw.get("parti"))
    ensure_parties(session, {party} if party else set())
    year = clean(raw.get("fodd_ar"))
    for field in ("parti", "valkrets", "fodd_ar", "bild_url_192"):
        if not raw.get(field):
            progress.missing[field] += 1
    values = {
        "first_name": first,
        "last_name": last,
        "sort_name": sort_key(last, first),
        "birth_year": int(year) if year and year.isdigit() else None,
        "gender": clean(raw.get("kon")),
        "party_code": party,
        "constituency": clean(raw.get("valkrets")),
        "status_text": clean(raw.get("status")),
        "is_current": current,
        "on_leave": not current and is_on_leave(raw, date.today()),
        "photo_url": clean(raw.get("bild_url_192")),
        "biography": _biography(raw),
        "source_document_id": fetched.source_document_id,
        "source_url": f"https://data.riksdagen.se/personlista/?iid={riksdag_id}&utformat=html",
        "updated_at": func.now(),
    }
    person_id = session.scalar(
        insert(Person)
        .values(riksdag_id=riksdag_id, slug=make_slug(first, last, riksdag_id), **values)
        # slug ändras aldrig, så att länkar håller även om någon byter namn.
        .on_conflict_do_update(index_elements=["riksdag_id"], set_=values)
        .returning(Person.id)
    )
    _sync_assignments(session, person_id, riksdag_id, raw, fetched)
    progress.imported += 1
    return person_id


def _sync_assignments(session: Session, person_id, riksdag_id: str, raw: dict, fetched: Fetched) -> None:
    rows = {}
    for item in _assignments(raw):
        if not item.get("organ_kod") or not item.get("roll_kod"):
            continue
        # Slutdatum ingår inte i nyckeln: det ändras när någon lämnar ett uppdrag i förtid.
        parts = (
            riksdag_id, item.get("typ"), item["organ_kod"], item["roll_kod"], item.get("status"),
            item.get("from"), item.get("ordningsnummer"),
        )
        key = hashlib.sha256("|".join(p or "" for p in parts).encode()).hexdigest()
        # Källan har ibland en extra rad som slutar samma dag som den börjar. Den längsta gäller.
        end = parse_date(item.get("tom"))
        if key in rows and (rows[key]["end_date"] or date.max) >= (end or date.max):
            continue
        names = [t for t in as_list(item.get("uppgift")) if isinstance(t, str) and t.strip()]
        rows[key] = {
            "natural_key": key,
            "person_id": person_id,
            "organ_code": item["organ_kod"],
            "organ_name": names[0].strip() if names else None,
            "role": item["roll_kod"],
            "status": clean(item.get("status")),
            "category": item.get("typ") or "okänd",
            "start_date": parse_date(item.get("from")),
            "end_date": end,
            "withdrawn_at": None,
            "source_document_id": fetched.source_document_id,
        }
    if rows:
        statement = insert(Assignment).values(list(rows.values()))
        changed = ("organ_name", "end_date", "withdrawn_at", "source_document_id")
        session.execute(
            statement.on_conflict_do_update(
                index_elements=["natural_key"], set_={c: statement.excluded[c] for c in changed}
            )
        )
    session.execute(
        update(Assignment)
        .where(Assignment.person_id == person_id, Assignment.withdrawn_at.is_(None))
        .where(Assignment.natural_key.not_in(rows))
        .values(withdrawn_at=func.now())
    )


def import_current_members(session: Session, api: RiksdagenClient) -> None:
    with import_run(session, api.source_key, "ledamöter") as progress:
        people, fetched = api.current_members()
        if len(people) < MIN_MEMBERS:
            raise SourceDataError(f"Bara {len(people)} ledamöter i svaret; avbryter för att inte avaktivera övriga")
        ids = [p for raw in people if (p := upsert_person(session, raw, fetched, progress, current=True))]
        session.execute(
            update(Person).where(Person.is_current, Person.id.not_in(ids)).values(is_current=False)
        )


def import_other_people(session: Session, api: RiksdagenClient) -> None:
    """Lediga ledamöter, statsråd och de som har lämnat riksdagen sedan RELEVANT_SINCE."""
    with import_run(session, api.source_key, "lediga, tidigare och statsråd") as progress:
        people, fetched = api.all_people()
        if len(people) < MIN_MEMBERS:
            raise SourceDataError(f"Bara {len(people)} personer i svaret")
        serving = set(session.scalars(select(Person.riksdag_id).where(Person.is_current)))
        for raw in people:
            if raw.get("intressent_id") not in serving and is_relevant(raw):
                upsert_person(session, raw, fetched, progress, current=False)


def ensure_people(session: Session, api: RiksdagenClient, riksdag_ids: set[str], progress: Progress) -> dict:
    """Hämtar tidigare ledamöter och ersättare som förekommer i voteringar men saknas i registret."""
    known = dict(session.execute(select(Person.riksdag_id, Person.id)).all())
    for riksdag_id in sorted(riksdag_ids - known.keys()):
        raw, fetched = api.person(riksdag_id)
        if raw is None:
            progress.missing["okänd person"] += 1
            continue
        if person_id := upsert_person(session, raw, fetched, Progress(), current=False):
            known[riksdag_id] = person_id
        session.commit()
    return known
