"""python -m app.cli import [--session 2026/27 ...] [--only votes ...]"""

import argparse
import logging
import sys

from app.connectors.arvoden import ArvodenClient
from app.connectors.http import SourceClient, SourceDataError, SourceUnavailable
from app.connectors.riksdagen import RiksdagenClient, session_code
from app.connectors.valmyndigheten import ValmyndighetenClient
from app.db import new_session
from app.importers.documents import TYPES, import_documents
from app.importers.election import import_personal_votes, import_seats
from app.importers.findings import import_ku, import_notices
from app.importers.pay import import_pay
from app.importers.people import import_current_members, import_other_people
from app.importers.runs import ImportLocked
from app.importers.votes import import_proposals, import_votes

STEPS = ["members", "votes", "documents", "election", "pay", "findings"]
DEFAULT_SESSIONS = ["2025/26", "2026/27"]
log = logging.getLogger("import")


def run_import(sessions: list[str], only: list[str]) -> int:
    failures = 0
    with new_session() as db:
        riksdagen = RiksdagenClient(SourceClient(db, "riksdagen"))
        valmyndigheten = ValmyndighetenClient(SourceClient(db, "valmyndigheten"))
        jobs = []
        if "members" in only:
            jobs += [(import_current_members, riksdagen), (import_other_people, riksdagen)]
        for s in sessions:
            if "votes" in only:
                jobs += [(import_votes, riksdagen, s), (import_proposals, riksdagen, s)]
            if "documents" in only:
                jobs += [(import_documents, riksdagen, t, s) for t in TYPES]
        if "election" in only:
            jobs += [(import_seats, valmyndigheten), (import_personal_votes, valmyndigheten)]
        if "pay" in only:
            jobs.append((import_pay, ArvodenClient(SourceClient(db, "riksdagen"))))
        if "findings" in only:
            jobs += [(import_notices, riksdagen), (import_ku, riksdagen)]
        for job, *args in jobs:
            try:
                job(db, *args)
            except (SourceUnavailable, SourceDataError, ImportLocked) as exc:
                # En otillgänglig källa ska inte stoppa de andra; befintlig data ligger kvar.
                log.error("%s misslyckades: %s", job.__name__, exc)
                failures += 1
    return failures


def main() -> None:
    parser = argparse.ArgumentParser(prog="politikerkollen")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("import", help="Hämta och uppdatera data")
    command.add_argument("--session", action="append", help="Riksmöte, t.ex. 2025/26. Kan upprepas.")
    command.add_argument("--only", action="append", choices=STEPS)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    sessions = args.session or DEFAULT_SESSIONS
    try:
        for s in sessions:
            session_code(s)
    except ValueError as exc:
        parser.error(str(exc))
    sys.exit(1 if run_import(sessions, args.only or STEPS) else 0)


if __name__ == "__main__":
    main()
