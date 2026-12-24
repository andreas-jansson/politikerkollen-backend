"""Körningslogg, lås och hjälpfunktioner som alla importer delar."""

import logging
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date

from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.models import ImportRun

log = logging.getLogger(__name__)


class ImportLocked(Exception):
    pass


class Progress:
    def __init__(self):
        self.imported = 0
        self.failed = 0
        self.missing = Counter()

    def require(self, row: dict, *fields: str) -> bool:
        """Räknar saknade fält. False betyder att posten inte går att importera."""
        absent = [f for f in fields if not row.get(f)]
        self.missing.update(absent)
        if absent:
            self.failed += 1
        return not absent


@contextmanager
def import_run(session: Session, source_key: str, dataset: str) -> Iterator[Progress]:
    """Loggar körningen även när den misslyckas. Samma dataset kan inte importeras parallellt."""
    connection = session.get_bind().connect()
    lock = {"key": f"import:{dataset}"}
    if not connection.scalar(text("SELECT pg_try_advisory_lock(hashtext(:key))"), lock):
        connection.close()
        raise ImportLocked(f"{dataset} importeras redan")
    connection.commit()
    try:
        run = ImportRun(source_key=source_key, dataset=dataset)
        session.add(run)
        session.commit()
        progress = Progress()
        try:
            yield progress
            session.commit()
            run.status = "succeeded"
        except BaseException as exc:
            session.rollback()
            run.status = "failed"
            run.error = f"{type(exc).__name__}: {exc}"[:2000]
            raise
        finally:
            run.finished_at = func.clock_timestamp()
            run.rows_imported = progress.imported
            run.rows_failed = progress.failed
            run.missing_fields = dict(progress.missing)
            session.commit()
            log.info("%s: %s, %d poster, %d fel", dataset, run.status, progress.imported, progress.failed)
    finally:
        connection.execute(text("SELECT pg_advisory_unlock(hashtext(:key))"), lock)
        connection.close()


def parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def clean(value: str | None) -> str | None:
    return (value or "").strip() or None
