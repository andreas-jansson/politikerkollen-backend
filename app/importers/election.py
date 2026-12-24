from sqlalchemy import select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.connectors.http import SourceDataError
from app.connectors.valmyndigheten import ValmyndighetenClient
from app.importers.matching import Candidate, match
from app.importers.people import ensure_parties
from app.importers.runs import import_run, parse_date
from app.models import ElectionSeat, Person

GENDERS = {"M": "man", "K": "kvinna"}
KEY = ["election", "constituency_code", "party_code", "candidate_number"]


def import_seats(session: Session, api: ValmyndighetenClient) -> None:
    with import_run(session, api.source_key, "invalda ledamöter") as progress:
        rows, fetched = api.riksdag_members()
        if not rows:
            raise SourceDataError("Inga riksdagsledamöter i Valmyndighetens fil")
        people = [
            Candidate(p.id, p.first_name, p.last_name, p.party_code, p.constituency, p.birth_year, p.gender)
            for p in session.scalars(select(Person))
        ]
        ensure_parties(session, {r["Partiförkortning"] for r in rows})
        for row in rows:
            if not progress.require(
                row, "Valkretskod", "Partiförkortning", "Ledamot efternamn", "Kandidatnummer ledamot", "Valdag"
            ):
                continue
            election_date = parse_date(row["Valdag"])
            age = int(row["Ålder valdag"]) if row["Ålder valdag"].isdigit() else None
            values = {
                "election": row["Valtillfälle"],
                "constituency_code": row["Valkretskod"].zfill(2),
                "party_code": row["Partiförkortning"],
                "candidate_number": int(row["Kandidatnummer ledamot"]),
                "election_date": election_date,
                "constituency": row["Valkrets"],
                "seat_order": int(row["Mandat (invalsordning)"]) if row["Mandat (invalsordning)"].isdigit() else None,
                "first_name": row["Ledamot förnamn"].strip(),
                "last_name": row["Ledamot efternamn"].strip(),
                "age_on_election_day": age,
                "gender": GENDERS.get(row["Kön"]),
                "appointed_date": parse_date(row["Invalsdatum"]),
                "resigned_date": parse_date(row["Avgångsdatum"]),
                "elected_on_personal_votes": row["Personvald"].strip() == "Personvald",
                "source_document_id": fetched.source_document_id,
            }
            seat = Candidate(
                None, values["first_name"], values["last_name"], values["party_code"],
                values["constituency"], None, values["gender"],
            )
            result = match(seat, age, election_date, people)
            values |= {
                "person_id": result.person_id, "match_status": result.status, "match_basis": result.basis,
            }
            session.execute(
                insert(ElectionSeat)
                .values(**values)
                .on_conflict_do_update(
                    index_elements=KEY, set_={k: v for k, v in values.items() if k not in KEY}
                )
            )
            if result.status != "verified":
                progress.missing["säker koppling till person"] += 1
            progress.imported += 1


def import_personal_votes(session: Session, api: ValmyndighetenClient) -> None:
    with import_run(session, api.source_key, "personröster") as progress:
        votes, fetched = api.personal_votes()
        for code, number in session.execute(
            select(ElectionSeat.constituency_code, ElectionSeat.candidate_number).where(
                ElectionSeat.election == "Val_2026"
            )
        ).all():
            found = votes.get((code, number))
            if found is None:
                progress.missing["personröster"] += 1
                continue
            session.execute(
                update(ElectionSeat)
                .where(ElectionSeat.election == "Val_2026")
                .where(
                    tuple_(ElectionSeat.constituency_code, ElectionSeat.candidate_number) == (code, number)
                )
                .values(
                    personal_votes=found[0],
                    personal_vote_share=found[1],
                    votes_source_document_id=fetched.source_document_id,
                )
            )
            progress.imported += 1
