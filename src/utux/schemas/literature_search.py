"""Schema of `sources/search/literature-search.json`: one literature search (M3-08).

The file holds what the literature review of stage 2 rests on: the idea
version it was made for, every search with its query, source, date and
outcome, every work found, what was judged of each work read, and the novelty
score that follows.

**The score follows from the file** (`assess`; maintainer, 2026-12-29). A
model judges each work and quotes the passage; these rules decide:

- 0, one work read shares both the idea's question and its approach. Whether
  it also uses the same data is recorded beside it: only a match on the same
  data is "not novel";
- else no score, when a search failed or a work found could not be fetched:
  a missing match then shows nothing;
- else no score, when fewer than `MIN_WORKS_READ` works were read;
- 1, a work read shares the question or the approach. If the abstract does
  not state the other one, it is a possible close match;
- 2, no work read is shown to share either.

A work that was not read never changes the score. One whose title suggests a
close match is marked (`may_be_close`) and named with the result.

A document whose score or verdict does not follow is refused.
"""

from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, StrictBool, model_validator

from utux.schemas.base import ContractDocument, ContractPart, field_problem, raise_field_problems
from utux.schemas.common import ArtifactId, Identifier, NonEmptyText, RelativePath, UtcTimestamp
from utux.schemas.json_io import read_json
from utux.schemas.source_record import Concern

SEARCH_FILE = "sources/search/literature-search.json"
"""Where the file is in a project."""

MIN_WORKS_READ = 5
"""The fewest works read that a score above 0 may rest on (maintainer, 2026-12-29)."""

NonNegative = Annotated[int, Field(ge=0, strict=True)]


class SearchRun(ContractPart):
    """One query on one source.

    Attributes:
        source: The source, such as `openalex`.
        query: The query as it was sent.
        searched_at: When the source was asked.
        outcome: `ok` or `failed`.
        reason: Why it failed, as in the `literature_call` event; else null.
        results: How many works it gave; 0 for a failed search.
    """

    source: Identifier
    query: NonEmptyText
    searched_at: UtcTimestamp
    outcome: Literal["ok", "failed"]
    reason: Identifier | None
    results: NonNegative

    @model_validator(mode="after")
    def _reason_follows_outcome(self) -> Self:
        problems = []
        if self.outcome == "failed" and self.reason is None:
            problems.append(
                field_problem("required_for_failure", "a failed search has a reason", "reason")
            )
        if self.outcome == "ok" and self.reason is not None:
            problems.append(field_problem("not_allowed_when_ok", "must be null", "reason"))
        raise_field_problems(type(self).__name__, problems)
        return self


class PassageQuote(ContractPart):
    """Words of a stored passage, as they stand in it."""

    passage_id: NonEmptyText
    quote: NonEmptyText


class Match(StrEnum):
    """Whether a work shares the idea's question, approach or data.

    Unsure is `not_stated`, never `different`: a doubt must not favour novelty.
    """

    SAME = "same"
    DIFFERENT = "different"
    NOT_STATED = "not_stated"


class Judgement(ContractPart):
    """What a work read shares with the idea.

    Attributes:
        question: Whether it asks the idea's question.
        question_quote: The passage that shows the same question; given
            exactly when `question` is `same`.
        approach: Whether it uses the idea's approach.
        approach_quote: The passage that shows the same approach; given
            exactly when `approach` is `same`.
        data: Whether its data is the idea's.
        data_quote: The passage that states its data; null exactly when
            `data` is `not_stated`.
    """

    question: Match
    question_quote: PassageQuote | None
    approach: Match
    approach_quote: PassageQuote | None
    data: Match
    data_quote: PassageQuote | None

    @model_validator(mode="after")
    def _quotes_follow_the_answers(self) -> Self:
        problems = []
        for name, match, quote in (
            ("question_quote", self.question, self.question_quote),
            ("approach_quote", self.approach, self.approach_quote),
        ):
            if match is Match.SAME and quote is None:
                problems.append(field_problem("required_when_same", "a match is quoted", name))
            if match is not Match.SAME and quote is not None:
                problems.append(field_problem("not_allowed_unless_same", "must be null", name))
        if self.data is not Match.NOT_STATED and self.data_quote is None:
            problems.append(
                field_problem("required_with_data", "stated data is quoted", "data_quote")
            )
        if self.data is Match.NOT_STATED and self.data_quote is not None:
            problems.append(field_problem("not_allowed_without_data", "must be null", "data_quote"))
        raise_field_problems(type(self).__name__, problems)
        return self

    @property
    def close(self) -> bool:
        """Whether the work shares both the question and the approach."""
        return self.question is Match.SAME and self.approach is Match.SAME

    @property
    def possibly_close(self) -> bool:
        """Whether it shares one of the two, and the abstract does not settle the other."""
        return {self.question, self.approach} == {Match.SAME, Match.NOT_STATED}


class NotRead(StrEnum):
    """Why a work found was not read."""

    NO_ABSTRACT = "no_abstract"
    NOT_FOUND = "not_found"
    FETCH_FAILED = "fetch_failed"
    RETRACTED = "retracted"
    RETRACTION_NOTICE = "retraction_notice"


LEFT_OUT = (NotRead.RETRACTED, NotRead.RETRACTION_NOTICE)
"""Works that are left out whatever their text says: nothing about them is judged."""


class FoundWork(ContractPart):
    """A work the searches found, once, whatever the number of searches that found it.

    Attributes:
        identifiers: Its identifiers, as the sources gave them.
        title: Its title, or null.
        year: Its year, or null.
        source_id: The id of its stored source, or null when it was not read.
        not_read_reason: Why it was not read; null when it was.
        judgement: What it shares with the idea; null when it was not read.
        may_be_close: Whether the title of a work not read suggests a close
            match; null for a work read, without a title, or left out
            because it is retracted or a retraction notice.
        concerns: The expressions of concern and partial retractions that
            Crossref reports for it. They change nothing else.
    """

    identifiers: Annotated[tuple[NonEmptyText, ...], Field(min_length=1)]
    title: NonEmptyText | None
    year: int | None
    source_id: NonEmptyText | None
    not_read_reason: NotRead | None
    judgement: Judgement | None
    may_be_close: StrictBool | None
    concerns: tuple[Concern, ...]

    @model_validator(mode="after")
    def _fields_follow_whether_it_was_read(self) -> Self:
        read = self.source_id is not None
        problems = []
        if read and self.judgement is None:
            problems.append(
                field_problem("required_when_read", "a work read is judged", "judgement")
            )
        if not read and self.judgement is not None:
            problems.append(field_problem("not_allowed_unread", "must be null", "judgement"))
        by_title = not read and self.title is not None and self.not_read_reason not in LEFT_OUT
        if by_title and self.may_be_close is None:
            problems.append(
                field_problem("required_when_unread", "its title is judged", "may_be_close")
            )
        if not by_title and self.may_be_close is not None:
            problems.append(field_problem("not_allowed_here", "must be null", "may_be_close"))
        if read == (self.not_read_reason is not None):
            problems.append(
                field_problem(
                    "does_not_match_source_id",
                    "a work has a source_id or a reason why it was not read",
                    "not_read_reason",
                )
            )
        raise_field_problems(type(self).__name__, problems)
        return self


class Feasibility(ContractPart):
    """Whether a person's hypothesis can be tested here, checked before any search.

    Attributes:
        feasible: The result, by fixed rules on the critic's answer.
        reason: Why.
        data: Whether the described data is enough; `not_described` without
            `inputs/data.md`, which is reported and is not infeasible;
            `narrower` when it can run the test but supports only a narrower
            claim than the hypothesis states, which is not infeasible either.
        data_reason: What the hypothesis needs of the data.
        supported_claim: What could be concluded from the described data;
            given exactly when `data` is `narrower`. Conclusions stay within it.
    """

    feasible: StrictBool
    reason: NonEmptyText
    data: Literal["sufficient", "narrower", "insufficient", "not_described"]
    data_reason: NonEmptyText
    supported_claim: NonEmptyText | None

    @model_validator(mode="after")
    def _claim_is_given_for_narrower_data(self) -> Self:
        narrower = self.data == "narrower"
        problems = []
        if narrower and self.supported_claim is None:
            problems.append(
                field_problem(
                    "required_with_narrower", "the narrower claim is stated", "supported_claim"
                )
            )
        if not narrower and self.supported_claim is not None:
            problems.append(
                field_problem("not_allowed_unless_narrower", "must be null", "supported_claim")
            )
        raise_field_problems(type(self).__name__, problems)
        return self


class Verdict(StrEnum):
    """What the searches showed about the idea."""

    CLOSE_SAME_DATA = "close_match_same_data"
    CLOSE_OTHER_DATA = "close_match_other_data"
    CLOSE_DATA_NOT_STATED = "close_match_data_not_stated"
    POSSIBLE_CLOSE = "possible_close_match"
    PARTLY_SHARED = "partly_shared"
    NO_MATCH = "no_match_found"
    INCOMPLETE = "search_incomplete"
    TOO_FEW_READ = "too_few_works_read"
    NO_SEARCH = "no_search_made"


CLOSE_MATCHES = (
    Verdict.CLOSE_SAME_DATA,
    Verdict.CLOSE_OTHER_DATA,
    Verdict.CLOSE_DATA_NOT_STATED,
)
"""The verdicts of score 0."""


def is_incomplete(searches: Sequence[SearchRun], works: Sequence[FoundWork]) -> bool:
    """Whether a search failed, or a work it found could not be fetched."""
    return any(s.outcome == "failed" for s in searches) or any(
        w.not_read_reason is NotRead.FETCH_FAILED for w in works
    )


def assess(
    searches: Sequence[SearchRun], works: Sequence[FoundWork]
) -> tuple[Verdict, Literal[0, 1, 2] | None]:
    """The verdict and the novelty score that follow from a search."""
    if not searches:
        return Verdict.NO_SEARCH, None
    read = [w.judgement for w in works if w.judgement is not None]
    close = {j.data for j in read if j.close}
    if Match.SAME in close:
        return Verdict.CLOSE_SAME_DATA, 0
    if Match.DIFFERENT in close:
        # A close match whose data is not stated may be on the same data.
        if Match.NOT_STATED in close:
            return Verdict.CLOSE_DATA_NOT_STATED, 0
        return Verdict.CLOSE_OTHER_DATA, 0
    if close:
        return Verdict.CLOSE_DATA_NOT_STATED, 0
    if is_incomplete(searches, works):
        return Verdict.INCOMPLETE, None
    if len(read) < MIN_WORKS_READ:
        return Verdict.TOO_FEW_READ, None
    if any(j.possibly_close for j in read):
        return Verdict.POSSIBLE_CLOSE, 1
    if any(Match.SAME in (j.question, j.approach) for j in read):
        return Verdict.PARTLY_SHARED, 1
    return Verdict.NO_MATCH, 2


class LiteratureSearch(ContractDocument):
    """One literature search and what it showed. Every field is required.

    Attributes:
        idea_path: The file that holds the idea: `idea.md` or
            `inputs/hypothesis.md`.
        idea_artifact: The version of it the searches were made for.
        feasibility: The check of a person's hypothesis; null for `idea.md`.
        searches: Every query on every source, in order; empty when none
            was made.
        works: The works found.
        score: The novelty score, or null when there is none.
        verdict: What the score means.
    """

    SCHEMA_VERSION: ClassVar[int] = 1

    idea_path: RelativePath
    idea_artifact: ArtifactId
    feasibility: Feasibility | None
    searches: tuple[SearchRun, ...]
    works: tuple[FoundWork, ...]
    score: Literal[0, 1, 2] | None
    verdict: Verdict

    @model_validator(mode="after")
    def _score_follows(self) -> Self:
        verdict, score = assess(self.searches, self.works)
        problems = [
            field_problem("does_not_follow", f"the searches and works give {wanted}", name)
            for name, wanted, given in (
                ("score", score, self.score),
                ("verdict", verdict.value, self.verdict.value),
            )
            if given != wanted
        ]
        raise_field_problems(type(self).__name__, problems)
        return self


def load_literature_search(path: Path) -> LiteratureSearch:
    """Read and validate a literature search file.

    Raises:
        ContractValidationError: If the file cannot be read or is not valid.
    """
    return LiteratureSearch.validate_document(read_json(path), str(path))
