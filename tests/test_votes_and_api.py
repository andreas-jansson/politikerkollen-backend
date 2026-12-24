import io
import json
import zipfile
from collections import Counter

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db import get_db
from app.importers import people as people_module
from app.importers.documents import import_documents
from app.importers.people import import_current_members
from app.importers.votes import import_proposals, import_votes, majority
from app.main import app
from app.models import Ballot, Vote
from tests.conftest import person, person_list

BALLOT = "AAAAAAAA-0000-0000-0000-000000000001"


def row(riksdag_id, rost, party="S", **extra):
    return {
        "rm": "2025/26", "beteckning": "FiU1", "votering_id": BALLOT, "punkt": "3", "intressent_id": riksdag_id,
        "parti": party, "valkrets": "Gotlands län", "rost": rost, "avser": "sakfrågan", "votering": "huvud",
        "datum": "2026-01-28", **extra,
    }


def archive(rows) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("HD01FiU1-3-x.json", json.dumps({"dokvotering": {"votering": rows}}))
    return buffer.getvalue()


def documents(request):
    kind = request.url.params["doktyp"]
    if kind == "votering":
        docs = [{
            "dok_id": "HD19FiU1p3", "beteckning": "FiU1", "tempbeteckning": "3", "organ": "FiU",
            "undertitel": "Statens budget", "datum": "2026-01-28",
        }]
    else:
        roles = [("1", "undertecknare"), ("2", "besvaradav")]
        docs = [{
            "dok_id": "HD101", "titel": "En fråga", "rm": "2025/26", "datum": "2026-01-01",
            "dokintressent": {"intressent": [{"intressent_id": i, "roll": r} for i, r in roles]},
        }]
    return {"dokumentlista": {"@sidor": "1", "dokument": docs}}


@pytest.fixture
def loaded(db, make_api, monkeypatch):
    monkeypatch.setattr(people_module, "MIN_MEMBERS", 1)
    current = [person("1", "Anna", "Etta"), person("2", "Bo", "Tvåa"), person("3", "Cia", "100%_Trea")]
    former = person("9", "Dan", "Förre", status="Tidigare riksdagsledamot")

    def persons(request):
        return person_list(former if request.url.params.get("iid") == "9" else current)

    rows = [row("1", "Ja"), row("2", "Ja"), row("3", "Nej"), row("9", "Frånvarande")]
    proposal = {"votering_id": BALLOT.lower(), "rubrik": "Mål &amp; medel", "forslag": "A<BR/>B"}
    api = make_api({
        "/personlista/": persons,
        "/dokumentlista/": documents,
        "/dataset/votering/votering-202526.json.zip": archive(rows),
        "/dokumentstatus/HD01FiU1.json": {
            "dokumentstatus": {"dokutskottsforslag": {"utskottsforslag": proposal}}
        },
    })
    import_current_members(db, api)
    for _ in range(2):  # Andra varvet visar att importen är idempotent.
        import_votes(db, api, "2025/26")
        import_proposals(db, api, "2025/26")
        import_documents(db, api, "ip", "2025/26")
    app.dependency_overrides[get_db] = lambda: db
    yield TestClient(app)
    app.dependency_overrides.clear()


def slug(client, name):
    return client.get("/api/v1/persons", params={"q": name, "status": "all"}).json()["items"][0]["slug"]


def test_votes_are_idempotent_and_former_member_is_added(loaded, db):
    assert db.scalar(select(func.count()).select_from(Vote)) == 4
    ballot = db.scalars(select(Ballot)).one()
    assert (ballot.yes, ballot.no, ballot.abstain, ballot.absent) == (2, 1, 0, 1)
    former = loaded.get("/api/v1/persons", params={"status": "former"}).json()
    assert [p["last_name"] for p in former["items"]] == ["Förre"]


def test_ballot_shows_what_the_vote_was_about(loaded):
    data = loaded.get(f"/api/v1/ballots/{BALLOT.lower()}").json()
    assert data["id"] == BALLOT
    assert (data["title"], data["point_title"], data["proposal"]) == ("Statens budget", "Mål & medel", "A\nB")
    assert data["parties"][0]["majority"] == "yes" and len(data["voters"]) == 4
    assert data["source"]["publisher"] == "Sveriges riksdag"


def test_person_statistics_and_party_comparison(loaded):
    dissenter = loaded.get(f"/api/v1/persons/{slug(loaded, 'Trea')}").json()["votes"]
    assert (dissenter["compared_with_party"], dissenter["differed_from_party"]) == (1, 1)
    absent = loaded.get(f"/api/v1/persons/{slug(loaded, 'Förre')}").json()["votes"]
    assert (absent["absent"], absent["compared_with_party"], absent["differed_from_party"]) == (1, 0, 0)


def test_differed_filter(loaded):
    for name, expected in (("Trea", 1), ("Etta", 0), ("Förre", 0)):
        url = f"/api/v1/persons/{slug(loaded, name)}/votes"
        assert loaded.get(url, params={"differed": True}).json()["total"] == expected


def test_answering_minister_is_not_an_author(loaded):
    counts = [loaded.get(f"/api/v1/persons/{slug(loaded, n)}").json()["documents"]["ip"] for n in ("Etta", "Tvåa")]
    assert counts == [1, 0]


def test_filters_and_wildcards(loaded):
    def total(**params):
        return loaded.get("/api/v1/persons", params=params).json()["total"]

    assert total(committee="FiU") == 3 and total(committee="KU") == 0
    assert total(party="M") == 0 and total(q="anna etta") == 1
    assert total(q="%") == 1 and total(q="_") == 1  # Tecknen söks bokstavligt.


def test_not_found_validation_and_meta(loaded):
    assert loaded.get("/api/v1/persons/saknas").status_code == 404
    assert loaded.get("/api/v1/ballots/saknas").status_code == 404
    assert loaded.get("/api/v1/persons", params={"page": 0}).status_code == 422
    meta = loaded.get("/api/v1/meta").json()
    assert (meta["current_members"], meta["members_on_leave"], meta["votes"]) == (3, 0, 4)
    assert loaded.get("/api/v1/sources").json()["ballots_with_heading"] == 1


@pytest.mark.parametrize(
    "tally,expected",
    [
        ({"yes": 3, "no": 1}, "yes"),
        ({"yes": 2, "no": 2}, None),
        ({"absent": 5}, None),
        ({"abstain": 1, "absent": 9}, "abstain"),
    ],
)
def test_majority(tally, expected):
    assert majority(Counter(tally)) == expected
