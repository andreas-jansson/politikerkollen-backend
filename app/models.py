"""Datamodell för fas 1 samt arvoden och konstaterade fel i fas 2.

Varje sakuppgift pekar på det hämtade källdokument (SourceDocument) den kommer från.
Tabeller för senare faser (bolag, bidrag, upphandling ...) läggs till när deras källor integreras.
"""

import uuid
from datetime import date as Day
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


class SourceDocument(Base):
    """Ett oförändrat svar från en datakälla. Rådatan ligger på disk under sin sha256."""

    __tablename__ = "source_document"
    __table_args__ = (UniqueConstraint("url", "sha256"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source_key: Mapped[str] = mapped_column(String(40), index=True)
    url: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    raw_path: Mapped[str] = mapped_column(Text)
    first_fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ImportRun(Base):
    __tablename__ = "import_run"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source_key: Mapped[str] = mapped_column(String(40))
    dataset: Mapped[str] = mapped_column(String(80), index=True)
    status: Mapped[str] = mapped_column(String(20), default="running")  # running | succeeded | failed
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rows_imported: Mapped[int] = mapped_column(Integer, default=0)
    rows_failed: Mapped[int] = mapped_column(Integer, default=0)
    missing_fields: Mapped[dict] = mapped_column(JSONB, default=dict)
    error: Mapped[str | None] = mapped_column(Text)


class Party(Base):
    __tablename__ = "party"

    code: Mapped[str] = mapped_column(String(10), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))


class Person(Base):
    """riksdag_id är identiteten mot riksdagen. Personer slås aldrig ihop på namn."""

    __tablename__ = "person"

    id: Mapped[uuid.UUID] = uuid_pk()
    slug: Mapped[str] = mapped_column(String(160), unique=True)
    riksdag_id: Mapped[str] = mapped_column(String(20), unique=True)
    first_name: Mapped[str] = mapped_column(String(120))
    last_name: Mapped[str] = mapped_column(String(120))
    sort_name: Mapped[str] = mapped_column(String(260, collation="C"), index=True)
    birth_year: Mapped[int | None] = mapped_column(Integer)
    gender: Mapped[str | None] = mapped_column(String(20))
    party_code: Mapped[str | None] = mapped_column(ForeignKey("party.code"), index=True)
    constituency: Mapped[str | None] = mapped_column(String(80), index=True)
    status_text: Mapped[str | None] = mapped_column(String(200))
    # Tjänstgör i kammaren just nu. on_leave: har mandat men är ledig, t.ex. statsråd och talman.
    is_current: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    on_leave: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    photo_url: Mapped[str | None] = mapped_column(Text)
    biography: Mapped[list] = mapped_column(JSONB, default=list)
    source_document_id: Mapped[int] = mapped_column(ForeignKey("source_document.id"))
    source_url: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    party: Mapped[Party | None] = relationship()


class Assignment(Base):
    """Uppdrag i riksdag, utskott, parti eller regering. Tidsatt, aldrig raderat."""

    __tablename__ = "assignment"
    __table_args__ = (Index("ix_assignment_organ", "organ_code", "end_date"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    natural_key: Mapped[str] = mapped_column(String(64), unique=True)
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("person.id"), index=True)
    organ_code: Mapped[str] = mapped_column(String(40))
    organ_name: Mapped[str | None] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(120))
    status: Mapped[str | None] = mapped_column(String(60))
    category: Mapped[str] = mapped_column(String(40))
    start_date: Mapped[Day | None] = mapped_column(Date)
    end_date: Mapped[Day | None] = mapped_column(Date)
    # Satt när posten har försvunnit ur källan, dvs. har rättats där.
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_document_id: Mapped[int] = mapped_column(ForeignKey("source_document.id"))


class Ballot(Base):
    __tablename__ = "ballot"
    __table_args__ = (Index("ix_ballot_date", "date"), Index("ix_ballot_report", "report_id"))

    id: Mapped[uuid.UUID] = uuid_pk()
    external_id: Mapped[str] = mapped_column(String(40), unique=True)
    session: Mapped[str] = mapped_column(String(10), index=True)
    designation: Mapped[str] = mapped_column(String(40))
    point: Mapped[int] = mapped_column(Integer)
    date: Mapped[Day | None] = mapped_column(Date)
    subject: Mapped[str | None] = mapped_column(String(40))
    title: Mapped[str | None] = mapped_column(Text)
    point_title: Mapped[str | None] = mapped_column(Text)
    proposal: Mapped[str | None] = mapped_column(Text)
    winner: Mapped[str | None] = mapped_column(String(60))
    committee: Mapped[str | None] = mapped_column(String(20), index=True)
    report_id: Mapped[str | None] = mapped_column(String(40))
    yes: Mapped[int] = mapped_column(Integer, default=0)
    no: Mapped[int] = mapped_column(Integer, default=0)
    abstain: Mapped[int] = mapped_column(Integer, default=0)
    absent: Mapped[int] = mapped_column(Integer, default=0)
    source_document_id: Mapped[int] = mapped_column(ForeignKey("source_document.id"))
    source_url: Mapped[str] = mapped_column(Text)


class Vote(Base):
    """Parti och valkrets är de som gällde vid voteringen, inte dagens."""

    __tablename__ = "vote"

    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("person.id"), primary_key=True)
    ballot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ballot.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    choice: Mapped[str] = mapped_column(String(10))  # yes | no | abstain | absent
    party_code: Mapped[str | None] = mapped_column(String(10))
    constituency: Mapped[str | None] = mapped_column(String(80))


class BallotPartyTally(Base):
    """Härledd ur Vote. majority är NULL när inget alternativ ensamt fick flest röster."""

    __tablename__ = "ballot_party_tally"

    ballot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ballot.id", ondelete="CASCADE"), primary_key=True
    )
    party_code: Mapped[str] = mapped_column(String(10), primary_key=True)
    yes: Mapped[int] = mapped_column(Integer)
    no: Mapped[int] = mapped_column(Integer)
    abstain: Mapped[int] = mapped_column(Integer)
    absent: Mapped[int] = mapped_column(Integer)
    majority: Mapped[str | None] = mapped_column(String(10))


class Document(Base):
    __tablename__ = "document"
    __table_args__ = (Index("ix_document_type_date", "type", "date"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    external_id: Mapped[str] = mapped_column(String(40), unique=True)
    type: Mapped[str] = mapped_column(String(10))  # mot | ip | fr
    subtype: Mapped[str | None] = mapped_column(String(80))
    session: Mapped[str] = mapped_column(String(10))
    designation: Mapped[str | None] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(Text)
    subtitle: Mapped[str | None] = mapped_column(Text)
    date: Mapped[Day | None] = mapped_column(Date)
    status: Mapped[str | None] = mapped_column(String(60))
    source_document_id: Mapped[int] = mapped_column(ForeignKey("source_document.id"))
    source_url: Mapped[str] = mapped_column(Text)


class DocumentAuthor(Base):
    __tablename__ = "document_author"

    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("person.id"), primary_key=True)
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class ElectionSeat(Base):
    """Invald ledamot enligt Valmyndigheten.

    person_id sätts bara vid verifierad matchning; annars är match_status 'review' och
    kopplingen visas inte publikt.
    """

    __tablename__ = "election_seat"
    __table_args__ = (
        UniqueConstraint("election", "constituency_code", "party_code", "candidate_number"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    election: Mapped[str] = mapped_column(String(20))
    election_date: Mapped[Day] = mapped_column(Date)
    constituency_code: Mapped[str] = mapped_column(String(4))
    constituency: Mapped[str] = mapped_column(String(80))
    party_code: Mapped[str] = mapped_column(String(10))
    seat_order: Mapped[int | None] = mapped_column(Integer)
    first_name: Mapped[str] = mapped_column(String(160))
    last_name: Mapped[str] = mapped_column(String(160))
    candidate_number: Mapped[int] = mapped_column(Integer)
    age_on_election_day: Mapped[int | None] = mapped_column(Integer)
    gender: Mapped[str | None] = mapped_column(String(20))
    appointed_date: Mapped[Day | None] = mapped_column(Date)
    resigned_date: Mapped[Day | None] = mapped_column(Date)
    elected_on_personal_votes: Mapped[bool] = mapped_column(Boolean, default=False)
    personal_votes: Mapped[int | None] = mapped_column(Integer)
    personal_vote_share: Mapped[float | None] = mapped_column(Float)
    person_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("person.id"), index=True)
    match_status: Mapped[str] = mapped_column(String(20), default="unmatched")  # verified | review | unmatched
    match_basis: Mapped[dict] = mapped_column(JSONB, default=dict)
    source_document_id: Mapped[int] = mapped_column(ForeignKey("source_document.id"))
    votes_source_document_id: Mapped[int | None] = mapped_column(ForeignKey("source_document.id"))


class PayRate(Base):
    """Beslutat månadsarvode före skatt, från och med valid_from tills nästa rad tar vid."""

    __tablename__ = "pay_rate"

    kind: Mapped[str] = mapped_column(String(20), primary_key=True)  # member | prime_minister | minister
    valid_from: Mapped[Day] = mapped_column(Date, primary_key=True)
    amount: Mapped[int] = mapped_column(Integer)
    source_document_id: Mapped[int] = mapped_column(ForeignKey("source_document.id"))


class PaySupplement(Base):
    """Månatligt tillägg i procent av ledamotsarvodet enligt gällande lag. Äldre lydelser sparas inte."""

    __tablename__ = "pay_supplement"

    organ_code: Mapped[str] = mapped_column(String(40), primary_key=True)
    role: Mapped[str] = mapped_column(String(60), primary_key=True)
    percent: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    provision: Mapped[str] = mapped_column(String(80))
    source_document_id: Mapped[int] = mapped_column(ForeignKey("source_document.id"))


class Minutes(Base):
    """Kammarprotokoll som har sökts igenom efter talmannens meddelanden."""

    __tablename__ = "minutes"

    external_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session: Mapped[str] = mapped_column(String(10))
    date: Mapped[Day] = mapped_column(Date)
    # Källans ändringstid. Protokollen justeras i efterhand och läses då om.
    version: Mapped[str] = mapped_column(String(40))
    source_document_id: Mapped[int] = mapped_column(ForeignKey("source_document.id"))


class Finding(Base):
    """Ett fel eller en anmärkning som riksdagen själv har slagit fast i ett offentligt dokument."""

    __tablename__ = "finding"
    __table_args__ = (UniqueConstraint("document_id", "section", "person_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # register | ku
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("person.id"), index=True)
    date: Mapped[Day] = mapped_column(Date)
    role: Mapped[str] = mapped_column(String(120))
    title: Mapped[str] = mapped_column(Text)
    quotes: Mapped[list] = mapped_column(JSONB)  # Ordagrant ur dokumentet.
    corrected: Mapped[bool | None] = mapped_column(Boolean)  # NULL: framgår inte av dokumentet.
    document_id: Mapped[str] = mapped_column(String(40))
    section: Mapped[str] = mapped_column(String(20))
    reference: Mapped[str] = mapped_column(String(120))
    source_document_id: Mapped[int] = mapped_column(ForeignKey("source_document.id"))
