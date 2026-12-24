"""HTTP mot datakällor: rate limiting, återförsök med backoff och arkivering av rådata."""

import gzip
import hashlib
import logging
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import SourceDocument

log = logging.getLogger(__name__)
RETRY_STATUS = {429, 500, 502, 503, 504}


class SourceUnavailable(Exception):
    """Källan svarade inte eller svarade med fel efter alla återförsök."""


class SourceDataError(Exception):
    """Källan svarade, men innehållet har inte den form vi förväntar oss."""


@dataclass
class Fetched:
    content: bytes
    source_document_id: int
    url: str


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        try:
            return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError):
            return None


class SourceClient:
    def __init__(
        self,
        session: Session,
        source_key: str,
        transport: httpx.BaseTransport | None = None,
        attempts: int = 4,
        backoff: float = 1.0,
        raw_dir: Path | None = None,
    ):
        settings = get_settings()
        self.session = session
        self.source_key = source_key
        self.attempts = attempts
        self.backoff = backoff
        self.raw_dir = raw_dir or settings.raw_dir
        self.min_interval = 1 / settings.requests_per_second
        self._last = 0.0
        self.http = httpx.Client(
            timeout=settings.http_timeout,
            headers={"User-Agent": settings.user_agent},
            follow_redirects=True,
            transport=transport,
        )

    def _get(self, url: str, params: dict | None) -> httpx.Response:
        error = "okänt fel"
        for attempt in range(self.attempts):
            time.sleep(max(0.0, self.min_interval - (time.monotonic() - self._last)))
            self._last = time.monotonic()
            delay = self.backoff * 2**attempt
            try:
                response = self.http.get(url, params=params)
                if response.status_code not in RETRY_STATUS:
                    if response.is_error:
                        raise SourceUnavailable(f"{response.url}: HTTP {response.status_code}")
                    return response
                error = f"HTTP {response.status_code}"
                delay = min(_retry_after(response) or delay, 60)
            except httpx.TransportError as exc:
                error = repr(exc)
            log.warning("%s: %s (försök %d/%d)", url, error, attempt + 1, self.attempts)
            if attempt + 1 < self.attempts:
                time.sleep(delay)
        raise SourceUnavailable(f"{url}: {error}")

    def fetch(self, url: str, params: dict | None = None) -> Fetched:
        response = self._get(url, params)
        content = response.content
        final_url = str(response.url)
        digest = hashlib.sha256(content).hexdigest()
        relative = Path(self.source_key) / digest[:2] / f"{digest}.gz"
        path = self.raw_dir / relative
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_bytes(gzip.compress(content, 6))
            temporary.replace(path)
        statement = insert(SourceDocument).values(
            source_key=self.source_key, url=final_url, sha256=digest, raw_path=str(relative)
        )
        document_id = self.session.scalar(
            statement.on_conflict_do_update(
                index_elements=["url", "sha256"], set_={"last_fetched_at": func.now()}
            ).returning(SourceDocument.id)
        )
        return Fetched(content, document_id, final_url)
