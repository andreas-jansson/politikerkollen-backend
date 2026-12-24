from datetime import date
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.connectors import arvoden
from app.connectors.arvoden import ArvodenClient, parse_member_rates, parse_minister_rates, parse_supplements
from app.connectors.http import SourceClient, SourceDataError
from app.db import get_db
from app.importers import people as people_module
from app.importers.pay import import_pay
from app.importers.people import import_current_members
from app.main import app
from app.models import Assignment, ImportRun, PayRate, PaySupplement
from app.pay import calculate
from tests.conftest import assignment, person, person_list

DAY = date(2026, 12, 24)


def member_page(first="<strong>2027\xa0</strong>januari 84\xa0000 kronor") -> str:
    rows = [first] + [f"<strong>{y} </strong>januari: {y - 1960} 400&nbsp;kronor" for y in range(2026, 2010, -1)]
    items = "".join(f"<li>{r}</li>" for r in rows)
    heading = '<h2 id="x">Riksdagsledamöternas arvoden genom åren</h2><h3>Lista</h3>'
    return f"{heading}<ul>{items}</ul><ul><li>Annat</li></ul>"


def minister_page() -> str:
    rows = ["<strong>Från 1 juli 2026</strong> har statsministern 211 000 kronor och övriga statsråd 166 500 kr."]
    rows += [
        f"<strong>1 juli {y}\xa0</strong>hade statministern 1{y - 2000} 000 kronor och övriga statsråd "
        f"{y - 1950} 000 kronor i arvode.\xa0"
        for y in range(2025, 2012, -1)
    ]
    return f"<h2>Statsrådsarvodenas utveckling</h2><p>x</p><ul>{''.join(f'<li>{r}</li>' for r in rows)}</ul>"


# Lydelsen är avskriven ur lagarna, med samma radbrytningar som i källan.
PAY_ACT = """
3 § En vice talman har rätt till ett månatligt tilläggsarvode \r
som uppgår till 30 procent av ledamotsarvodet. Lag (2022:346).
4 § En ordförande i ett utskott eller i EU-nämnden har rätt
till ett månatligt tilläggsarvode som uppgår till 20 procent
av ledamotsarvodet.
5 § En vice ordförande i ett utskott eller i EU-nämnden har
rätt till ett månatligt tilläggsarvode som uppgår till
15 procent av ledamotsarvodet."""
ORGAN_ACT = """
1.      Sveriges riksbank
        Fullmäktiges                    27,5
        ordförande:
        Fullmäktiges vice               23
        ordförande:
        Annan fullmäktig:               14
        Suppleant för                   3,5
        fullmäktig:
2.	Riksdagsstyrelsen
        Vald ledamot i                  15
        riksdagsstyrelsen:
3.	Riksdagens råd för
        Riksrevisionen
        Ordförande:                     10
        Vice ordförande:                7,5
        Ledamot som inte är             2
        ordförande eller vice
        ordförande:
        Suppleant:	                1
4.	Stiftelsen Riksbankens
        jubileumsfond
        Ordförande:                     11,5
        Vice ordförande:                8
        Annan ledamot och               5
        suppleant:
5.	Nordiska rådets svenska
        delegation
        Ordförande:                     4
        Vice ordförande:	        2
6.	Den svenska delegationen
        till Europarådets
        parlamentariska församling
        Ordförande:                     4
        Vice ordförande:	        2
7.	Europa (OSSE)
        Ordförande:                     4
        Vice ordförande:	        2
8.	brottsbekämpning (Europol)
        Ordförande:                     4
        Vice ordförande:	        2
"""


def test_parsers_read_amounts_dates_and_percentages():
    members = parse_member_rates(member_page())
    assert members[date(2027, 1, 1)] == [84_000] and members[date(2026, 1, 1)] == [66_400]
    ministers = parse_minister_rates(minister_page())
    assert ministers[date(2026, 7, 1)] == [211_000, 166_500] and ministers[date(2025, 7, 1)] == [125_000, 75_000]
    chairs = parse_supplements(PAY_ACT, arvoden.PAY_ACT)
    assert [(s["role"], s["percent"]) for s in chairs] == [
        ("Vice talman", 30), ("Ordförande", 20), ("Vice ordförande", 15)
    ]
    organs = {(s["organ_code"], s["role"]): s["percent"] for s in parse_supplements(ORGAN_ACT, arvoden.ORGAN_ACT)}
    assert organs["RB", "Ordförande"] == Decimal("27.5") and organs["RB", "Suppleant"] == Decimal("3.5")
    assert organs["RRR", "Suppleant"] == 1 and organs["Europol", "Vice ordförande"] == 2 and len(organs) == 20


@pytest.mark.parametrize(
    "row", ["2027 januari 84 000 euro", "2027 januari 8 400 kronor", "2027 januari 84 000 kronor, preliminärt"]
)
def test_unreadable_rate_stops_the_import(row):
    with pytest.raises(SourceDataError):
        parse_member_rates(member_page(row))


def test_reworded_law_stops_the_import():
    reworded = PAY_ACT.replace("20 procent\nav ledamotsarvodet", "20 procent av basbeloppet")
    with pytest.raises(SourceDataError, match="4 §"):
        parse_supplements(reworded, arvoden.PAY_ACT)


RATES = [
    PayRate(kind=k, valid_from=d, amount=a, source_document_id=1)
    for k, d, a in [
        ("member", date(2026, 1, 1), 81_400),
        ("member", date(2027, 1, 1), 84_000),
        ("minister", date(2026, 7, 1), 166_500),
        ("prime_minister", date(2026, 7, 1), 211_000),
    ]
]
SUPPLEMENTS = [
    PaySupplement(**s, source_document_id=2)
    for s in parse_supplements(PAY_ACT, arvoden.PAY_ACT) + parse_supplements(ORGAN_ACT, arvoden.ORGAN_ACT)
]


def role(category, name, organ="kam", organ_name=None, status=None, start=date(2026, 9, 28), end=date(2030, 9, 23)):
    return Assignment(
        category=category, role=name, organ_code=organ, organ_name=organ_name, status=status,
        start_date=start, end_date=end,
    )


SEAT = role("kammaruppdrag", "Riksdagsledamot", status="Tjänstgörande")
LEAVE = role("kammaruppdrag", "Riksdagsledamot", status="Ledig")
CHAIR = role("uppdrag", "Ordförande", "FiU", "Finansutskottet")


@pytest.mark.parametrize(
    "roles,status,total",
    [
        ([SEAT], "paid", 81_400),
        ([SEAT, CHAIR], "paid", 97_680),
        ([SEAT, role("uppdrag", "Vice ordförande", "EUN", "EU-nämnden")], "paid", 93_610),
        ([SEAT, role("talmansuppdrag", "Förste vice talman")], "paid", 105_820),
        ([SEAT, role("Riksdagsorgan", "Vice ordförande", "RRR")], "paid", 87_505),
        ([role("kammaruppdrag", "Statsrådsersättare", status="Ersättare")], "paid", 81_400),
        ([LEAVE, role("talmansuppdrag", "Talman")], "paid", 211_000),
        ([LEAVE, role("Departement", "Statsminister", "SB")], "paid", 211_000),
        ([LEAVE, role("Departement", "EU-minister", "SB")], "paid", 166_500),
        ([role("Departement", "EU-minister", "SB")], "paid", 166_500),
        ([LEAVE, CHAIR], "leave", 0),
        ([role("kammaruppdrag", "Statsrådsersättare", status="Ledig Ersättare")], "leave", 0),
        ([role("Riksdagsorgan", "Suppleant", "RB")], "paid", 2_849),
        ([role("Europaparlamentet", "Ledamot", "EP")], "none", 0),
        ([], "none", 0),
        # Krigsdelegationen har också vice ordförande, men inget arvode.
        ([SEAT, role("Riksdagsorgan", "Vice ordförande", "KD")], "paid", 81_400),
    ],
)
def test_pay_by_role(roles, status, total):
    pay = calculate(roles, RATES, SUPPLEMENTS, DAY)
    assert (pay.status, pay.total) == (status, total)


def test_change_of_role_is_not_counted_twice():
    before = role("Departement", "Statsminister", "SB", end=DAY)
    assert calculate([before, SEAT], RATES, SUPPLEMENTS, DAY).total == 81_400


def test_roles_that_cannot_be_calculated_are_named():
    roles = [SEAT, role("Riksdagsorgan", "Ledamot", "VPN", "Valprövningsnämnden"),
             role("Riksdagsorgan", "Ordförande", "NATO", "Natodelegationen"),
             role("Riksdagsorgan", "Ledamot", "NATO", "Natodelegationen")]
    pay = calculate(roles, RATES, SUPPLEMENTS, DAY)
    assert pay.total == 81_400
    assert pay.not_included == ["Ledamot, Valprövningsnämnden", "Ordförande, Natodelegationen"]


@pytest.fixture
def make_pay_api(db, tmp_path):
    def build(pages: dict) -> ArvodenClient:
        transport = httpx.MockTransport(lambda r: httpx.Response(200, content=pages[str(r.url)].encode()))
        client = SourceClient(db, "riksdagen", transport=transport, raw_dir=tmp_path)
        client.min_interval = 0
        return ArvodenClient(client)

    return build


PAGES = {
    arvoden.MEMBER_URL: member_page(),
    arvoden.MINISTER_URL: minister_page(),
    arvoden.PAY_ACT_URL: PAY_ACT,
    arvoden.ORGAN_ACT_URL: ORGAN_ACT,
}


def test_import_is_idempotent_corrects_and_survives_a_broken_source(db, make_pay_api):
    def amounts():
        return dict(db.execute(select(PayRate.valid_from, PayRate.amount).where(PayRate.kind == "member")).all())

    import_pay(db, make_pay_api(PAGES))
    first = amounts()
    import_pay(db, make_pay_api(PAGES))
    assert amounts() == first and db.scalar(select(func.count()).select_from(PaySupplement)) == 23

    with pytest.raises(SourceDataError):
        import_pay(db, make_pay_api({**PAGES, arvoden.ORGAN_ACT_URL: "Upphävd"}))
    assert amounts() == first and db.scalar(select(func.count()).select_from(PaySupplement)) == 23
    assert db.scalar(select(ImportRun.status).order_by(ImportRun.id.desc()).limit(1)) == "failed"

    import_pay(db, make_pay_api({**PAGES, arvoden.MEMBER_URL: member_page("2027 februari 85 000 kronor")}))
    db.expire_all()
    assert date(2027, 1, 1) not in amounts() and amounts()[date(2027, 2, 1)] == 85_000


def test_api_shows_pay_with_sources(db, make_api, make_pay_api, monkeypatch):
    monkeypatch.setattr(people_module, "MIN_MEMBERS", 1)
    seat = assignment(organ_kod="kam", roll_kod="Riksdagsledamot", typ="kammaruppdrag", status="Tjänstgörande")
    chair = assignment(roll_kod="Ordförande")
    raw = person("1", personuppdrag={"uppdrag": [seat, chair]})
    import_current_members(db, make_api({"/personlista/": person_list([raw])}))
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        url = f"/api/v1/persons/{client.get('/api/v1/persons').json()['items'][0]['slug']}"
        assert client.get(url).json()["pay"] is None  # Okänt innan reglerna är importerade, inte noll.
        assert client.get("/api/v1/pay").json()["rates"] == []
        import_pay(db, make_pay_api(PAGES))
        pay = client.get(url).json()["pay"]
        assert [i["label"] for i in pay["items"]] == ["Ledamotsarvode", "Ordförande, Finansutskottet"]
        assert pay["items"][1]["percent"] == 20 and pay["items"][1]["source"]["url"] == arvoden.PAY_ACT_URL
        assert pay["total"] == sum(i["amount"] for i in pay["items"])
        rules = client.get("/api/v1/pay").json()
        assert [r["kind"] for r in rules["rates"]] == ["member", "minister", "prime_minister"]
        assert len(rules["supplements"]) == 23
    finally:
        app.dependency_overrides.clear()


def test_zero_day_row_does_not_hide_the_real_assignment(db, make_api, monkeypatch):
    monkeypatch.setattr(people_module, "MIN_MEMBERS", 1)
    real = assignment(roll_kod="Talman", typ="talmansuppdrag", organ_kod="kam")
    empty = {**real, "tom": real["from"]}
    for order in ([real, empty], [empty, real]):
        raw = person("1", personuppdrag={"uppdrag": order})
        import_current_members(db, make_api({"/personlista/": person_list([raw])}))
        db.expire_all()
        assert db.scalars(select(Assignment.end_date)).all() == [date(2099, 9, 23)]
