"""Arvodesbelopp och tilläggsprocent, från riksdagens webbplats och lagtexterna.

Sidorna är skrivna för människor. Därför måste varje rad i en lista och varje bestämmelse gå att tolka;
annars avbryts importen hellre än att ett felaktigt belopp sparas. Kontrollerat mot skarpa svar 2026-12-24.
"""

import re
from datetime import date
from decimal import Decimal

from app.connectors.http import Fetched, SourceClient, SourceDataError
from app.connectors.riksdagen import BASE, plain_text

SITE = "https://www.riksdagen.se/sv"
MEMBER_URL = f"{SITE}/ledamoter-och-partier/ledamoternas-arvoden-och-villkor/ledamoternas-arvoden/"
MINISTER_URL = f"{SITE}/kontakt-och-besok/riksdagens-myndigheter-och-namnder/statsradsarvodesnamnden/"
MONTHS = "januari februari mars april maj juni juli augusti september oktober november december".split()
MONTH = "|".join(MONTHS)
AMOUNT = r"(\d{2,3} \d{3}) (?:kronor|kr)\b"
PLAUSIBLE = range(20_000, 1_000_000)
MIN_RATES = 10

MEMBER_ROW = re.compile(rf"(?P<year>\d{{4}}) (?P<month>{MONTH}):? {AMOUNT}$")
MINISTER_ROW = re.compile(
    rf"(?:Från )?1 (?P<month>{MONTH}) (?P<year>\d{{4}}) ha(?:r|de) stats?ministe\w* {AMOUNT} "
    rf"och övriga statsråd {AMOUNT}"
)

# (organ, roller, lagrum, lydelse). N är procentsatsen för respektive roll.
# "utskott" gäller alla utskott och EU-nämnden.
Rule = tuple[str, tuple[str, ...], str, str]
CHAIRS = ("Ordförande", "Vice ordförande")
PAY_ACT_URL = f"{BASE}/dokument/sfs-2016-1108.text"
PAY_ACT: list[Rule] = [
    ("kam", ("Vice talman",), "3 kap. 3 § lagen (2016:1108)",
     "En vice talman har rätt till ett månatligt tilläggsarvode som uppgår till N procent av ledamotsarvodet"),
    ("utskott", ("Ordförande",), "3 kap. 4 § lagen (2016:1108)",
     "En ordförande i ett utskott eller i EU-nämnden har rätt till ett månatligt tilläggsarvode som uppgår till "
     "N procent av ledamotsarvodet"),
    ("utskott", ("Vice ordförande",), "3 kap. 5 § lagen (2016:1108)",
     "En vice ordförande i ett utskott eller i EU-nämnden har rätt till ett månatligt tilläggsarvode som uppgår till "
     "N procent av ledamotsarvodet"),
]
ORGAN_ACT_URL = f"{BASE}/dokument/sfs-1989-185.text"
ORGAN_ACT: list[Rule] = [
    ("RB", (*CHAIRS, "Ledamot", "Suppleant"), "1 § 1 lagen (1989:185)",
     "Sveriges riksbank Fullmäktiges N ordförande: Fullmäktiges vice N ordförande: Annan fullmäktig: N "
     "Suppleant för N fullmäktig:"),
    ("RS", ("Ledamot",), "1 § 2 lagen (1989:185)", "Riksdagsstyrelsen Vald ledamot i N riksdagsstyrelsen:"),
    ("RRR", (*CHAIRS, "Ledamot", "Suppleant"), "1 § 3 lagen (1989:185)",
     "Riksdagens råd för Riksrevisionen Ordförande: N Vice ordförande: N Ledamot som inte är N ordförande eller "
     "vice ordförande: Suppleant: N"),
    ("RJ", (*CHAIRS, "Ledamot"), "1 § 4 lagen (1989:185)",
     "Stiftelsen Riksbankens jubileumsfond Ordförande: N Vice ordförande: N Annan ledamot och N suppleant:"),
    ("NR", CHAIRS, "1 § 5 lagen (1989:185)", "Nordiska rådets svenska delegation Ordförande: N Vice ordförande: N"),
    ("ER", CHAIRS, "1 § 6 lagen (1989:185)",
     "Europarådets parlamentariska församling Ordförande: N Vice ordförande: N"),
    ("OSSE", CHAIRS, "1 § 7 lagen (1989:185)", "(OSSE) Ordförande: N Vice ordförande: N"),
    ("Europol", CHAIRS, "1 § 8 lagen (1989:185)", "(Europol) Ordförande: N Vice ordförande: N"),
]


def _list_after(heading: str, page: str) -> list[str]:
    """Raderna i den första listan efter rubriken."""
    match = re.search(rf"{re.escape(heading)}\s*</h\d>.*?<ul[^>]*>(.*?)</ul>", page, re.S)
    if not match:
        raise SourceDataError(f"Hittar inte listan under {heading!r}")
    return [
        re.sub(r"\s+", " ", plain_text(item) or "")
        for item in re.findall(r"<li[^>]*>(.*?)</li>", match[1], re.S)
    ]


def _parse_rows(rows: list[str], pattern: re.Pattern) -> dict[date, list[int]]:
    rates = {}
    for row in rows:
        match = pattern.match(row)
        if not match:
            raise SourceDataError(f"Kan inte tolka arvodesraden {row!r}")
        amounts = [int(g.replace(" ", "")) for g in match.groups() if re.fullmatch(r"\d{2,3} \d{3}", g)]
        start = date(int(match["year"]), MONTHS.index(match["month"]) + 1, 1)
        if start in rates or any(a not in PLAUSIBLE for a in amounts):
            raise SourceDataError(f"Orimlig arvodesrad {row!r}")
        rates[start] = amounts
    if len(rates) < MIN_RATES:
        raise SourceDataError(f"Bara {len(rates)} arvodesbelopp i listan")
    return rates


def parse_member_rates(page: str) -> dict[date, list[int]]:
    return _parse_rows(_list_after("Riksdagsledamöternas arvoden genom åren", page), MEMBER_ROW)


def parse_minister_rates(page: str) -> dict[date, list[int]]:
    """Per datum: statsministern, övriga statsråd."""
    return _parse_rows(_list_after("Statsrådsarvodenas utveckling", page), MINISTER_ROW)


def parse_supplements(text: str, rules: list[Rule]) -> list[dict]:
    text = re.sub(r"\s+", " ", text)
    found = []
    for organ, roles, provision, wording in rules:
        pattern = r"(\d+(?:,\d+)?)".join(re.escape(part) for part in re.split(r"\bN\b", wording))
        match = re.search(pattern, text)
        if not match:
            raise SourceDataError(f"{provision} har fått en ny lydelse och måste läsas om")
        for role, value in zip(roles, match.groups(), strict=True):
            percent = Decimal(value.replace(",", "."))
            if not 0 < percent <= 100:
                raise SourceDataError(f"{provision}: orimlig procentsats {value}")
            found.append({"organ_code": organ, "role": role, "percent": percent, "provision": provision})
    return found


class ArvodenClient:
    source_key = "riksdagen"

    def __init__(self, client: SourceClient):
        self.client = client

    def _text(self, url: str) -> tuple[str, Fetched]:
        fetched = self.client.fetch(url)
        return fetched.content.decode("utf-8", errors="replace"), fetched

    def member_rates(self) -> tuple[dict[date, list[int]], Fetched]:
        page, fetched = self._text(MEMBER_URL)
        return parse_member_rates(page), fetched

    def minister_rates(self) -> tuple[dict[date, list[int]], Fetched]:
        page, fetched = self._text(MINISTER_URL)
        return parse_minister_rates(page), fetched

    def supplements(self) -> list[tuple[list[dict], Fetched]]:
        result = []
        for url, rules in ((PAY_ACT_URL, PAY_ACT), (ORGAN_ACT_URL, ORGAN_ACT)):
            text, fetched = self._text(url)
            result.append((parse_supplements(text, rules), fetched))
        return result
