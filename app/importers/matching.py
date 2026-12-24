"""Matchning mellan Valmyndighetens invalda och riksdagens personer.

Valmyndigheten använder folkbokföringsnamn och saknar riksdagens person-ID. Ett namn räcker
aldrig: parti, valkrets, kön och födelseår (härlett ur ålder på valdagen) måste också stämma,
och exakt en person får passa. Allt annat går till granskning.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date


@dataclass(frozen=True)
class Candidate:
    id: object
    first_name: str
    last_name: str
    party: str | None
    constituency: str | None
    birth_year: int | None
    gender: str | None


@dataclass
class Match:
    status: str  # verified | review | unmatched
    person_id: object | None = None
    basis: dict = field(default_factory=dict)


def tokens(name: str) -> set[str]:
    text = unicodedata.normalize("NFC", name).lower()
    return set(re.findall(r"[^\W\d_]+", text))


def possible_birth_years(age: int, on: date) -> set[int]:
    return {on.year - age, on.year - age - 1}


def match(seat: Candidate, age: int | None, election_date: date, people: list[Candidate]) -> Match:
    seat_first, seat_last = tokens(seat.first_name), tokens(seat.last_name)
    seat_all = seat_first | seat_last
    years = possible_birth_years(age, election_date) if age is not None else set()
    verified, possible = [], []
    for person in people:
        first, last = tokens(person.first_name), tokens(person.last_name)
        checks = {
            "namn": first | last <= seat_all and bool(first & seat_first) and bool(last & seat_last),
            "parti": person.party == seat.party,
            "valkrets": person.constituency == seat.constituency,
            "födelseår": person.birth_year in years,
            "kön": person.gender == seat.gender,
        }
        if all(checks.values()):
            verified.append((person, checks))
        elif (first & seat_all or last & seat_all) and sum(checks.values()) >= 3:
            possible.append((person, checks))
    if len(verified) == 1:
        return Match("verified", verified[0][0].id, {"kriterier": verified[0][1]})
    if candidates := verified or possible:
        return Match(
            "review", None, {"kandidater": [{"person": str(p.id), "kriterier": c} for p, c in candidates]}
        )
    return Match("unmatched")
