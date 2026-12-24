from dataclasses import replace
from datetime import date

import pytest

from app.connectors.http import SourceDataError
from app.connectors.valmyndigheten import parse_members
from app.importers.matching import Candidate, match

DAY = date(2026, 9, 13)
PERSON = Candidate("p1", "Kristina", "Test Exempel", "M", "Gotlands län", 1963, "kvinna")
SEAT = Candidate(None, "Anna Kristina", "Test Exempel", "M", "Gotlands län", None, "kvinna")


def test_registered_name_with_extra_first_name_matches():
    for age in (62, 63):  # Fyllt år före eller efter valdagen
        assert match(SEAT, age, DAY, [PERSON]).person_id == "p1"


@pytest.mark.parametrize(
    "change",
    [{"party": "S"}, {"constituency": "Dalarnas län"}, {"birth_year": 1950}, {"birth_year": None}, {"gender": "man"}],
)
def test_name_alone_is_never_enough(change):
    result = match(SEAT, 63, DAY, [replace(PERSON, **change)])
    assert result.person_id is None and result.status == "review"


def test_two_people_who_both_fit_go_to_review():
    result = match(SEAT, 63, DAY, [PERSON, replace(PERSON, id="p2")])
    assert result.person_id is None and len(result.basis["kandidater"]) == 2


def test_unknown_person_is_unmatched():
    other = Candidate("p3", "Olle", "Annan", "S", "Dalarnas län", 1990, "man")
    assert match(SEAT, 63, DAY, [other]).status == "unmatched"


HEADER = (
    "Valtyp;Valkretskod;Valkrets;Partiförkortning;Mandat (invalsordning);Ledamot förnamn;Ledamot efternamn;"
    "Kandidatnummer ledamot;Invalsdatum;Avgångsdatum;Personvald;Ålder valdag;Kön;Valtillfälle;Valdag"
)


def test_member_file_uses_cr_line_endings_and_a_timestamp_row():
    member = "RD;01;Gotlands län;M;1;Å;Ö;7;;;;50;K;Val_2026;2026-09-13"
    rows = [";Valmyndigheten 2026-12-24", HEADER, member, "KF;" * 15]
    parsed = parse_members("\r".join(rows).encode("utf-8-sig"))
    assert [(r["Ledamot förnamn"], r["Kandidatnummer ledamot"]) for r in parsed] == [("Å", "7")]


def test_changed_columns_are_reported():
    with pytest.raises(SourceDataError, match="Valkrets"):
        parse_members(b"x\rValtyp;Annat\rRD;1")
