from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.connectors.arvoden import ArvodenClient
from app.importers.runs import import_run
from app.models import PayRate, PaySupplement


def import_pay(session: Session, api: ArvodenClient) -> None:
    """Allt eller inget: går en källa inte att tolka behålls samtliga tidigare belopp."""
    with import_run(session, api.source_key, "arvodesregler") as progress:
        members, member_source = api.member_rates()
        ministers, minister_source = api.minister_rates()
        supplements = api.supplements()

        series = {
            "member": ({day: a[0] for day, a in members.items()}, member_source),
            "prime_minister": ({day: a[0] for day, a in ministers.items()}, minister_source),
            "minister": ({day: a[1] for day, a in ministers.items()}, minister_source),
        }
        for kind, (amounts, fetched) in series.items():
            # Ett datum som har rättats i källan får inte ligga kvar. Äldre än listan rörs inte.
            session.execute(
                delete(PayRate)
                .where(PayRate.kind == kind, PayRate.valid_from >= min(amounts))
                .where(PayRate.valid_from.not_in(amounts))
            )
            statement = insert(PayRate).values([
                {"kind": kind, "valid_from": d, "amount": a, "source_document_id": fetched.source_document_id}
                for d, a in amounts.items()
            ])
            session.execute(
                statement.on_conflict_do_update(
                    index_elements=["kind", "valid_from"],
                    set_={c: statement.excluded[c] for c in ("amount", "source_document_id")},
                )
            )
            progress.imported += len(amounts)

        session.execute(delete(PaySupplement))
        for rows, fetched in supplements:
            session.execute(
                insert(PaySupplement).values([{**r, "source_document_id": fetched.source_document_id} for r in rows])
            )
            progress.imported += len(rows)
