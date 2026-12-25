from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api import routes
from app.connectors.http import SourceDataError
from app.connectors.riksdagen import running_text
from app.db import get_db
from app.importers import people as people_module
from app.importers.findings import import_ku, import_notices, parliament_sessions, parse_notices
from app.importers.people import import_current_members
from app.ku_findings import KU_FINDINGS, REVIEWED, KuFinding
from app.main import app
from app.models import Ballot, Finding, ImportRun, Minutes, Person, Vote
from tests.conftest import assignment, person, person_list

FILLER = "<p>Kammaren biföll förslaget. </p>" * 20
LATE = "<p>Ledamoten hade dock gjort en anmälan i efterhand. </p>"


def notice(name="Anna Etta", party="S", after=LATE) -> str:
    # Lydelsen och den uppdelade formateringen är avskrivna ur ett riktigt protokoll.
    return (
        "<h1><span>§</span><span>&#xa0;</span><span>6</span><span>&#xa0;</span><span>Meddelande om underlåtenhet att "
        "göra anmälan till ekonomiska registret</span></h1><p><span>Talmannen hade meddelat att </span>"
        f'<span style="x">{name}</span><span> ({party}) inte hade fullgjort skyldig&#xad;heten enligt 6</span>'
        "<span>&#xa0;</span><span>§ lagen om registrering av riksdagsledamöters åtaganden och ekonomiska intressen att "
        f"anmäla uppgifter till det ekonomiska registret inom den i lagen angivna tiden. </span></p>{after}"
    )


def minutes(body: str) -> str:
    contents = "<p>§ 6 Meddelande om underlåtenhet att göra anmälan till ekonomiska registret</p><p>§ 7 Annat</p>"
    contents = contents if "Talmannen" in body else ""
    return f"<html><body>{FILLER}{body}<h1>§ 7 Annat</h1>{FILLER}{contents}</body></html>"


def test_notice_is_read_with_exact_quotes():
    found = parse_notices(running_text(minutes(notice())))
    assert [(n["section"], n["name"], n["party"], n["corrected"]) for n in found] == [("6", "Anna Etta", "S", True)]
    assert found[0]["quotes"][0].endswith("inom den i lagen angivna tiden.")
    assert found[0]["quotes"][1] == "Ledamoten hade dock gjort en anmälan i efterhand."
    uncorrected = parse_notices(running_text(minutes(notice(after=""))))
    assert uncorrected[0]["corrected"] is None and len(uncorrected[0]["quotes"]) == 1


def test_unreadable_notice_is_never_guessed():
    assert parse_notices(running_text(minutes(""))) == []
    for body in (notice(party="okänt parti"), notice().replace("hade meddelat", "meddelade")):
        with pytest.raises(SourceDataError):
            parse_notices(running_text(minutes(body)))
    # Ett läsbart meddelande får inte dölja ett oläsbart i samma protokoll.
    with pytest.raises(SourceDataError):
        parse_notices(running_text(minutes(notice() + notice(party="okänt parti").replace("6</span>", "8</span>", 1))))


def test_sessions_follow_the_parliamentary_year():
    assert parliament_sessions(date(2023, 8, 31)) == ["2022/23"]
    assert parliament_sessions(date(2024, 9, 1)) == ["2022/23", "2023/24", "2024/25"]


def seat(**extra) -> dict:
    return {"personuppdrag": {"uppdrag": [assignment(typ="kammaruppdrag", organ_kod="kam", **extra)]}}


@pytest.fixture
def world(db, make_api, monkeypatch):
    monkeypatch.setattr(people_module, "MIN_MEMBERS", 1)
    state = {"body": notice(), "version": "1", "fetched": 0}

    def listing(_):
        doc = {"dok_id": "HE0915", "datum": "2026-11-10", "systemdatum": state["version"], "beteckning": "15"}
        return {"dokumentlista": {"@sidor": "1", "dokument": doc}}

    def document(_):
        state["fetched"] += 1
        return httpx.Response(200, content=minutes(state["body"]).encode())

    leader = person("1", "Anna", "Etta", **seat())
    leader["personuppdrag"]["uppdrag"].append(
        assignment(typ="partiuppdrag", organ_kod="s", roll_kod="Partiledare", uppgift=["Påhittat parti"])
    )
    people = [leader, person("2", "Bo", "Tvåa", **seat())]
    report = f"<html><p>Utskottet anser att anmä&#xad;lan kom för sent.</p>{FILLER}</html>"
    info = {"dok_id": "HX01KU20", "rm": "2025/26", "beteckning": "KU20", "datum": "2026-06-10 00:00:00"}
    api = make_api({
        "/personlista/": lambda _: person_list(state.get("people", people)),
        "/dokumentlista/": listing,
        "/dokument/HE0915.html": document,
        "/dokument/HX01KU20.html": report.encode(),
        "/dokumentstatus/HX01KU20.json": {"dokumentstatus": {"dokument": info}},
    })
    state["api"] = api
    import_current_members(db, api)
    app.dependency_overrides[get_db] = lambda: db
    yield state
    app.dependency_overrides.clear()


def run(db, state):
    import_notices(db, state["api"], ["2026/27"])
    return db.scalars(select(Finding)).all()


def test_notices_are_idempotent_and_follow_corrections(db, world):
    assert len(run(db, world)) == 1 and len(run(db, world)) == 1
    assert world["fetched"] == 1  # Oförändrade protokoll hämtas inte igen.
    world.update(body="", version="2")
    assert run(db, world) == [] and world["fetched"] == 2


@pytest.mark.parametrize("name,party", [("Anna Etta", "M"), ("Okänd Person", "S")])
def test_uncertain_person_is_left_for_review(db, world, name, party):
    world["body"] = notice(name, party)
    assert run(db, world) == []
    assert db.scalars(select(Minutes)).all() == []  # Räknas inte som genomsökt.
    latest = db.scalars(select(ImportRun).order_by(ImportRun.id.desc())).first()
    assert (latest.rows_failed, latest.missing_fields) == (1, {"meddelande att granska": 1})


def test_two_with_the_same_name_or_no_seat_that_day_do_not_match(db, world):
    twins = [person("1", "Anna", "Etta", **seat()), person("3", "Anna", "Etta", **seat())]
    world["people"] = twins
    import_current_members(db, world["api"])
    assert run(db, world) == []
    world["people"] = [twins[0], person("3", "Anna", "Etta", **seat(**{"from": "2026-11-11 00:00:00"}))]
    import_current_members(db, world["api"])
    found = run(db, world)
    assert [db.get(Person, f.person_id).riksdag_id for f in found] == ["1"]


def ku(quote="Utskottet anser att anmälan kom för sent.", riksdag_id="2", last_name="Tvåa") -> list[KuFinding]:
    return [KuFinding("HX01KU20", "4.2", riksdag_id, last_name, "Tidigare minister", "Anmälde sent", (quote,))]


def test_ku_requires_exact_quote_and_right_person(db, world):
    import_ku(db, world["api"], ku())
    for wrong in (ku(quote="Utskottet anser att allt var fel."), ku(riksdag_id="1"), ku(riksdag_id="saknas")):
        with pytest.raises(SourceDataError):
            import_ku(db, world["api"], wrong)
    assert [f.title for f in db.scalars(select(Finding))] == ["Anmälde sent"]


def test_entered_ku_findings_are_complete():
    assert all(f.document_id in REVIEWED and f.quotes and f.section for f in KU_FINDINGS)


def test_findings_api(db, world):
    client = TestClient(app)
    empty = client.get("/api/v1/findings").json()
    assert empty == {
        "items": [],
        "coverage": {"minutes": 0, "minutes_first": None, "minutes_last": None, "ku_sessions": []},
    }
    run(db, world)
    import_ku(db, world["api"], ku())
    data = client.get("/api/v1/findings").json()
    assert [(i["person"]["last_name"], i["kind"], i["corrected"]) for i in data["items"]] == [
        ("Etta", "register", True), ("Tvåa", "ku", None),
    ]
    assert data["items"][0]["reference"] == "Kammarens protokoll 2026/27:15, § 6"
    assert data["items"][0]["source"]["url"].endswith("/dokument/HE0915.html")
    assert data["coverage"]["minutes"] == 1 and "2025/26" in data["coverage"]["ku_sessions"]
    own = client.get(f"/api/v1/persons/{data['items'][0]['person']['slug']}").json()
    assert [f["title"] for f in own["findings"]] == [data["items"][0]["title"]]


def test_absence_compares_only_members_with_enough_votes(db, world, monkeypatch):
    monkeypatch.setattr(routes, "MIN_COMPARED", 4)
    client = TestClient(app)
    assert client.get("/api/v1/absence").json()["average"] is None  # Inget underlag är inte noll.
    anna, bo = (db.scalar(select(Person).where(Person.riksdag_id == i)) for i in ("1", "2"))
    for n in range(4):
        ballot = Ballot(
            external_id=f"B{n}", session="2026/27", designation="A1", point=n, date=date(2026, 10, 1 + n),
            source_document_id=anna.source_document_id, source_url="https://example.org",
        )
        db.add(ballot)
        db.flush()
        db.add(Vote(person_id=anna.id, ballot_id=ballot.id, choice="absent" if n else "yes"))
        if n < 3:
            db.add(Vote(person_id=bo.id, ballot_id=ballot.id, choice="absent"))
    db.commit()
    data = client.get("/api/v1/absence").json()
    assert [(m["total"], m["absent"], m["share"]) for m in data["members"]] == [(4, 3, 0.75), (3, 3, None)]
    assert [m["party_role"] for m in data["members"]] == ["Partiledare", None]
    assert (data["compared"], data["high"], data["average"]) == (1, 1, 0.75)
    assert (data["first_date"], data["last_date"]) == ("2026-10-01", "2026-10-04")
