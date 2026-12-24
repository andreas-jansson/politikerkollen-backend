import logging
from collections import Counter, defaultdict

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.connectors.http import SourceUnavailable
from app.connectors.riksdagen import RiksdagenClient, plain_text
from app.importers.people import ensure_people
from app.importers.runs import clean, import_run, parse_date
from app.models import Ballot, BallotPartyTally, Vote

log = logging.getLogger(__name__)
CHOICES = {"Ja": "yes", "Nej": "no", "Avstår": "abstain", "Frånvarande": "absent"}


def majority(tally: Counter) -> str | None:
    """Alternativet flest i partiet röstade på. Frånvaro räknas inte; lika antal ger None."""
    ranked = Counter({c: tally[c] for c in ("yes", "no", "abstain") if tally[c]}).most_common(2)
    if not ranked or (len(ranked) == 2 and ranked[0][1] == ranked[1][1]):
        return None
    return ranked[0][0]


def import_votes(session: Session, api: RiksdagenClient, parliament_session: str) -> None:
    with import_run(session, api.source_key, f"voteringar {parliament_session}") as progress:
        details = {}
        for documents, _ in api.documents("votering", parliament_session):
            for d in documents:
                details[(d.get("beteckning"), d.get("tempbeteckning") or "0")] = d
        fetched, ballots = api.votes(parliament_session)
        ballots = list(ballots)
        people = ensure_people(
            session, api, {r["intressent_id"] for _, rows in ballots for r in rows if r.get("intressent_id")},
            progress,
        )
        for prefix, rows in ballots:
            head = rows[0]
            if not progress.require(head, "votering_id", "beteckning", "rm"):
                continue
            detail = details.get((head["beteckning"], head["punkt"] or "0"), {})
            day = parse_date(head.get("datum")) or parse_date(detail.get("datum"))
            if day is None:
                progress.missing["datum"] += 1
            is_report = int(head["punkt"] or 0) > 0
            report_id = f"{prefix}{head['beteckning']}" if is_report else None
            title = clean(detail.get("undertitel")) or clean((detail.get("titel") or "").removeprefix("Omröstning:"))
            document_id = report_id or detail.get("dok_id")
            totals, by_party, votes = Counter(), defaultdict(Counter), {}
            for row in rows:
                choice = CHOICES.get(row.get("rost"))
                person_id = people.get(row.get("intressent_id"))
                if choice is None or person_id is None:
                    progress.failed += 1
                    progress.missing["rost" if choice is None else "person"] += 1
                    continue
                party = clean(row.get("parti")) or "-"
                votes[person_id] = {
                    "person_id": person_id, "choice": choice, "party_code": party,
                    "constituency": clean(row.get("valkrets")),
                }
                totals[choice] += 1
                by_party[party][choice] += 1
            values = {
                "session": head["rm"],
                "designation": head["beteckning"],
                "point": int(head["punkt"] or 0),
                "date": day,
                "subject": clean(head.get("avser")),
                "title": title,
                "committee": clean(detail.get("organ")) if is_report else None,
                "report_id": report_id,
                **{c: totals[c] for c in ("yes", "no", "abstain", "absent")},
                "source_document_id": fetched.source_document_id,
                "source_url": f"https://data.riksdagen.se/dokument/{document_id}.html"
                if document_id
                else fetched.url,
            }
            ballot_id = session.scalar(
                insert(Ballot)
                .values(external_id=head["votering_id"].upper(), **values)
                .on_conflict_do_update(index_elements=["external_id"], set_=values)
                .returning(Ballot.id)
            )
            session.execute(delete(Vote).where(Vote.ballot_id == ballot_id))
            session.execute(delete(BallotPartyTally).where(BallotPartyTally.ballot_id == ballot_id))
            if votes:
                session.execute(insert(Vote), [{**v, "ballot_id": ballot_id} for v in votes.values()])
                session.execute(
                    insert(BallotPartyTally),
                    [
                        {"ballot_id": ballot_id, "party_code": party, "majority": majority(tally)}
                        | {c: tally[c] for c in ("yes", "no", "abstain", "absent")}
                        for party, tally in by_party.items()
                    ],
                )
            progress.imported += 1
            session.commit()  # Varje votering är komplett; ett avbrott kan återupptas.


def import_proposals(session: Session, api: RiksdagenClient, parliament_session: str) -> None:
    """Förslagspunktens rubrik och text ur betänkandet: vad voteringen faktiskt gällde.

    Bara betänkanden som saknar uppgiften hämtas, så importen kan återupptas.
    """
    with import_run(session, api.source_key, f"förslagspunkter {parliament_session}") as progress:
        reports = session.scalars(
            select(Ballot.report_id)
            .where(Ballot.session == parliament_session, Ballot.report_id.is_not(None))
            .group_by(Ballot.report_id)
            .having(func.bool_or(Ballot.point_title.is_(None)))
            .order_by(Ballot.report_id)
        ).all()
        for report_id in reports:
            try:
                proposals = api.report_proposals(report_id)
            except SourceUnavailable as exc:
                log.warning("%s", exc)
                progress.failed += 1
                continue
            for proposal in proposals:
                if not proposal.get("votering_id"):
                    continue
                session.execute(
                    update(Ballot)
                    .where(Ballot.external_id == proposal["votering_id"].upper())
                    .values(
                        point_title=plain_text(proposal.get("rubrik")),
                        proposal=plain_text(proposal.get("forslag")),
                        winner=clean(proposal.get("vinnare")),
                    )
                )
            session.commit()
        progress.imported = session.scalar(
            select(func.count()).where(Ballot.session == parliament_session, Ballot.point_title.is_not(None))
        )
