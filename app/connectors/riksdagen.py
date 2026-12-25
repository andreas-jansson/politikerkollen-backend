"""Riksdagens öppna data, https://data.riksdagen.se/

Endpoints och svarsformat är kontrollerade mot skarpa svar 2026-12-24. Fria att använda
med angivelsen "Källa: Sveriges riksdag"; bilder "Foto: Sveriges riksdag".
"""

import html
import io
import json
import re
import zipfile
from collections.abc import Iterator

from app.connectors.http import Fetched, SourceClient, SourceDataError

BASE = "https://data.riksdagen.se"


def as_list(value) -> list:
    """API:et ger ett objekt i stället för en lista när det bara finns en träff."""
    if value is None or value == "":
        return []
    return value if isinstance(value, list) else [value]


def plain_text(value: str | None) -> str | None:
    if not value:
        return None
    text = re.sub(r"<br\s*/?>|</p>", "\n", value, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", "", text)).replace("\xa0", " ").replace("\xad", "")
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\s*\n\s*", "\n", text).strip() or None


def running_text(markup: str) -> str:
    """Dokumentets löptext på en rad. Avstavningar och formatering mitt i ord tas bort."""
    text = re.sub(r"<(style|script|head)\b.*?</\1>", " ", markup, flags=re.S | re.I)
    text = re.sub(r"</?(?:span|b|i|em|a|strong)\b[^>]*>", "", text, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text)).replace("\xad", "").replace("\u200b", "")
    return re.sub(r"\s+", " ", text).strip()


def session_code(session: str) -> str:
    """2025/26 -> 202526, 1999/2000 -> 19992000"""
    if not re.fullmatch(r"\d{4}/(\d{2}|\d{4})", session):
        raise ValueError(f"Ogiltigt riksmöte: {session}")
    return session.replace("/", "")


class RiksdagenClient:
    source_key = "riksdagen"

    def __init__(self, client: SourceClient):
        self.client = client

    def _json(self, path: str, root: str, **params) -> tuple[dict, Fetched]:
        fetched = self.client.fetch(f"{BASE}/{path}", {**params, "utformat": "json"} if params else None)
        try:
            return json.loads(fetched.content)[root], fetched
        except (ValueError, KeyError, TypeError) as exc:
            raise SourceDataError(f"{fetched.url}: oväntat svar") from exc

    def current_members(self) -> tuple[list[dict], Fetched]:
        data, fetched = self._json("personlista/", "personlista", sort="sorteringsnamn")
        return as_list(data.get("person")), fetched

    def all_people(self) -> tuple[list[dict], Fetched]:
        """Även lediga, tidigare och statsråd utanför riksdagen. Förvalet ger bara tjänstgörande."""
        data, fetched = self._json("personlista/", "personlista", rdlstatus="samtliga")
        return as_list(data.get("person")), fetched

    def person(self, riksdag_id: str) -> tuple[dict | None, Fetched]:
        data, fetched = self._json("personlista/", "personlista", iid=riksdag_id)
        people = [p for p in as_list(data.get("person")) if p.get("intressent_id") == riksdag_id]
        return (people[0] if people else None), fetched

    def documents(self, doc_type: str, session: str) -> Iterator[tuple[list[dict], Fetched]]:
        page = 1
        while True:
            data, fetched = self._json(
                "dokumentlista/", "dokumentlista",
                doktyp=doc_type, rm=session, sz=200, p=page, sort="datum", sortorder="asc",
            )
            yield as_list(data.get("dokument")), fetched
            if page >= int(data.get("@sidor") or 0):
                return
            page += 1

    def report_proposals(self, report_id: str) -> list[dict]:
        data, _ = self._json(f"dokumentstatus/{report_id}.json", "dokumentstatus")
        return as_list((data.get("dokutskottsforslag") or {}).get("utskottsforslag"))

    def document_text(self, external_id: str) -> tuple[str, Fetched]:
        fetched = self.client.fetch(f"{BASE}/dokument/{external_id}.html")
        text = running_text(fetched.content.decode("utf-8-sig", errors="replace"))
        if len(text) < 200:
            raise SourceDataError(f"{fetched.url}: dokumentet är tomt")
        return text, fetched

    def document_info(self, external_id: str) -> dict:
        data, _ = self._json(f"dokumentstatus/{external_id}.json", "dokumentstatus")
        return data["dokument"]

    def votes(self, session: str) -> tuple[Fetched, Iterator[tuple[str, list[dict]]]]:
        url = f"{BASE}/dataset/votering/votering-{session_code(session)}.json.zip"
        fetched = self.client.fetch(url)
        try:
            archive = zipfile.ZipFile(io.BytesIO(fetched.content))
        except zipfile.BadZipFile as exc:
            raise SourceDataError(f"{url}: inte en zip-fil") from exc

        def ballots() -> Iterator[tuple[str, list[dict]]]:
            for info in archive.infolist():
                data = json.loads(archive.read(info).decode("utf-8-sig"))
                rows = as_list(data["dokvotering"]["votering"])
                if rows:
                    # Filnamnets teckenkodning är trasig för ÅÄÖ; prefixet (HE01) är ASCII.
                    yield info.filename[:4], rows

        return fetched, ballots()
