"""Beräknar det månadsarvode en persons roller ger rätt till. Ren beräkning, ingen databas.

Regler, med källa:
- Talmannen har samma arvode som statsministern, i stället för ledamotsarvode (3 kap. 1 § lagen 2016:1108).
- Ett statsråd får inget arvode för riksdagsuppdraget (regeringen.se, Arvoden och ersättningar).
- En ersättare som tjänstgör har samma rätt som en ledamot (1 kap. 5 § lagen 2016:1108).
- Vid ledighet i minst en månad beror rätten till arvode på skälet (3 kap. 8 §). Riksdagen anger inte
  skälet i öppna data, så för lediga görs ingen beräkning.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from app.models import Assignment, PayRate, PaySupplement

KINDS = ("member", "minister", "prime_minister")
# Organ med månadsarvode i procent av ledamotsarvodet, i visningsordning.
ORGANS = {
    "kam": "Riksdagens kammare",
    "utskott": "Utskott och EU-nämnden",
    "RS": "Riksdagsstyrelsen",
    "RB": "Riksbanksfullmäktige",
    "RRR": "Riksdagens råd för Riksrevisionen",
    "RJ": "Stiftelsen Riksbankens Jubileumsfond",
    "NR": "Nordiska rådets svenska delegation",
    "ER": "Delegationen till Europarådets parlamentariska församling",
    "OSSE": "Delegationen till OSSE:s parlamentariska församling",
    "Europol": "Delegationen till kontrollgruppen för Europol",
}
# Årsarvode eller arvode per sammanträde: kan inte räknas om till ett säkert månadsbelopp.
OTHER_PAID_ORGANS = {"VPN", "ÖN", "RAN", "RAR", "NSÖ"}
# Lagen ger ordförandena i "andra delegationer" 4 och 2 procent men namnger dem inte.
UNNAMED_DELEGATIONS = {"NATO", "IPU", "BSPC", "CPAR"}
CHAIR_ROLES = ("Ordförande", "Vice ordförande")


@dataclass
class Item:
    label: str
    amount: int
    source_document_id: int
    percent: Decimal | None = None


@dataclass
class Pay:
    status: Literal["paid", "leave", "none"] = "none"
    items: list[Item] = field(default_factory=list)
    not_included: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(i.amount for i in self.items)


def rate_on(rates: Iterable[PayRate], kind: str, day: date) -> PayRate | None:
    valid = [r for r in rates if r.kind == kind and r.valid_from <= day]
    return max(valid, key=lambda r: r.valid_from, default=None)


def supplement_amount(member: PayRate, supplement: PaySupplement) -> int:
    return int((member.amount * supplement.percent / 100).quantize(Decimal(1), ROUND_HALF_UP))


def _held(a: Assignment, day: date) -> bool:
    # Slutdagen räknas inte: den är samma dag som efterträdarens eller nästa periods första dag.
    return (
        a.withdrawn_at is None
        and (a.start_date is None or a.start_date <= day)
        and (a.end_date is None or a.end_date > day)
    )


def _supplement_key(a: Assignment) -> tuple[str, str]:
    if a.category == "talmansuppdrag" and a.role.lower().endswith("vice talman"):
        return "kam", "Vice talman"
    if a.category == "uppdrag" and (a.organ_code == "EUN" or (a.organ_name or "").lower().endswith("utskottet")):
        return "utskott", a.role
    if a.organ_code == "RJ" and a.role == "Personlig suppleant":
        return "RJ", "Ledamot"  # "Annan ledamot och suppleant" har samma procentsats.
    if a.category == "Riksdagsorgan":
        return a.organ_code, a.role
    return "", ""


def calculate(
    assignments: Sequence[Assignment],
    rates: Sequence[PayRate],
    supplements: Sequence[PaySupplement],
    day: date,
    rate_date: date | None = None,
) -> Pay:
    """Rollerna den dag som anges. rate_date räknar samma roller med ett senare beslutat belopp."""
    held = [a for a in assignments if _held(a, day)]
    base = {kind: rate_on(rates, kind, rate_date or day) for kind in KINDS}

    ministers = [a for a in held if a.category == "Departement"]
    if ministers:
        prime = next((a for a in ministers if a.role == "Statsminister"), None)
        rate = base["prime_minister" if prime else "minister"]
        return Pay("paid", [Item((prime or ministers[0]).role, rate.amount, rate.source_document_id)])

    pay = Pay()
    seats = [a for a in held if a.category == "kammaruppdrag"]
    if any(a.category == "talmansuppdrag" and a.role == "Talman" for a in held):
        rate = base["prime_minister"]
        pay.items.append(Item("Talman", rate.amount, rate.source_document_id))
    elif any(not (a.status or "").startswith("Ledig") for a in seats):
        rate = base["member"]
        pay.items.append(Item("Ledamotsarvode", rate.amount, rate.source_document_id))
    elif seats:
        return Pay("leave")

    by_key = {(s.organ_code, s.role): s for s in supplements}
    seen = set()
    for a in held:
        key = _supplement_key(a)
        name = a.organ_name or ORGANS.get(a.organ_code, a.organ_code)
        label = a.role if key[0] == "kam" else f"{a.role}, {name}"
        if label in seen:
            continue
        if supplement := by_key.get(key):
            seen.add(label)
            pay.items.append(
                Item(
                    label,
                    supplement_amount(base["member"], supplement),
                    supplement.source_document_id,
                    supplement.percent,
                )
            )
        elif a.organ_code in OTHER_PAID_ORGANS or (
            a.organ_code in UNNAMED_DELEGATIONS and a.role in CHAIR_ROLES
        ):
            seen.add(label)
            pay.not_included.append(label)
    pay.status = "paid" if pay.items else "none"
    return pay
