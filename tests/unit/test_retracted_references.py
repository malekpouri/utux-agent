"""A retracted work in the existence check and in `utux verify` (ADR-0016, amended).

Every document, reference, work and person is synthetic.
"""

from pathlib import Path

import pytest
from test_citation_existence import DOI, _reference, _Source, _sources, _work
from test_support_check import ALL, S1, S2, S3, S4, S5, SOURCE, _Caller, _events, _ledger
from test_verify import _clock, document, project
from test_verify import _sources as _services
from test_verify import _work as _fetched

from utux.errors import ClaimReviewError, LiteratureUnavailableError
from utux.events.log import EventLog
from utux.interfaces.literature_source import FetchedSource, RetractionStatus
from utux.schemas.claim_ledger import ClaimStatus, Confidence, Reason
from utux.schemas.event import EventType
from utux.schemas.source_record import Concern
from utux.verification.existence import (
    check_bibliography,
    record_bibliography_check,
    resolve_reference,
)
from utux.verification.review import review_claim
from utux.verification.verify import REPORT_FILE, VerifyResult, verify_project

__all__ = ["document", "project"]

RETRACTED = RetractionStatus.RETRACTED
NOT_KNOWN = RetractionStatus.NOT_KNOWN
CONTRADICTS = [
    S1,
    S2,
    {"labels": [S3["labels"][0] | {"label": "contradicts"}]},
    S4,
    {"sources": [S5["sources"][0] | {"label": "contradicts"}]},  # type: ignore[operator]
]


# The existence check


def test_a_retracted_reference_exists_and_has_its_status() -> None:
    sources = _sources(crossref=_Source("crossref", {DOI: _work(retraction=RETRACTED)}))
    result = resolve_reference(_reference(), sources)  # type: ignore[arg-type]
    assert (result.exists, result.reasons, result.retraction) == (True, (), RETRACTED)


@pytest.mark.parametrize("mark", ["RETRACTED: ", "Retracted Article: ", "WITHDRAWN: ", "REMOVED: "])
def test_the_publishers_mark_on_a_retracted_title_is_no_mismatch(mark: str) -> None:
    title = mark + "A synthetic method comparison"
    marked = _Source("crossref", {DOI: _work(title=title, retraction=RETRACTED)})
    result = resolve_reference(_reference(), _sources(crossref=marked))  # type: ignore[arg-type]
    assert result.exists is True
    # Only for a work the source says is retracted; the rule is the same for all others.
    plain = _Source("crossref", {DOI: _work(title=title)})
    result = resolve_reference(_reference(), _sources(crossref=plain))  # type: ignore[arg-type]
    assert result.exists is False


def test_openalex_is_asked_for_the_status_pubmed_does_not_give() -> None:
    pmid = "pmid:1"
    pubmed = _Source("pubmed", {pmid: _work(identifier=pmid)})
    openalex = _Source("openalex", {pmid: _work(identifier=pmid, retraction=RETRACTED)})
    reference = _reference(identifier=pmid)
    result = resolve_reference(reference, _sources(pubmed=pubmed, openalex=openalex))  # type: ignore[arg-type]
    assert (result.resolved_by, result.retraction) == ("pubmed", RETRACTED)
    down = _Source("openalex", errors={pmid: LiteratureUnavailableError("synthetic")})
    result = resolve_reference(reference, _sources(pubmed=pubmed, openalex=down))  # type: ignore[arg-type]
    assert (result.exists, result.retraction) == (True, NOT_KNOWN)


def test_no_second_service_is_asked_when_the_first_gives_a_status() -> None:
    sources = _sources(crossref=_Source("crossref", {DOI: _work(retraction=RETRACTED)}))
    resolve_reference(_reference(), sources)  # type: ignore[arg-type]
    assert sources["openalex"].calls == []


def test_the_event_records_the_status(tmp_path: Path) -> None:
    sources = _sources(crossref=_Source("crossref", {DOI: _work(retraction=RETRACTED)}))
    log = EventLog(tmp_path / "events.jsonl")
    record_bibliography_check(log, check_bibliography([_reference()], sources))  # type: ignore[arg-type]
    (event,) = log
    assert (event.data["outcome"], event.data["retraction"]) == ("exists", "retracted")


# utux verify


def _as(status: RetractionStatus) -> FetchedSource:
    work = _fetched()
    metadata = work.metadata.model_copy(update={"retraction": status})
    return work.model_copy(update={"metadata": metadata})


def _verify(
    project: Path, document: tuple[Path, Path], status: RetractionStatus
) -> tuple[VerifyResult, int]:
    paper, bib = document
    caller = _Caller(ALL)
    result = verify_project(
        project, caller, _services(_as(status)), document=paper, bib=bib, clock=_clock
    )
    return result, len(caller.calls)


def _report(project: Path) -> str:
    return (project / REPORT_FILE).read_text(encoding="utf-8")


def test_a_claim_on_a_retracted_work_is_unverified_with_its_evidence_for_a_person(
    project: Path, document: tuple[Path, Path]
) -> None:
    result, calls = _verify(project, document, RETRACTED)
    (entry,) = _ledger(project)
    assert (entry.status, entry.confidence) == (ClaimStatus.UNVERIFIED, Confidence.LOW)
    assert entry.reasons == (Reason.RETRACTED_SOURCE,)
    # The steps run as for any claim, so that the person sees the quote; the
    # text supports the claim, and still only a person can accept it.
    assert calls == 5
    assert [e.evidence_type for e in entry.evidence] == ["source"]
    assert entry.needs_human
    assert [e.id for e in result.waiting] == ["C001"]
    assert [r.key for r in result.retracted] == ["doe2020"]
    report = _report(project)
    assert "Retracted works cited: `doe2020`" in report
    assert "retracted_source" in report
    assert "utux review" in report
    (event,) = [
        e for e in _events(project, EventType.VERIFICATION_RESULT) if e.data["reference"] == "C001"
    ]
    assert event.data["reasons"] == "retracted_source"


def test_a_verified_claim_falls_when_its_source_is_retracted_later(
    project: Path, document: tuple[Path, Path]
) -> None:
    _verify(project, document, RetractionStatus.NOT_RETRACTED)
    assert _ledger(project)[0].status is ClaimStatus.VERIFIED
    # Even one a person had accepted: the retraction is new to them.
    review_claim(project, "C001", ClaimStatus.VERIFIED, note=None, person="jane")
    _verify(project, document, RETRACTED)
    (entry,) = _ledger(project)
    assert (entry.id, entry.status) == ("C001", ClaimStatus.UNVERIFIED)
    assert (entry.reasons, entry.human) == ((Reason.RETRACTED_SOURCE,), None)


def test_a_person_may_accept_the_claim_and_the_next_check_keeps_that(
    project: Path, document: tuple[Path, Path]
) -> None:
    _verify(project, document, RETRACTED)
    note = "Synthetic: cited as an example of a retracted study."
    review_claim(project, "C001", ClaimStatus.VERIFIED, note=note, person="jane")
    _verify(project, document, RETRACTED)
    (entry,) = _ledger(project)
    assert (entry.status, entry.confidence) == (ClaimStatus.VERIFIED, Confidence.LOW)
    assert entry.human is not None
    assert (entry.human.reviewer, entry.human.note) == ("human:jane", note)
    assert entry.reasons == (Reason.RETRACTED_SOURCE,)


def test_a_retracted_work_without_a_text_can_still_be_accepted_by_a_person(
    project: Path, document: tuple[Path, Path]
) -> None:
    # Many services give no abstract of a retracted work, so there is no quote.
    paper, bib = document
    work = _as(RETRACTED).model_copy(
        update={"text": None, "checked_text": None, "extraction_method": None}
    )
    verify_project(
        project, _Caller(ALL[:1]), _services(work), document=paper, bib=bib, clock=_clock
    )
    (entry,) = _ledger(project)
    assert (entry.status, entry.needs_human) == (ClaimStatus.UNVERIFIED, True)
    assert Reason.RETRACTED_SOURCE in entry.reasons
    review_claim(project, "C001", ClaimStatus.VERIFIED, note=None, person="jane")
    (entry,) = _ledger(project)
    assert (entry.status, entry.confidence) == (ClaimStatus.VERIFIED, Confidence.LOW)
    assert [e.evidence_type for e in entry.evidence] == ["unchecked_source"]


def test_a_claim_without_any_evidence_is_refused_with_a_clear_message(
    project: Path, document: tuple[Path, Path]
) -> None:
    # Its reference does not exist, so the ledger holds no evidence entry.
    paper, bib = document
    verify_project(project, _Caller(ALL[:1]), _services(), document=paper, bib=bib, clock=_clock)
    (entry,) = _ledger(project)
    with pytest.raises(ClaimReviewError, match="no evidence"):
        review_claim(project, "C001", ClaimStatus.VERIFIED, note=None, person="jane")
    assert _ledger(project) == [entry]


def test_a_contradicting_retracted_work_leaves_the_claim_unverified_too(
    project: Path, document: tuple[Path, Path]
) -> None:
    paper, bib = document
    services = _services(_as(RETRACTED))
    verify_project(project, _Caller(CONTRADICTS), services, document=paper, bib=bib, clock=_clock)
    (entry,) = _ledger(project)
    assert entry.status is ClaimStatus.UNVERIFIED
    assert Reason.RETRACTED_SOURCE in entry.reasons


def test_a_claim_is_checked_again_when_the_retraction_was_an_error(
    project: Path, document: tuple[Path, Path]
) -> None:
    _verify(project, document, RETRACTED)
    _verify(project, document, RetractionStatus.NOT_RETRACTED)
    (entry,) = _ledger(project)
    assert (entry.status, entry.reasons) == (ClaimStatus.VERIFIED, ())


def test_an_unknown_status_is_shown_and_changes_nothing(
    project: Path, document: tuple[Path, Path]
) -> None:
    result, calls = _verify(project, document, NOT_KNOWN)
    assert (_ledger(project)[0].status, calls) == (ClaimStatus.VERIFIED, 5)
    assert result.retracted == ()
    assert "`doe2020`: exists (crossref); retraction status not known" in _report(project)


def test_a_concern_is_named_and_changes_no_status(
    project: Path, document: tuple[Path, Path]
) -> None:
    paper, bib = document
    work = _as(RetractionStatus.NOT_RETRACTED)
    metadata = work.metadata.model_copy(
        update={"concerns": (Concern.EXPRESSION_OF_CONCERN, Concern.PARTIAL_RETRACTION)}
    )
    services = _services(work.model_copy(update={"metadata": metadata}))
    verify_project(project, _Caller(ALL), services, document=paper, bib=bib, clock=_clock)
    (entry,) = _ledger(project)
    assert (entry.status, entry.reasons) == (ClaimStatus.VERIFIED, ())
    line = "`doe2020`: exists (crossref); it has an expression of concern and a partial retraction"
    assert line in _report(project)


def test_a_notice_is_named_and_changes_no_status(
    project: Path, document: tuple[Path, Path]
) -> None:
    # Citing the notice itself is how a text says that a work was retracted.
    _verify(project, document, RetractionStatus.RETRACTION_NOTICE)
    assert _ledger(project)[0].status is ClaimStatus.VERIFIED
    assert "`doe2020`: exists (crossref); it is a retraction notice" in _report(project)


def test_a_retracted_work_that_cannot_be_fetched_keeps_its_reason(
    project: Path, document: tuple[Path, Path]
) -> None:
    paper, bib = document
    services = _services(_as(RETRACTED))

    class _NoFetch:
        def resolve(self, identifier: str) -> object:
            return services["crossref"].resolve(identifier)

        def fetch(self, identifier: str) -> object:
            raise LiteratureUnavailableError("synthetic")

    caller = _Caller(ALL)
    verify_project(
        project,
        caller,
        services | {"crossref": _NoFetch()},  # type: ignore[dict-item]
        document=paper,
        bib=bib,
        clock=_clock,
    )
    assert SOURCE.startswith("doi:")
    assert _ledger(project)[0].reasons == (Reason.RETRACTED_SOURCE,)
