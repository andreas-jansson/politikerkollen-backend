from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.connectors.riksdagen import RiksdagenClient, as_list
from app.importers.runs import clean, import_run, parse_date
from app.models import Document, DocumentAuthor, Person

TYPES = {"mot": "motioner", "ip": "interpellationer", "fr": "skriftliga frågor"}


def import_documents(session: Session, api: RiksdagenClient, doc_type: str, parliament_session: str) -> None:
    with import_run(session, api.source_key, f"{TYPES[doc_type]} {parliament_session}") as progress:
        people = dict(session.execute(select(Person.riksdag_id, Person.id)).all())
        for documents, fetched in api.documents(doc_type, parliament_session):
            for raw in documents:
                if not progress.require(raw, "dok_id", "titel"):
                    continue
                values = {
                    "type": doc_type,
                    "subtype": clean(raw.get("subtyp")),
                    "session": raw.get("rm") or parliament_session,
                    "designation": clean(raw.get("beteckning")),
                    "title": raw["titel"].strip(),
                    "subtitle": clean(raw.get("undertitel")),
                    "date": parse_date(raw.get("datum")),
                    "status": clean(raw.get("status")),
                    "source_document_id": fetched.source_document_id,
                    "source_url": f"https://data.riksdagen.se/dokument/{raw['dok_id']}.html",
                }
                document_id = session.scalar(
                    insert(Document)
                    .values(external_id=raw["dok_id"], **values)
                    .on_conflict_do_update(index_elements=["external_id"], set_=values)
                    .returning(Document.id)
                )
                # Frågor listar även statsrådet som svarar; bara undertecknare är författare.
                signers = {
                    i.get("intressent_id")
                    for i in as_list((raw.get("dokintressent") or {}).get("intressent"))
                    if i.get("roll") == "undertecknare"
                }
                if not signers:
                    progress.missing["undertecknare"] += 1
                session.execute(delete(DocumentAuthor).where(DocumentAuthor.document_id == document_id))
                authors = [{"document_id": document_id, "person_id": people[s]} for s in signers if s in people]
                if authors:
                    session.execute(insert(DocumentAuthor), authors)
                progress.imported += 1
            session.commit()
