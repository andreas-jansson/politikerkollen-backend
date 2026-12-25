from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import Select, and_, case, exists, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session, joinedload

from app.api.schemas import (
    AbsenceOut,
    AssignmentOut,
    BallotDetail,
    BallotSummary,
    BallotVoter,
    Choice,
    DatasetStatus,
    DocumentOut,
    DocumentType,
    ElectionOut,
    Facet,
    FindingCoverage,
    FindingOut,
    FindingsOut,
    FindingWithPerson,
    MemberAbsence,
    Meta,
    Page,
    PartyCount,
    PartyTally,
    PayItem,
    PayOut,
    PayRateOut,
    PayRateSeries,
    PayRules,
    PaySupplementOut,
    PersonDetail,
    PersonSummary,
    PersonVote,
    Source,
    SourcesOut,
    UpcomingPay,
    VoteStats,
)
from app.db import get_db
from app.ku_findings import REVIEWED
from app.models import (
    Assignment,
    Ballot,
    BallotPartyTally,
    Document,
    DocumentAuthor,
    ElectionSeat,
    Finding,
    ImportRun,
    Minutes,
    Party,
    PayRate,
    PaySupplement,
    Person,
    SourceDocument,
    Vote,
)
from app.pay import KINDS, ORGANS, calculate, rate_on, supplement_amount

router = APIRouter(prefix="/api/v1")
Db = Annotated[Session, Depends(get_db)]
PageNumber = Annotated[int, Query(ge=1, le=100_000)]
PageSize = Annotated[int, Query(ge=1, le=100)]
Search = Annotated[str | None, Query(max_length=100)]
# Under MIN_COMPARED voteringar säger andelen för lite för att jämföras med andras.
MIN_COMPARED = 100
HIGH_ABSENCE = 0.2
LEADERS = ("Partiledare", "Språkrör")
PUBLISHERS = {"riksdagen": "Sveriges riksdag", "valmyndigheten": "Valmyndigheten"}


def like(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def active(today: date):
    return and_(
        Assignment.withdrawn_at.is_(None),
        or_(Assignment.start_date.is_(None), Assignment.start_date <= today),
        or_(Assignment.end_date.is_(None), Assignment.end_date >= today),
    )


def paginate(db: Session, query: Select, page: int, size: int) -> tuple[list, int]:
    total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    return db.execute(query.limit(size).offset((page - 1) * size)).all(), total


def source(document: SourceDocument, url: str | None = None) -> Source:
    return Source(
        publisher=PUBLISHERS.get(document.source_key, document.source_key),
        url=url or document.url,
        fetched_at=document.last_fetched_at,
    )


def finding_fields(finding: Finding, document: SourceDocument) -> dict:
    fields = {f: getattr(finding, f) for f in FindingOut.model_fields if f != "source"}
    return fields | {"source": source(document)}


def find_person(db: Session, slug: str) -> Person:
    person = db.scalar(select(Person).where(Person.slug == slug).options(joinedload(Person.party)))
    if person is None:
        raise HTTPException(404, "Personen finns inte")
    return person


def load_pay_rules(db: Session) -> tuple[list[PayRate], list[PaySupplement], dict[int, Source]]:
    rates = db.scalars(select(PayRate).order_by(PayRate.valid_from.desc())).all()
    supplements = db.scalars(select(PaySupplement)).all()
    ids = {r.source_document_id for r in (*rates, *supplements)}
    documents = db.scalars(select(SourceDocument).where(SourceDocument.id.in_(ids)))
    return rates, supplements, {d.id: source(d) for d in documents}


def pay_for(db: Session, assignments: list[Assignment], today: date) -> PayOut | None:
    rates, supplements, sources = load_pay_rules(db)
    if not supplements or any(rate_on(rates, kind, today) is None for kind in KINDS):
        return None
    now = calculate(assignments, rates, supplements, today)
    upcoming = None
    if now.items:
        for start in sorted({r.valid_from for r in rates if r.valid_from > today}):
            later = calculate(assignments, rates, supplements, today, rate_date=start)
            if later.total != now.total:
                upcoming = UpcomingPay(valid_from=start, total=later.total)
                break
    return PayOut(
        status=now.status,
        date=today,
        items=[
            PayItem(label=i.label, percent=i.percent, amount=i.amount, source=sources[i.source_document_id])
            for i in now.items
        ],
        total=now.total if now.items else None,
        upcoming=upcoming,
        not_included=now.not_included,
    )


def filter_ballots(query: Select, q: str | None, session: str | None, committee: str | None) -> Select:
    for term in (q or "").split():
        pattern = like(term)
        query = query.where(
            or_(
                Ballot.title.ilike(pattern), Ballot.point_title.ilike(pattern), Ballot.designation.ilike(pattern)
            )
        )
    if session:
        query = query.where(Ballot.session == session)
    if committee:
        query = query.where(Ballot.committee == committee)
    return query


BALLOT_ORDER = (Ballot.date.desc().nulls_last(), Ballot.designation, Ballot.point, Ballot.id)


@router.get("/persons")
def list_persons(
    db: Db,
    q: Search = None,
    party: Annotated[list[str] | None, Query()] = None,
    constituency: str | None = None,
    committee: str | None = None,
    status: Literal["current", "on_leave", "former", "all"] = "current",
    sort: Literal["name", "party", "constituency", "birth_year"] = "name",
    order: Literal["asc", "desc"] = "asc",
    page: PageNumber = 1,
    page_size: PageSize = 48,
) -> Page[PersonSummary]:
    query = select(Person).options(joinedload(Person.party))
    for term in (q or "").split():
        pattern = like(term)
        query = query.where(or_(Person.first_name.ilike(pattern), Person.last_name.ilike(pattern)))
    if party:
        query = query.where(Person.party_code.in_(party))
    if constituency:
        query = query.where(Person.constituency == constituency)
    if committee:
        query = query.where(
            exists().where(
                Assignment.person_id == Person.id, Assignment.organ_code == committee, active(date.today())
            )
        )
    if status != "all":
        query = query.where(
            {
                "current": Person.is_current,
                "on_leave": Person.on_leave,
                "former": and_(~Person.is_current, ~Person.on_leave),
            }[status]
        )
    column = {
        "name": Person.sort_name,
        "party": Person.party_code,
        "constituency": Person.constituency,
        "birth_year": Person.birth_year,
    }[sort]
    ordering = (column.desc() if order == "desc" else column.asc()).nulls_last()
    rows, total = paginate(db, query.order_by(ordering, Person.sort_name, Person.id), page, page_size)
    items = [PersonSummary.model_validate(row[0]) for row in rows]
    return Page(items=items, total=total, page=page, page_size=page_size)


@router.get("/persons/{slug}")
def get_person(db: Db, slug: str) -> PersonDetail:
    person = find_person(db, slug)
    today = date.today()

    def is_active(a: Assignment) -> bool:
        return (a.start_date is None or a.start_date <= today) and (a.end_date is None or a.end_date >= today)

    assignments = db.scalars(
        select(Assignment)
        .where(Assignment.person_id == person.id, Assignment.withdrawn_at.is_(None))
        .order_by(Assignment.start_date.desc().nulls_last(), Assignment.id)
    ).all()

    def count(choice: str):
        return func.count(case((Vote.choice == choice, 1)))

    comparable = and_(Vote.choice != "absent", BallotPartyTally.majority.is_not(None), Vote.party_code != "-")
    stats = db.execute(
        select(
            func.count().label("total"),
            *(count(c).label(c) for c in ("yes", "no", "abstain", "absent")),
            func.count(case((comparable, 1))).label("compared_with_party"),
            func.count(case((and_(comparable, Vote.choice != BallotPartyTally.majority), 1))).label(
                "differed_from_party"
            ),
            func.min(Ballot.date).label("first_date"),
            func.max(Ballot.date).label("last_date"),
        )
        .select_from(Vote)
        .join(Ballot, Ballot.id == Vote.ballot_id)
        .outerjoin(
            BallotPartyTally,
            and_(BallotPartyTally.ballot_id == Vote.ballot_id, BallotPartyTally.party_code == Vote.party_code),
        )
        .where(Vote.person_id == person.id)
    ).one()
    documents = dict(
        db.execute(
            select(Document.type, func.count())
            .join(DocumentAuthor, DocumentAuthor.document_id == Document.id)
            .where(DocumentAuthor.person_id == person.id)
            .group_by(Document.type)
        ).all()
    )
    seats = db.execute(
        select(ElectionSeat, SourceDocument)
        .join(SourceDocument, SourceDocument.id == ElectionSeat.source_document_id)
        .where(ElectionSeat.person_id == person.id, ElectionSeat.match_status == "verified")
        .order_by(ElectionSeat.election_date.desc())
    ).all()
    findings = db.execute(
        select(Finding, SourceDocument)
        .join(SourceDocument, SourceDocument.id == Finding.source_document_id)
        .where(Finding.person_id == person.id)
        .order_by(Finding.date.desc(), Finding.id)
    ).all()
    return PersonDetail(
        **PersonSummary.model_validate(person).model_dump(),
        biography=person.biography,
        assignments=[
            AssignmentOut(
                **{f: getattr(a, f) for f in AssignmentOut.model_fields if f != "is_current"},
                is_current=is_active(a),
            )
            for a in assignments
        ],
        votes=VoteStats(**stats._mapping),
        documents={t: documents.get(t, 0) for t in ("mot", "ip", "fr")},
        elections=[
            ElectionOut(
                **{f: getattr(seat, f) for f in ElectionOut.model_fields if f != "source"},
                source=source(doc),
            )
            for seat, doc in seats
        ],
        findings=[FindingOut(**finding_fields(f, doc)) for f, doc in findings],
        pay=pay_for(db, assignments, today),
        source=source(db.get_one(SourceDocument, person.source_document_id), person.source_url),
    )


@router.get("/persons/{slug}/votes")
def person_votes(
    db: Db,
    slug: str,
    q: Search = None,
    choice: Choice | None = None,
    session: str | None = None,
    committee: str | None = None,
    differed: bool = False,
    page: PageNumber = 1,
    page_size: PageSize = 25,
) -> Page[PersonVote]:
    person = find_person(db, slug)
    query = (
        select(Ballot, Vote.choice, Vote.party_code, BallotPartyTally.majority)
        .join(Vote, Vote.ballot_id == Ballot.id)
        .outerjoin(
            BallotPartyTally,
            and_(BallotPartyTally.ballot_id == Vote.ballot_id, BallotPartyTally.party_code == Vote.party_code),
        )
        .where(Vote.person_id == person.id)
    )
    if choice:
        query = query.where(Vote.choice == choice)
    if differed:
        query = query.where(
            Vote.choice != "absent", Vote.party_code != "-", Vote.choice != BallotPartyTally.majority
        )
    query = filter_ballots(query, q, session, committee).order_by(*BALLOT_ORDER)
    rows, total = paginate(db, query, page, page_size)
    items = [
        PersonVote(
            ballot=BallotSummary.model_validate(ballot),
            choice=own,
            party_code=party,
            party_majority=None if party == "-" else majority,
        )
        for ballot, own, party, majority in rows
    ]
    return Page(items=items, total=total, page=page, page_size=page_size)


@router.get("/persons/{slug}/documents")
def person_documents(
    db: Db,
    slug: str,
    type: DocumentType | None = None,
    page: PageNumber = 1,
    page_size: PageSize = 25,
) -> Page[DocumentOut]:
    person = find_person(db, slug)
    query = (
        select(Document)
        .join(DocumentAuthor, DocumentAuthor.document_id == Document.id)
        .where(DocumentAuthor.person_id == person.id)
        .order_by(Document.date.desc().nulls_last(), Document.external_id.desc())
    )
    if type:
        query = query.where(Document.type == type)
    rows, total = paginate(db, query, page, page_size)
    items = [DocumentOut.model_validate(row[0]) for row in rows]
    return Page(items=items, total=total, page=page, page_size=page_size)


@router.get("/ballots")
def list_ballots(
    db: Db,
    q: Search = None,
    session: str | None = None,
    committee: str | None = None,
    page: PageNumber = 1,
    page_size: PageSize = 25,
) -> Page[BallotSummary]:
    query = filter_ballots(select(Ballot), q, session, committee).order_by(*BALLOT_ORDER)
    rows, total = paginate(db, query, page, page_size)
    items = [BallotSummary.model_validate(row[0]) for row in rows]
    return Page(items=items, total=total, page=page, page_size=page_size)


@router.get("/ballots/{ballot_id}")
def get_ballot(db: Db, ballot_id: str) -> BallotDetail:
    # Slås upp på riksdagens voterings-ID så att länkar överlever en ombyggd databas.
    ballot = db.scalar(select(Ballot).where(Ballot.external_id == ballot_id.upper()))
    if ballot is None:
        raise HTTPException(404, "Voteringen finns inte")
    parties = db.scalars(select(BallotPartyTally).where(BallotPartyTally.ballot_id == ballot.id)).all()
    voters = db.execute(
        select(
            Person.slug, Person.first_name, Person.last_name, Vote.party_code, Vote.constituency, Vote.choice
        )
        .join(Vote, Vote.person_id == Person.id)
        .where(Vote.ballot_id == ballot.id)
        .order_by(Person.sort_name)
    ).all()
    return BallotDetail(
        **BallotSummary.model_validate(ballot).model_dump(),
        proposal=ballot.proposal,
        winner=ballot.winner,
        document_url=ballot.source_url,
        parties=[PartyTally.model_validate(p) for p in parties],
        voters=[BallotVoter(**v._mapping) for v in voters],
        source=source(db.get_one(SourceDocument, ballot.source_document_id)),
    )


@router.get("/absence")
def absence(db: Db) -> AbsenceOut:
    rows = db.execute(
        select(
            Person,
            func.count(Vote.ballot_id).label("total"),
            func.count(case((Vote.choice == "absent", 1))).label("absent"),
        )
        .outerjoin(Vote, Vote.person_id == Person.id)
        .where(Person.is_current)
        .group_by(Person.id)
        .order_by(Person.sort_name, Person.id)
    ).all()
    leaders = dict(
        db.execute(
            select(Assignment.person_id, Assignment.role).where(
                Assignment.category == "partiuppdrag", Assignment.role.in_(LEADERS), active(date.today())
            )
        ).all()
    )
    members = [
        MemberAbsence(
            **{f: getattr(p, f) for f in MemberAbsence.model_fields if hasattr(p, f)},
            party_role=leaders.get(p.id),
            total=total,
            absent=absent,
            share=absent / total if total >= MIN_COMPARED else None,
        )
        for p, total, absent in rows
    ]
    shares = [m.share for m in members if m.share is not None]
    first, last = db.execute(select(func.min(Ballot.date), func.max(Ballot.date))).one()
    return AbsenceOut(
        min_votes=MIN_COMPARED,
        high_share=HIGH_ABSENCE,
        first_date=first,
        last_date=last,
        compared=len(shares),
        high=sum(s > HIGH_ABSENCE for s in shares),
        average=sum(shares) / len(shares) if shares else None,
        members=members,
    )


@router.get("/findings")
def list_findings(db: Db) -> FindingsOut:
    rows = db.execute(
        select(Finding, SourceDocument, Person)
        .join(SourceDocument, SourceDocument.id == Finding.source_document_id)
        .join(Person, Person.id == Finding.person_id)
        .options(joinedload(Person.party))
        .order_by(Finding.date.desc(), Person.sort_name, Finding.id)
    ).all()
    count, first, last = db.execute(
        select(func.count(), func.min(Minutes.date), func.max(Minutes.date))
    ).one()
    ku_imported = db.scalar(
        select(ImportRun.id)
        .where(ImportRun.dataset == "konstitutionsutskottets granskning", ImportRun.status == "succeeded")
        .limit(1)
    )
    return FindingsOut(
        items=[
            FindingWithPerson(**finding_fields(f, doc), person=PersonSummary.model_validate(person))
            for f, doc, person in rows
        ],
        coverage=FindingCoverage(
            minutes=count,
            minutes_first=first,
            minutes_last=last,
            ku_sessions=sorted(REVIEWED.values()) if ku_imported else [],
        ),
    )


@router.get("/pay")
def pay_rules(db: Db) -> PayRules:
    today = date.today()
    rates, supplements, sources = load_pay_rules(db)
    member = rate_on(rates, "member", today)
    series = []
    for kind in KINDS:
        own = [r for r in rates if r.kind == kind]
        if own:
            current = rate_on(own, kind, today)
            series.append(
                PayRateSeries(
                    kind=kind,
                    current=current.amount if current else None,
                    rates=[PayRateOut(valid_from=r.valid_from, amount=r.amount) for r in own],
                    source=sources[own[0].source_document_id],
                )
            )
    order = list(ORGANS)
    ranked = sorted(supplements, key=lambda s: (order.index(s.organ_code), -s.percent))
    return PayRules(
        date=today,
        rates=series,
        supplements=[
            PaySupplementOut(
                organ_code=s.organ_code,
                organ_name=ORGANS[s.organ_code],
                role=s.role,
                percent=s.percent,
                amount=supplement_amount(member, s) if member else None,
                provision=s.provision,
                source=sources[s.source_document_id],
            )
            for s in ranked
        ],
    )


@router.get("/meta")
def meta(db: Db) -> Meta:
    parties = db.execute(
        select(Party.code, Party.name, func.count(Person.id))
        .join(Person, Person.party_code == Party.code)
        .where(Person.is_current)
        .group_by(Party.code, Party.name)
        .order_by(func.count(Person.id).desc(), Party.code)
    ).all()
    constituencies = db.execute(
        select(Person.constituency, func.count())
        .where(Person.is_current, Person.constituency.is_not(None))
        .group_by(Person.constituency)
        .order_by(Person.constituency)
    ).all()
    committees = db.execute(
        select(
            Assignment.organ_code,
            func.max(Assignment.organ_name),
            func.count(Assignment.person_id.distinct()),
        )
        .join(Person, Person.id == Assignment.person_id)
        .where(Person.is_current, active(date.today()), Assignment.category == "uppdrag")
        .where(Assignment.organ_name.ilike("%utskottet"))
        .group_by(Assignment.organ_code)
        .order_by(func.max(Assignment.organ_name))
    ).all()
    current, on_leave = db.execute(
        select(func.count(case((Person.is_current, 1))), func.count(case((Person.on_leave, 1))))
    ).one()
    return Meta(
        parties=[PartyCount(code=c, name=n, members=m) for c, n, m in parties],
        constituencies=[Facet(value=v, label=v, count=n) for v, n in constituencies],
        committees=[Facet(value=v, label=label, count=n) for v, label, n in committees],
        sessions=list(db.scalars(select(Ballot.session).distinct().order_by(Ballot.session.desc()))),
        current_members=current,
        members_on_leave=on_leave,
        ballots=db.scalar(select(func.count()).select_from(Ballot)),
        votes=db.scalar(select(func.count()).select_from(Vote)),
        documents=db.scalar(select(func.count()).select_from(Document)),
    )


@router.get("/sources")
def sources(db: Db) -> SourcesOut:
    latest = db.scalars(
        select(ImportRun)
        .where(ImportRun.status != "running")
        .ext(distinct_on(ImportRun.dataset))
        .order_by(ImportRun.dataset, ImportRun.started_at.desc())
    ).all()
    successes = {
        run.dataset: run
        for run in db.scalars(
            select(ImportRun)
            .where(ImportRun.status == "succeeded")
            .ext(distinct_on(ImportRun.dataset))
            .order_by(ImportRun.dataset, ImportRun.started_at.desc())
        )
    }
    datasets = []
    for run in latest:
        success = successes.get(run.dataset)
        datasets.append(
            DatasetStatus(
                source_key=run.source_key,
                dataset=run.dataset,
                last_status=run.status,
                last_started_at=run.started_at,
                last_success_at=success.finished_at if success else None,
                rows_imported=success.rows_imported if success else None,
                rows_failed=success.rows_failed if success else None,
                missing_fields=success.missing_fields if success else {},
            )
        )
    seats = dict(
        db.execute(select(ElectionSeat.match_status, func.count()).group_by(ElectionSeat.match_status)).all()
    )
    with_point, with_heading = db.execute(
        select(func.count(), func.count(Ballot.point_title)).where(Ballot.report_id.is_not(None))
    ).one()
    return SourcesOut(
        datasets=datasets,
        seats_total=sum(seats.values()),
        seats_verified=seats.get("verified", 0),
        seats_in_review=seats.get("review", 0) + seats.get("unmatched", 0),
        ballots_with_heading=with_heading,
        ballots_with_point=with_point,
    )
