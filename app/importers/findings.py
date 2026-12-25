"""Konstaterade fel: talmannens meddelanden i kammaren och konstitutionsutskottets granskning."""

import logging
import re
from datetime import date

from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.connectors.http import SourceDataError
from app.connectors.riksdagen import RiksdagenClient
from app.importers.runs import import_run, parse_date
from app.ku_findings import KU_FINDINGS
from app.models import Assignment, Finding, Minutes, Person

log = logging.getLogger(__name__)
FIRST_YEAR = 2022  # Mandatperioden 2022-2026, som i personregistret.

# Lag (1996:810) 12 §: talmannen ska meddela kammaren när en ledamot inte har anmält i tid.
SIGNAL = re.compile(r"underlåtenhet att göra anmälan till|inte hade fullgjort skyldigheten", re.I)
NOTICE = re.compile(
    r"§ (?P<section>\d+) Meddelande om underlåtenhet att göra anmälan till ekonomiska registret "
    r"(?P<quote>Talmannen hade meddelat att (?P<name>[^().]{3,80}?) \((?P<party>[A-ZÅÄÖ]{1,3}|-)\) "
    r"inte hade fullgjort skyldigheten [^.]*?\.)(?P<rest>.*?)(?= § \d+ |$)"
)
CORRECTED = re.compile(r"Ledamoten hade dock gjort en anmälan i efterhand\.")


def parse_notices(text: str) -> list[dict]:
    """Alla meddelanden, eller SourceDataError om ett meddelande finns men inte går att läsa säkert."""
    notices = []
    for match in NOTICE.finditer(text):
        correction = CORRECTED.search(match["rest"])
        notices.append({
            "section": match["section"],
            "name": match["name"].strip(),
            "party": match["party"],
            "quotes": [match["quote"]] + ([correction[0]] if correction else []),
            "corrected": True if correction else None,
        })
    # Texten utan de tolkade meddelandena och innehållsförteckningens rubriker får inte ha några kvar.
    left = NOTICE.sub(" ", text)
    if (SIGNAL.search(text) and not notices) or "inte hade fullgjort skyldigheten" in left:
        raise SourceDataError("meddelande om ekonomiska registret går inte att tolka")
    return notices


def find_member(session: Session, name: str, party: str, day: date) -> Person | None:
    """Protokollet saknar person-ID. Namn, parti och plats i kammaren den dagen måste ge exakt en person."""
    matches = session.scalars(
        select(Person)
        .where(func.lower(Person.first_name + " " + Person.last_name) == name.lower(), Person.party_code == party)
        .where(
            select(Assignment.id)
            .where(Assignment.person_id == Person.id, Assignment.category == "kammaruppdrag")
            .where(Assignment.withdrawn_at.is_(None), Assignment.start_date <= day)
            .where(or_(Assignment.end_date.is_(None), Assignment.end_date >= day))
            .exists()
        )
    ).all()
    return matches[0] if len(matches) == 1 else None


def parliament_sessions(today: date) -> list[str]:
    """Riksmötet börjar i september."""
    last = today.year if today.month >= 9 else today.year - 1
    return [f"{y}/{(y + 1) % 100:02d}" for y in range(FIRST_YEAR, last + 1)]


def import_notices(session: Session, api: RiksdagenClient, sessions: list[str] | None = None) -> None:
    """Nya och ändrade protokoll. Ett protokoll som inte kan tolkas räknas som fel och läses om nästa gång."""
    with import_run(session, api.source_key, "kammarens protokoll") as progress:
        known = dict(session.execute(select(Minutes.external_id, Minutes.version)).all())
        for parliament_session in sessions or parliament_sessions(date.today()):
            for documents, _ in api.documents("prot", parliament_session):
                for document in documents:
                    if not progress.require(document, "dok_id", "datum", "systemdatum", "beteckning"):
                        continue
                    if known.get(document["dok_id"]) == document["systemdatum"]:
                        continue
                    try:
                        _import_minutes(session, api, parliament_session, document)
                    except SourceDataError as exc:
                        session.rollback()
                        log.error("%s: %s", document["dok_id"], exc)
                        progress.failed += 1
                        progress.missing["meddelande att granska"] += 1
                        continue
                    session.commit()  # Varje protokoll är komplett; ett avbrott kan återupptas.
        progress.imported = session.scalar(select(func.count()).select_from(Minutes))


def _import_minutes(session: Session, api: RiksdagenClient, parliament_session: str, document: dict) -> None:
    external_id, day = document["dok_id"], parse_date(document["datum"])
    if day is None:
        raise SourceDataError("ogiltigt datum")
    text, fetched = api.document_text(external_id)
    rows = []
    for notice in parse_notices(text):
        person = find_member(session, notice["name"], notice["party"], day)
        if person is None:
            raise SourceDataError(f"ingen säker träff för {notice['name']} ({notice['party']})")
        rows.append({
            "kind": "register",
            "person_id": person.id,
            "date": day,
            "role": "Riksdagsledamot",
            "title": "Lämnade inte uppgifter till riksdagens ekonomiska register i tid",
            "quotes": notice["quotes"],
            "corrected": notice["corrected"],
            "document_id": external_id,
            "section": notice["section"],
            "reference": f"Kammarens protokoll {parliament_session}:{document['beteckning']}, § {notice['section']}",
            "source_document_id": fetched.source_document_id,
        })
    session.execute(delete(Finding).where(Finding.document_id == external_id))
    if rows:
        session.execute(insert(Finding), rows)
    values = {
        "session": parliament_session, "date": day, "version": document["systemdatum"],
        "source_document_id": fetched.source_document_id,
    }
    session.execute(
        insert(Minutes)
        .values(external_id=external_id, **values)
        .on_conflict_do_update(index_elements=["external_id"], set_=values)
    )


def import_ku(session: Session, api: RiksdagenClient, findings=KU_FINDINGS) -> None:
    """Allt eller inget: stämmer inte ett citat eller en person behålls det som redan finns."""
    with import_run(session, api.source_key, "konstitutionsutskottets granskning") as progress:
        reports = {i: (api.document_text(i), api.document_info(i)) for i in {f.document_id for f in findings}}
        rows = []
        for f in findings:
            (text, fetched), info = reports[f.document_id]
            for quote in f.quotes:
                if quote not in text:
                    raise SourceDataError(f"{f.document_id} {f.section}: citatet finns inte i dokumentet: {quote[:60]}")
            person = session.scalar(select(Person).where(Person.riksdag_id == f.riksdag_id))
            if person is None or person.last_name != f.last_name:
                raise SourceDataError(f"{f.document_id} {f.section}: {f.last_name} finns inte med rätt person-ID")
            day = parse_date(info.get("datum"))
            if day is None:
                raise SourceDataError(f"{f.document_id}: datum saknas")
            rows.append({
                "kind": "ku", "person_id": person.id, "date": day, "role": f.role, "title": f.title,
                "quotes": list(f.quotes), "corrected": None, "document_id": f.document_id, "section": f.section,
                "reference": f"Betänkande {info['rm']}:{info['beteckning']}, avsnitt {f.section}",
                "source_document_id": fetched.source_document_id,
            })
        session.execute(delete(Finding).where(Finding.kind == "ku"))
        if rows:
            session.execute(insert(Finding), rows)
        progress.imported = len(rows)
