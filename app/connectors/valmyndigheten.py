"""Valmyndighetens öppna data. Fria att använda med Valmyndigheten som angiven källa.

Ledamotsfilen uppdateras dagligen. Filens rader avslutas med CR och första raden är en
tidsstämpel. Personrösterna har en ny URL vid varje rättelse och letas därför upp via sidan.
"""

import csv
import io
import re
from urllib.parse import urljoin

import openpyxl

from app.connectors.http import Fetched, SourceClient, SourceDataError

MEMBERS_URL = "https://resultat.val.se/filer/val2026/info/ledamoter_med_historik.csv"
RAW_DATA_PAGE = "https://www.val.se/valresultat-och-statistik/statistik-och-data/radata-val-2026"
MEMBER_COLUMNS = {
    "Valtyp", "Valkretskod", "Valkrets", "Partiförkortning", "Mandat (invalsordning)", "Ledamot förnamn",
    "Ledamot efternamn", "Kandidatnummer ledamot", "Invalsdatum", "Avgångsdatum", "Personvald",
    "Ålder valdag", "Kön", "Valtillfälle", "Valdag",
}
VOTE_COLUMNS = {"Valkretskod", "Kandidatnr", "Antal personröster", "Andel personröster"}


def parse_members(content: bytes) -> list[dict]:
    text = content.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    reader = csv.DictReader(io.StringIO(text.partition("\n")[2]), delimiter=";")
    missing = MEMBER_COLUMNS - set(reader.fieldnames or [])
    if missing:
        raise SourceDataError(f"Ledamotsfilen saknar kolumner: {sorted(missing)}")
    return [row for row in reader if row["Valtyp"] == "RD"]


def parse_personal_votes(content: bytes) -> dict[tuple[str, int], tuple[int, float | None]]:
    workbook = openpyxl.load_workbook(io.BytesIO(content), read_only=True)
    if "Valkrets" not in workbook.sheetnames:
        raise SourceDataError("Personröstfilen saknar fliken Valkrets")
    rows = workbook["Valkrets"].iter_rows(values_only=True)
    header = list(next(rows))
    if VOTE_COLUMNS - set(header):
        raise SourceDataError("Personröstfilen har oväntade kolumner")
    code, number, votes, share = (
        header.index(c) for c in ("Valkretskod", "Kandidatnr", "Antal personröster", "Andel personröster")
    )
    return {
        (str(r[code]).zfill(2), int(r[number])): (int(r[votes]), r[share])
        for r in rows
        if r[code] is not None and r[number] is not None and r[votes] is not None
    }


class ValmyndighetenClient:
    source_key = "valmyndigheten"

    def __init__(self, client: SourceClient):
        self.client = client

    def riksdag_members(self) -> tuple[list[dict], Fetched]:
        fetched = self.client.fetch(MEMBERS_URL)
        return parse_members(fetched.content), fetched

    def personal_votes(self) -> tuple[dict[tuple[str, int], tuple[int, float | None]], Fetched]:
        page = self.client.fetch(RAW_DATA_PAGE).content.decode("utf-8", "replace")
        link = re.search(r'href="([^"]*personroster-i-val-till-riksdagen-2026[^"]*\.xlsx)"', page)
        if not link:
            raise SourceDataError("Hittar ingen länk till personrösterna på Valmyndighetens sida")
        fetched = self.client.fetch(urljoin(RAW_DATA_PAGE, link.group(1)))
        return parse_personal_votes(fetched.content), fetched
