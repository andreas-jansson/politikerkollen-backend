import httpx
import pytest
from sqlalchemy import func, select

from app.connectors.http import SourceDataError, SourceUnavailable
from app.importers import people as people_module
from app.importers.people import import_current_members, import_other_people, sort_key
from app.models import Assignment, ImportRun, Person, SourceDocument
from tests.conftest import assignment, person, person_list


@pytest.fixture(autouse=True)
def small_parliament(monkeypatch):
    monkeypatch.setattr(people_module, "MIN_MEMBERS", 1)


def count(db, model):
    return db.scalar(select(func.count()).select_from(model))


def test_reimport_creates_no_duplicates(db, make_api):
    api = make_api({"/personlista/": person_list([person("1"), person("2", "Annan")])})
    import_current_members(db, api)
    slugs = set(db.scalars(select(Person.slug)))
    import_current_members(db, api)
    assert (count(db, Person), count(db, Assignment), count(db, SourceDocument)) == (2, 2, 1)
    assert set(db.scalars(select(Person.slug))) == slugs


def test_identical_names_stay_separate_people(db, make_api):
    same = [person("1", "Anna", "Testsson", year="1954"), person("2", "Anna", "Testsson", year="1967")]
    import_current_members(db, make_api({"/personlista/": person_list(same)}))
    found = db.scalars(select(Person)).all()
    assert len(found) == len({p.slug for p in found}) == 2


def test_shortened_assignment_is_updated_and_removed_one_is_kept_as_withdrawn(db, make_api):
    before = person("1", personuppdrag={"uppdrag": [assignment(), assignment(organ_kod="KU")]})
    # Ett ensamt uppdrag kommer som objekt, inte lista.
    after = person("1", personuppdrag={"uppdrag": assignment(tom="2024-01-01 00:00:00")})
    import_current_members(db, make_api({"/personlista/": person_list([before])}))
    import_current_members(db, make_api({"/personlista/": person_list([after])}))
    db.expire_all()
    rows = {a.organ_code: a for a in db.scalars(select(Assignment))}
    assert rows["FiU"].end_date.isoformat() == "2024-01-01" and rows["FiU"].withdrawn_at is None
    assert rows["KU"].withdrawn_at is not None


def test_member_who_left_becomes_former(db, make_api):
    import_current_members(db, make_api({"/personlista/": person_list([person("1"), person("2")])}))
    import_current_members(db, make_api({"/personlista/": person_list([person("1")])}))
    db.expire_all()
    assert dict(db.execute(select(Person.riksdag_id, Person.is_current)).all()) == {"1": True, "2": False}


def test_private_biography_is_not_stored(db, make_api):
    import_current_members(db, make_api({"/personlista/": person_list([person("1")])}))
    assert [b["section"] for b in db.scalar(select(Person.biography))] == ["Utbildning"]


def test_missing_values_are_null_and_counted(db, make_api):
    import_current_members(db, make_api({"/personlista/": person_list([person("1", year="", valkrets="")])}))
    assert db.execute(select(Person.birth_year, Person.constituency)).one() == (None, None)
    assert db.scalar(select(ImportRun.missing_fields)) == {"fodd_ar": 1, "valkrets": 1}


def test_truncated_list_does_not_deactivate_members(db, make_api, monkeypatch):
    import_current_members(db, make_api({"/personlista/": person_list([person("1"), person("2")])}))
    monkeypatch.setattr(people_module, "MIN_MEMBERS", 2)
    with pytest.raises(SourceDataError):
        import_current_members(db, make_api({"/personlista/": person_list([person("1")])}))
    db.expire_all()
    assert db.scalar(select(func.count()).where(Person.is_current)) == 2


def test_unavailable_source_is_retried_logged_and_leaves_data(db, make_api):
    import_current_members(db, make_api({"/personlista/": person_list([person("1")])}))
    calls = []

    def down(request):
        calls.append(1)
        return httpx.Response(503)

    with pytest.raises(SourceUnavailable):
        import_current_members(db, make_api({"/personlista/": down}, attempts=3))
    assert len(calls) == 3
    assert count(db, Person) == 1
    assert db.scalars(select(ImportRun.status).order_by(ImportRun.id)).all() == ["succeeded", "failed"]


def test_minister_on_leave_is_included_but_old_member_is_not(db, make_api):
    def seat(**extra):
        return {"uppdrag": [assignment(organ_kod="kam", roll_kod="Riksdagsledamot", typ="kammaruppdrag", **extra)]}

    serving = person("1", personuppdrag=seat(status="Tjänstgörande"))
    minister = person("2", "Eva", "Ledig", status="Påhittat statsråd", personuppdrag=seat(status="Ledig"))
    left = person("3", personuppdrag=seat(status="Tjänstgörande", tom="2024-05-01 00:00:00"))
    old = person("4", personuppdrag=seat(status="Tjänstgörande", tom="1998-10-04 00:00:00"))

    def answer(request):
        everyone = request.url.params.get("rdlstatus") == "samtliga"
        return person_list([serving, minister, left, old] if everyone else [serving])

    api = make_api({"/personlista/": answer})
    import_current_members(db, api)
    import_other_people(db, api)
    rows = db.execute(select(Person.riksdag_id, Person.is_current, Person.on_leave).order_by(Person.riksdag_id)).all()
    assert [tuple(r) for r in rows] == [("1", True, False), ("2", False, True), ("3", False, False)]


def test_swedish_sort_order():
    names = ["Öberg", "Ek", "Ågren", "Zetter", "Ärlig", "Ekö"]
    assert sorted(names, key=lambda n: sort_key(n, "")) == ["Ek", "Ekö", "Zetter", "Ågren", "Ärlig", "Öberg"]
