from datetime import date as Date
from datetime import datetime
from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

Choice = Literal["yes", "no", "abstain", "absent"]
DocumentType = Literal["mot", "ip", "fr"]


class Model(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Page[T](BaseModel):
    items: list[T]
    total: int
    page: int
    page_size: int


class Source(BaseModel):
    """Varifrån en uppgift kommer och när den hämtades."""

    publisher: str
    url: str
    fetched_at: datetime


class PartyOut(Model):
    code: str
    name: str


class PersonSummary(Model):
    slug: str
    first_name: str
    last_name: str
    party: PartyOut | None
    constituency: str | None
    birth_year: int | None
    status_text: str | None
    is_current: bool
    on_leave: bool
    photo_url: str | None


class AssignmentOut(Model):
    id: int
    organ_code: str
    organ_name: str | None
    role: str
    status: str | None
    category: str
    start_date: Date | None
    end_date: Date | None
    is_current: bool


class BiographySection(BaseModel):
    section: str
    text: str


class VoteStats(BaseModel):
    """Räknat på importerade voteringar där personen har en registrerad rad."""

    total: int
    yes: int
    no: int
    abstain: int
    absent: int
    compared_with_party: int
    differed_from_party: int
    first_date: Date | None
    last_date: Date | None


class ElectionOut(BaseModel):
    election_date: Date
    constituency: str
    party_code: str
    personal_votes: int | None
    personal_vote_share: float | None
    elected_on_personal_votes: bool
    appointed_date: Date | None
    resigned_date: Date | None
    source: Source


class PayItem(BaseModel):
    label: str
    percent: float | None  # Av ledamotsarvodet. NULL för grundarvoden.
    amount: int
    source: Source


class UpcomingPay(BaseModel):
    """Redan beslutat belopp för samma roller som i dag."""

    valid_from: Date
    total: int


class PayOut(BaseModel):
    """Vad rollerna ger rätt till per månad före skatt. Inte vad som har betalats ut."""

    # leave: ledig, och riksdagen anger inte om ledigheten ger rätt till arvode. none: ingen roll med månadsarvode.
    status: Literal["paid", "leave", "none"]
    date: Date
    items: list[PayItem]
    total: int | None
    upcoming: UpcomingPay | None
    not_included: list[str]


class FindingOut(BaseModel):
    """Något riksdagen har slagit fast i ett offentligt dokument. quotes är ordagranna."""

    kind: Literal["register", "ku"]
    date: Date
    role: str
    title: str
    quotes: list[str]
    corrected: bool | None  # NULL när dokumentet inte säger om det är rättat.
    reference: str
    source: Source


class FindingWithPerson(FindingOut):
    person: PersonSummary


class FindingCoverage(BaseModel):
    """Vad som har sökts igenom. Utanför det är läget okänt."""

    minutes: int
    minutes_first: Date | None
    minutes_last: Date | None
    ku_sessions: list[str]


class FindingsOut(BaseModel):
    items: list[FindingWithPerson]
    coverage: FindingCoverage


class MemberAbsence(BaseModel):
    slug: str
    first_name: str
    last_name: str
    party_code: str | None
    constituency: str | None
    photo_url: str | None
    party_role: str | None  # Partiledare eller språkrör. Förklarar inte frånvaron men är relevant att veta.
    total: int
    absent: int
    share: float | None  # NULL när underlaget är för litet för att jämföras.


class AbsenceOut(BaseModel):
    """Frånvaro vid voteringar för tjänstgörande ledamöter. Källan anger inte orsaken."""

    min_votes: int
    high_share: float
    first_date: Date | None
    last_date: Date | None
    compared: int
    high: int
    average: float | None  # Medelvärdet av de jämförda ledamöternas andelar.
    members: list[MemberAbsence]


class PersonDetail(PersonSummary):
    biography: list[BiographySection]
    assignments: list[AssignmentOut]
    votes: VoteStats
    documents: dict[DocumentType, int]
    elections: list[ElectionOut]
    findings: list[FindingOut]
    pay: PayOut | None  # NULL när arvodesreglerna inte är importerade.
    source: Source


class BallotSummary(Model):
    # Riksdagens voterings-ID, inte databasens nyckel.
    id: str = Field(validation_alias=AliasChoices("external_id", "id"))
    session: str
    designation: str
    point: int
    date: Date | None
    subject: str | None
    title: str | None
    point_title: str | None
    committee: str | None
    yes: int
    no: int
    abstain: int
    absent: int


class PersonVote(BaseModel):
    ballot: BallotSummary
    choice: Choice
    party_code: str | None
    party_majority: Choice | None


class PartyTally(Model):
    party_code: str
    yes: int
    no: int
    abstain: int
    absent: int
    majority: Choice | None


class BallotVoter(BaseModel):
    slug: str
    first_name: str
    last_name: str
    party_code: str | None
    constituency: str | None
    choice: Choice


class BallotDetail(BallotSummary):
    proposal: str | None
    winner: str | None
    document_url: str
    parties: list[PartyTally]
    voters: list[BallotVoter]
    source: Source


class DocumentOut(Model):
    external_id: str
    type: DocumentType
    subtype: str | None
    session: str
    designation: str | None
    title: str
    subtitle: str | None
    date: Date | None
    status: str | None
    source_url: str


class PayRateOut(BaseModel):
    valid_from: Date
    amount: int


class PayRateSeries(BaseModel):
    kind: Literal["member", "prime_minister", "minister"]
    current: int | None
    rates: list[PayRateOut]
    source: Source


class PaySupplementOut(BaseModel):
    organ_code: str
    organ_name: str
    role: str
    percent: float
    amount: int | None
    provision: str
    source: Source


class PayRules(BaseModel):
    date: Date
    rates: list[PayRateSeries]
    supplements: list[PaySupplementOut]


class PartyCount(PartyOut):
    members: int


class Facet(BaseModel):
    value: str
    label: str
    count: int


class Meta(BaseModel):
    parties: list[PartyCount]
    constituencies: list[Facet]
    committees: list[Facet]
    sessions: list[str]
    current_members: int
    members_on_leave: int
    ballots: int
    votes: int
    documents: int


class DatasetStatus(BaseModel):
    source_key: str
    dataset: str
    last_status: str
    last_started_at: datetime
    last_success_at: datetime | None
    rows_imported: int | None
    rows_failed: int | None
    missing_fields: dict[str, int]


class SourcesOut(BaseModel):
    datasets: list[DatasetStatus]
    seats_total: int
    seats_verified: int
    seats_in_review: int
    ballots_with_heading: int
    ballots_with_point: int
