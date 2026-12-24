"""Testerna kör mot en riktig PostgreSQL. Alla personer i testdatan är påhittade."""

import json

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import ROOT
from app.connectors.http import SourceClient
from app.connectors.riksdagen import RiksdagenClient


@pytest.fixture(scope="session")
def engine(tmp_path_factory):
    import pgserver

    server = pgserver.get_server(tmp_path_factory.mktemp("pg"))
    engine = create_engine(server.get_uri().replace("postgresql://", "postgresql+psycopg://", 1))
    config = Config(ROOT / "alembic.ini")
    config.set_main_option("script_location", str(ROOT / "migrations"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    yield engine
    engine.dispose()
    server.cleanup()


@pytest.fixture
def db(engine):
    with sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    with engine.begin() as connection:
        tables = connection.scalars(
            text("SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename <> 'alembic_version'")
        ).all()
        connection.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))


@pytest.fixture
def make_api(db: Session, tmp_path):
    """RiksdagenClient mot en påhittad server: {sökväg: svar eller funktion}."""

    def build(routes: dict, **options) -> RiksdagenClient:
        def handler(request: httpx.Request) -> httpx.Response:
            answer = routes[request.url.path]
            if callable(answer):
                answer = answer(request)
            if isinstance(answer, httpx.Response):
                return answer
            return httpx.Response(200, content=answer if isinstance(answer, bytes) else json.dumps(answer))

        client = SourceClient(
            db, "riksdagen", transport=httpx.MockTransport(handler), raw_dir=tmp_path, backoff=0, **options
        )
        client.min_interval = 0
        return RiksdagenClient(client)

    return build


def person(riksdag_id: str, first="Test", last="Testsson", party="S", year="1970", **extra) -> dict:
    return {
        "intressent_id": riksdag_id,
        "tilltalsnamn": first,
        "efternamn": last,
        "parti": party,
        "fodd_ar": year,
        "kon": "kvinna",
        "valkrets": "Gotlands län",
        "status": "Tjänstgörande riksdagsledamot",
        "bild_url_192": "https://example.org/x.jpg",
        "personuppdrag": {"uppdrag": [assignment()]},
        "personuppgift": {
            "uppgift": [
                {"kod": "Utbildning", "typ": "biografi", "uppgift": ["Påhittad utbildning."]},
                {"kod": "Föräldrar", "typ": "biografi", "uppgift": ["Ska inte sparas."]},
            ]
        },
        **extra,
    }


def assignment(**extra) -> dict:
    return {
        "organ_kod": "FiU", "roll_kod": "Ledamot", "typ": "uppdrag", "status": "", "ordningsnummer": "1",
        "from": "2022-10-04 00:00:00", "tom": "2099-09-23 00:00:00", "uppgift": ["Finansutskottet"], **extra,
    }


def person_list(people) -> dict:
    return {"personlista": {"person": people}}
