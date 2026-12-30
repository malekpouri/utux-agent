"""Stage 2: search, novelty and `literature.md` (M3-08).

The query writer writes queries; the sources are searched; the literature
reviewer judges each work whose abstract could be read against the idea, then
writes what the works say and what they leave open. The models propose; fixed
rules decide:

- a work shares the idea's question, its approach or its data only with a
  quote that stands word for word in one of its stored passages;
- the score and what it means follow from the judged works
  (`utux.schemas.literature_search.assess`). It is never shown without its
  meaning, the number of works read, and that they were judged from abstracts;
- nothing here says that an idea is novel: at most, that no close match was
  found, in which sources, when and with which queries;
- every statement cites at least one stored passage by id, and only works
  whose reference passes the citation existence check (ADR-0016) are cited in
  `literature.md` by key and listed in `references.bib`.

This module holds the rules and the calls to the sources; `utux.core.workflow`
asks the models, records the artifacts and routes the run.
"""

import re
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from utux.errors import (
    AnswerRejectedError,
    BibTeXError,
    LiteratureCallRefusedError,
    LiteratureNotFoundError,
    LiteratureSourceError,
)
from utux.interfaces.literature_source import (
    FetchedSource,
    RetractionStatus,
    WorkMetadata,
    concerns_text,
)
from utux.schemas.literature_search import (
    CLOSE_MATCHES,
    LEFT_OUT,
    MIN_WORKS_READ,
    Feasibility,
    FoundWork,
    Judgement,
    LiteratureSearch,
    Match,
    NotRead,
    PassageQuote,
    SearchRun,
    Verdict,
    is_incomplete,
)
from utux.schemas.source_record import Author, Concern
from utux.sources.calls import DATA_POLICY_LOCAL_ONLY, literature_reason
from utux.sources.passages import Passage
from utux.verification.bibtex import parse_bibtex, reference_of
from utux.verification.claims import citation_keys
from utux.verification.existence import BibliographyCheck, Reference, normalise

SEARCHED = ("openalex", "arxiv")
"""The sources that are searched, in order. Semantic Scholar is not built."""
MAX_QUERIES = 4
RESULTS_PER_SEARCH = 10
"""How many works one query asks of one source (maintainer, 2026-12-29)."""
BATCH = 10
"""How many works one call judges."""
MAX_JUDGE_CALLS = -(-MAX_QUERIES * RESULTS_PER_SEARCH * len(SEARCHED) // BATCH)
MAX_CITABLE = 20
"""How many works are checked for existence and offered for the statements."""
MIN_QUOTE_WORDS = 4
"""The fewest words of a quote that shows a shared question or approach."""
MAX_QUOTE_LENGTH = 300

QUOTE_NOT_FOUND = "quote_not_found"
DATA_QUOTE_MISMATCH = "data_quote_mismatch"
MATCH_QUOTE_MISMATCH = "match_quote_mismatch"
WORKS_MISMATCH = "works_mismatch"
UNKNOWN_PASSAGE = "unknown_passage"
NOVELTY_CLAIMED = "novelty_claimed"
CITATION_WRITTEN = "citation_written"
REPEATED_QUERY = "repeated_query"
"""The codes of this stage's rejections, logged as `retry_reason`."""

_SHOWN = {"openalex": "OpenAlex", "arxiv": "arXiv", "crossref": "Crossref", "pubmed": "PubMed"}

Text = Annotated[str, Field(min_length=1, strict=True)]
Line = Annotated[str, Field(pattern=r"^[^\r\n]*\S[^\r\n]*$", strict=True)]
"""One line that is not blank: it is written into a list or a table."""


class _Output(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# What the models answer --------------------------------------------------------------------


class Queries(_Output):
    """The query writer's answer."""

    queries: Annotated[
        tuple[Annotated[str, Field(pattern=r"^[^\r\n]*\S[^\r\n]*$", max_length=200)], ...],
        Field(min_length=1, max_length=MAX_QUERIES),
    ]


class Quote(_Output):
    """Words of a passage, named as the reviewer sees it, such as `W3.2`."""

    passage: Line
    quote: Text


class WorkJudgement(_Output):
    """What one work shares with the idea."""

    id: Line
    question: Match
    question_quote: Quote | None
    approach: Match
    approach_quote: Quote | None
    data: Match
    data_quote: Quote | None


class Judgements(_Output):
    """The reviewer's judgement of a batch of works.

    `titles` names the works not read, such as `U2`, that may be close by title.
    """

    works: tuple[WorkJudgement, ...]
    titles: tuple[Line, ...]


class Statement(_Output):
    """One statement on what the works say, with the passages it rests on."""

    text: Line
    passages: Annotated[tuple[Line, ...], Field(min_length=1)]


class Gap(_Output):
    """A topic the works cover, and what of it the works read leave open."""

    topic: Line
    passages: Annotated[tuple[Line, ...], Field(min_length=1)]
    open: Line


class Review(_Output):
    """The reviewer's statements and gap table."""

    statements: Annotated[tuple[Statement, ...], Field(min_length=1, max_length=20)]
    gaps: Annotated[tuple[Gap, ...], Field(max_length=8)]


class HypothesisCheck(_Output):
    """The critic's answer on whether a person's hypothesis can be tested here."""

    tools_feasible: Annotated[bool, Field(strict=True)]
    tools_reason: Text
    packages: tuple[Line, ...]
    data: Literal["sufficient", "narrower", "insufficient", "not_described"]
    data_reason: Text
    supported_claim: Text | None

    @model_validator(mode="after")
    def _claim_is_given_for_narrower_data(self) -> Self:
        if (self.data == "narrower") != (self.supported_claim is not None):
            raise ValueError('supported_claim is given exactly when data is "narrower"')
        return self


# The works ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class ReadWork:
    """A work whose text was read, as the reviewer sees it.

    Attributes:
        name: `W1` and up, in the order found.
        source_id: The id of its stored source.
        title: Its title, or null.
        year: Its year, or null.
        passages: The passages of its stored text; `W1.1` is the first.
    """

    name: str
    source_id: str
    title: str | None
    year: int | None
    passages: tuple[Passage, ...]


def work_text(work: ReadWork) -> str:
    """A work with its numbered passages."""
    year = "" if work.year is None else f" ({work.year})"
    lines = [f"{work.name}: {work.title or 'no title'}{year}"]
    lines += [f"{work.name}.{n}: {p.text}" for n, p in enumerate(work.passages, start=1)]
    return "\n".join(lines)


def _passages(works: Iterable[ReadWork]) -> dict[str, tuple[ReadWork, Passage]]:
    return {
        f"{work.name}.{n}": (work, passage)
        for work in works
        for n, passage in enumerate(work.passages, start=1)
    }


_ARXIV_DOI = re.compile(r"^doi:10\.48550/arxiv\.(.+)$")


def _same_work_keys(work: WorkMetadata) -> set[str]:
    identifier = work.identifier.lower()
    preprint = _ARXIV_DOI.match(identifier)
    if preprint is not None:
        identifier = f"arxiv:{preprint.group(1)}"
    if identifier.startswith("arxiv:"):
        identifier = re.sub(r"v\d+$", "", identifier)
    keys = {identifier}
    if work.title is not None and work.year is not None and normalise(work.title):
        keys.add(f"title:{normalise(work.title)}:{work.year}")
    return keys


def merge_found(found: Iterable[WorkMetadata]) -> list[list[WorkMetadata]]:
    """The works found, each once, in the order found.

    Two results are one work when their identifier is the same, an arXiv
    DOI being the arXiv id without its version, or when both title and year are.
    """
    groups: list[list[WorkMetadata]] = []
    keys: list[set[str]] = []
    for work in found:
        own = _same_work_keys(work)
        matching = [i for i, known in enumerate(keys) if known & own]
        if not matching:
            groups.append([work])
            keys.append(own)
            continue
        first, *others = matching
        groups[first].append(work)
        keys[first] |= own
        for index in reversed(others):
            groups[first] += groups.pop(index)
            keys[first] |= keys.pop(index)
    return groups


# Searching and reading ---------------------------------------------------------------------


class Searcher(Protocol):
    """What the stage asks of a logged source."""

    def search(self, query: str, limit: int) -> tuple[WorkMetadata, ...]:
        """Find works, asked afresh."""
        ...

    def fetch(self, identifier: str) -> FetchedSource:
        """Fetch a work and its text."""
        ...

    def resolve(self, identifier: str) -> WorkMetadata:
        """Resolve an identifier."""
        ...


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class Found:
    """The searches made, and the works they found, each once, with who found it."""

    searches: tuple[SearchRun, ...]
    works: tuple[tuple[tuple[str, WorkMetadata], ...], ...]


RETRY_WAIT_SECONDS = 30.0
"""How long failed searches wait before they are made once more."""


def _search_once(
    source: Searcher, name: str, query: str, clock: Callable[[], str]
) -> tuple[SearchRun, tuple[WorkMetadata, ...]]:
    asked_at = clock()
    reason: str | None = None
    works: tuple[WorkMetadata, ...] = ()
    try:
        works = source.search(query, RESULTS_PER_SEARCH)
    except LiteratureCallRefusedError:
        reason = DATA_POLICY_LOCAL_ONLY
    except LiteratureSourceError as error:
        reason = literature_reason(error)
    search = SearchRun(
        source=name,
        query=query,
        searched_at=asked_at,
        outcome="ok" if reason is None else "failed",
        reason=reason,
        results=len(works),
    )
    return search, works


def run_searches(
    queries: Sequence[str],
    sources: Mapping[str, Searcher],
    clock: Callable[[], str] = _now,
    wait: Callable[[float], None] = time.sleep,
) -> Found:
    """Send every query to every source that is searched; a failure is recorded, never hidden.

    A source already tries a call again, with waits, before it fails. The
    searches that failed all the same are made once more after the others, and
    the last try is the one kept; the event log has both.
    """
    asked = [(name, query) for query in queries for name in SEARCHED if name in sources]
    tried = [_search_once(sources[name], name, query, clock) for name, query in asked]
    again = [
        index
        for index, (search, _) in enumerate(tried)
        if search.outcome == "failed" and search.reason != DATA_POLICY_LOCAL_ONLY
    ]
    if again:
        wait(RETRY_WAIT_SECONDS)
    for index in again:
        name, query = asked[index]
        tried[index] = _search_once(sources[name], name, query, clock)
    searches = [search for search, _ in tried]
    found: list[WorkMetadata] = []
    source_of: dict[str, str] = {}
    for search, works in tried:
        for work in works:
            source_of.setdefault(work.identifier, search.source)
            found.append(work)
    groups = [
        tuple({m.identifier: (source_of[m.identifier], m) for m in group}.values())
        for group in merge_found(found)
    ]
    return Found(tuple(searches), tuple(groups))


@dataclass(frozen=True)
class Fetched:
    """A work's text, from the first of its identifiers that gives one, or why there is none."""

    route: str | None
    source: FetchedSource | None
    not_read: NotRead | None
    concerns: tuple[Concern, ...] = ()


def standing(
    group: Sequence[tuple[str, WorkMetadata]], sources: Mapping[str, Searcher]
) -> tuple[NotRead | None, tuple[Concern, ...]]:
    """Whether a work is retracted or a retraction notice, and so not read; and its concerns.

    What the search said counts first. For a DOI Crossref is asked too, as
    each service knows retractions the other lacks. When it does not answer,
    what the search said stands.
    """
    statuses = {work.retraction for _, work in group}
    concerns = {c for _, work in group for c in work.concerns}
    crossref = sources.get("crossref")
    if crossref is not None and not statuses & _TAKEN_BACK.keys():
        for _, work in group:
            if work.identifier.startswith("doi:"):
                try:
                    known = crossref.resolve(work.identifier)
                except LiteratureSourceError:
                    continue
                statuses.add(known.retraction)
                concerns.update(known.concerns)
    gone = next((reason for status, reason in _TAKEN_BACK.items() if status in statuses), None)
    return gone, tuple(c for c in Concern if c in concerns)


_TAKEN_BACK = {
    RetractionStatus.RETRACTED: NotRead.RETRACTED,
    RetractionStatus.RETRACTION_NOTICE: NotRead.RETRACTION_NOTICE,
}


def fetch_work(
    group: Sequence[tuple[str, WorkMetadata]], sources: Mapping[str, Searcher]
) -> Fetched:
    """Fetch a work through each identifier it was found by, until one gives its text."""
    gone, concerns = standing(group, sources)
    if gone is not None:
        return Fetched(None, None, gone, concerns)
    reasons: set[NotRead] = set()
    for name, work in group:
        try:
            fetched = sources[name].fetch(work.identifier)
        except LiteratureNotFoundError:
            reasons.add(NotRead.NOT_FOUND)
            continue
        except LiteratureSourceError:
            reasons.add(NotRead.FETCH_FAILED)
            continue
        if fetched.metadata.retraction in _TAKEN_BACK:
            return Fetched(None, None, _TAKEN_BACK[fetched.metadata.retraction], concerns)
        if fetched.text is not None:
            return Fetched(name, fetched, None, concerns)
        reasons.add(NotRead.NO_ABSTRACT)
    # A failure first: the text may exist, so the search is incomplete.
    for reason in (NotRead.FETCH_FAILED, NotRead.NO_ABSTRACT, NotRead.NOT_FOUND):
        if reason in reasons:
            return Fetched(None, None, reason, concerns)
    raise ValueError("a work found has at least one identifier")


# The checks of the answers -----------------------------------------------------------------


def _plain(text: str) -> str:
    return " ".join(text.split())


def check_queries(answer: Queries) -> None:
    """Refuse queries that repeat each other.

    Raises:
        AnswerRejectedError: Two queries have the same words in the same order.
    """
    seen = {_plain(q).lower() for q in answer.queries}
    if len(seen) != len(answer.queries):
        raise AnswerRejectedError(REPEATED_QUERY, "two queries are the same; every query differs")


def _check_quote(
    quote: Quote, work: ReadWork, known: Mapping[str, tuple[ReadWork, Passage]], words: int
) -> None:
    held = known.get(quote.passage)
    where = f"{work.name}: the quote {quote.quote!r}"
    if held is None or held[0].name != work.name:
        raise AnswerRejectedError(
            QUOTE_NOT_FOUND, f"{where} names {quote.passage}, which is not a passage of the work"
        )
    if _plain(quote.quote) not in _plain(held[1].text):
        raise AnswerRejectedError(
            QUOTE_NOT_FOUND, f"{where} does not stand word for word in {quote.passage}"
        )
    if len(quote.quote.split()) < words or len(quote.quote) > MAX_QUOTE_LENGTH:
        raise AnswerRejectedError(
            QUOTE_NOT_FOUND,
            f"{where} must have at least {words} words and at most {MAX_QUOTE_LENGTH} characters",
        )


def check_judgements(
    answer: Judgements, works: Sequence[ReadWork], titles: Sequence[str] = ()
) -> None:
    """Refuse judgements that miss a work or quote what its passages do not say.

    Args:
        answer: The reviewer's answer.
        works: The works it was given to read.
        titles: The names of the works it was given only the titles of.

    Raises:
        AnswerRejectedError: The works are not judged exactly once each, a
            title is marked that was not given, a quote does not stand in the
            passage it names, or an answer that needs a quote has none.
    """
    by_name = {w.name: w for w in works}
    if sorted(j.id for j in answer.works) != sorted(by_name):
        raise AnswerRejectedError(
            WORKS_MISMATCH, f"judge each of {', '.join(by_name)} exactly once, by its id"
        )
    if len(set(answer.titles)) != len(answer.titles) or not set(answer.titles) <= set(titles):
        given = f"only {', '.join(titles)}, each once" if titles else "none, as none was given"
        raise AnswerRejectedError(WORKS_MISMATCH, f'"titles" may name {given}')
    known = _passages(works)
    for judged in answer.works:
        work = by_name[judged.id]
        if (judged.data is Match.NOT_STATED) != (judged.data_quote is None):
            raise AnswerRejectedError(
                DATA_QUOTE_MISMATCH,
                f"{judged.id}: data_quote is given exactly when data is same or different",
            )
        for name, match, quote in (
            ("question", judged.question, judged.question_quote),
            ("approach", judged.approach, judged.approach_quote),
        ):
            if (match is Match.SAME) != (quote is not None):
                raise AnswerRejectedError(
                    MATCH_QUOTE_MISMATCH,
                    f"{judged.id}: {name}_quote is given exactly when {name} is same",
                )
            if quote is not None:
                _check_quote(quote, work, known, MIN_QUOTE_WORDS)
        if judged.data_quote is not None:
            _check_quote(judged.data_quote, work, known, 1)


_NOVELTY_CLAIM = re.compile(
    r"\bnovel(?:ty|ties)?\b|\bunprecedented\b|\bnever (?:been|before)\b"
    r"|\b(?:nobody|no one) (?:has|have|had)\b"
    r"|\bfirst (?:study|work|paper|time|attempt)\b"
    r"|\bno (?:prior|previous|earlier|existing|other|known) "
    r"(?:work|works|study|studies|paper|papers|research)\b",
    re.IGNORECASE,
)


_WORK_NAMED = re.compile(r"\bW\d+\.\d+\b")
"""A passage id as the reviewer sees it, which means nothing to a reader."""


def _check_own_words(text: str) -> None:
    claim = _NOVELTY_CLAIM.search(text)
    if claim is not None:
        raise AnswerRejectedError(
            NOVELTY_CLAIMED,
            f"{text!r} says {claim.group(0)!r}; a search cannot show that something is new, so "
            "say only what the works read cover",
        )
    if citation_keys(text) or _WORK_NAMED.search(text):
        raise AnswerRejectedError(
            CITATION_WRITTEN,
            f"{text!r} holds a citation; name passages in 'passages', and none in the text",
        )


def check_review(answer: Review, works: Sequence[ReadWork]) -> None:
    """Refuse statements that rest on no given passage, or that claim novelty.

    Raises:
        AnswerRejectedError: A passage is not one of the works given, or a
            text claims novelty or writes a citation of its own.
    """
    known = _passages(works)
    cited = [p for s in answer.statements for p in s.passages]
    cited += [p for g in answer.gaps for p in g.passages]
    unknown = [p for p in cited if p not in known]
    if unknown:
        raise AnswerRejectedError(
            UNKNOWN_PASSAGE, f"{', '.join(unknown)}: not a passage of the works given"
        )
    for text in [s.text for s in answer.statements] + [
        t for g in answer.gaps for t in (g.topic, g.open)
    ]:
        _check_own_words(text)


def judgement_of(judged: WorkJudgement, works: Sequence[ReadWork]) -> Judgement:
    """A checked judgement, with the real passage ids."""
    known = _passages(works)

    def quoted(quote: Quote | None) -> PassageQuote | None:
        if quote is None:
            return None
        return PassageQuote(
            passage_id=known[quote.passage][1].passage_id, quote=_plain(quote.quote)
        )

    return Judgement(
        question=judged.question,
        question_quote=quoted(judged.question_quote),
        approach=judged.approach,
        approach_quote=quoted(judged.approach_quote),
        data=judged.data,
        data_quote=quoted(judged.data_quote),
    )


# The hypothesis check ----------------------------------------------------------------------


def _package(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


def feasibility_of(
    answer: HypothesisCheck, packages: Iterable[str], *, data_described: bool
) -> Feasibility:
    """Whether a hypothesis can be tested here, by fixed rules on the critic's answer.

    It cannot when the critic says that the tools do not allow it, when it
    needs a package the image lacks, or when the described data is not
    enough. Without a data description the data is `not_described`, which is
    reported and does not make it infeasible (maintainer, 2026-12-29). Nor
    does data that supports only a narrower claim: the claim is kept as the
    limit of what can be concluded.
    """
    present = {_package(p) for p in packages}
    missing = [p for p in answer.packages if _package(p) not in present]
    data = answer.data if data_described else "not_described"
    against = [] if answer.tools_feasible else [answer.tools_reason]
    if missing:
        against.append(f"It needs {', '.join(missing)}, which the pack's image does not have.")
    if data == "insufficient":
        against.append(f"The described data is not enough: {answer.data_reason}")
    return Feasibility(
        feasible=not against,
        reason=" ".join(against) or answer.tools_reason,
        data=data,
        data_reason=answer.data_reason,
        supported_claim=answer.supported_claim if data == "narrower" else None,
    )


def limit_text(found: Feasibility) -> str:
    """The limit the data puts on the conclusions, or an empty text."""
    if found.supported_claim is None:
        return ""
    return (
        "The described data supports only a narrower claim than the hypothesis states: "
        f"{found.supported_claim}"
    )


# References --------------------------------------------------------------------------------


def _bib_value(text: str) -> str:
    return " ".join(re.sub(r"[{}\\]", " ", text).split())


def _bib_author(author: Author) -> str:
    if author.family is not None:
        family = _bib_value(author.family)
        given = "" if author.given is None else f", {_bib_value(author.given)}"
        # In braces: a family name is read whole, whatever its words.
        return f"{{{family}}}{given}"
    name = _bib_value(author.display_name or "")
    # A comma or an "and" would be read as the parts of a name, or as two names.
    return f"{{{name}}}" if re.search(r",|\band\b", name, re.IGNORECASE) else name


def bibliography_entry(key: str, work: WorkMetadata) -> str | None:
    """A work's BibTeX entry, or None when its reference could not be checked by it.

    The entry is read back with utux's own reader, and is used only if it
    gives the same identifier, title and year.
    """
    scheme, _, value = work.identifier.partition(":")
    where = {
        "doi": f"  doi = {{{value}}},\n",
        "arxiv": f"  eprint = {{{value}}},\n  archiveprefix = {{arXiv}},\n",
        "pmid": f"  pmid = {{{value}}},\n",
    }.get(scheme)
    if where is None or work.title is None or work.year is None or not work.authors:
        return None
    venue = "" if work.venue is None else f"  journal = {{{_bib_value(work.venue)}}},\n"
    entry = (
        f"@article{{{key},\n"
        f"  title = {{{_bib_value(work.title)}}},\n"
        f"  author = {{{' and '.join(_bib_author(a) for a in work.authors)}}},\n"
        f"  year = {{{work.year}}},\n{venue}{where}}}\n"
    )
    try:
        (read,) = parse_bibtex(entry, key)
    except (BibTeXError, ValueError):
        return None
    reference = reference_of(read)
    same = (
        reference.identifier == work.identifier
        and reference.year == work.year
        and reference.first_author_family is not None
        and normalise(reference.title or "") == normalise(_bib_value(work.title))
    )
    return entry if same else None


def _ascii(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]", "", folded.lower())


def reference_keys(works: Sequence[WorkMetadata]) -> list[str]:
    """A citation key for each work: first author and year, with a letter when taken."""
    taken: set[str] = set()
    keys = []
    for work in works:
        name = ""
        if work.authors:
            first = work.authors[0]
            name = first.family or (first.display_name or "").split()[-1]
        base = f"{_ascii(name) or 'work'}{work.year or ''}"
        key, number = base, 0
        while key in taken:
            number += 1
            key = f"{base}{_letters(number)}"
        taken.add(key)
        keys.append(key)
    return keys


def _letters(number: int) -> str:
    text = ""
    while number:
        number, digit = divmod(number - 1, 26)
        text = chr(ord("a") + digit) + text
    return text


@dataclass(frozen=True)
class Citable:
    """A work offered for citation: its reference, and whether that passed its check."""

    work: ReadWork
    key: str
    entry: str | None
    status: str
    """`exists`, the failed rules, `existence_check_incomplete`, `no_reference`, or
    `retracted` or `retraction_notice`."""

    @property
    def exists(self) -> bool:
        """Whether the reference passed its check, so that it may be cited."""
        return self.status == "exists"


def candidates(
    works: Sequence[ReadWork], judgements: Mapping[str, Judgement]
) -> tuple[ReadWork, ...]:
    """The works offered for citation: first those that share something, then as found."""

    def shared(work: ReadWork) -> tuple[int, int]:
        judged = judgements[work.name]
        parts = (judged.question, judged.approach)
        return -parts.count(Match.SAME), -parts.count(Match.NOT_STATED)

    return tuple(sorted(works, key=shared)[:MAX_CITABLE])


def citable(
    works: Sequence[ReadWork],
    metadata: Mapping[str, WorkMetadata],
    check: Callable[[Sequence[Reference]], BibliographyCheck],
) -> tuple[Citable, ...]:
    """Check the reference of every candidate, as `utux verify` does."""
    keys = reference_keys([metadata[w.name] for w in works])
    entries = {
        key: bibliography_entry(key, metadata[work.name])
        for key, work in zip(keys, works, strict=True)
    }
    references = [reference_of(parse_bibtex(e, k)[0]) for k, e in entries.items() if e is not None]
    results = {r.key: r for r in check(references).results} if references else {}
    found = []
    for key, work in zip(keys, works, strict=True):
        result = results.get(key)
        if result is None:
            status = "no_reference"
        elif result.incomplete:
            status = str(result.incomplete_reason)
        elif result.exists and result.retraction in _TAKEN_BACK:
            # Crossref answered only now: the work is not cited.
            status = result.retraction.value
        else:
            status = "exists" if result.exists else " ".join(r.value for r in result.reasons)
        found.append(Citable(work, key, entries[key], status))
    return tuple(found)


def in_bibliography(
    search: LiteratureSearch, works: Sequence[Citable], review: Review | None
) -> tuple[Citable, ...]:
    """The works `literature.md` cites by key: those of the review, and the nearest."""
    named = {str(work.source_id) for work, _ in nearest(search)}
    if review is not None:
        passages = _passages(w.work for w in works)
        cited = [p for s in review.statements for p in s.passages]
        cited += [p for g in review.gaps for p in g.passages]
        named |= {passages[p][0].source_id for p in cited}
    return tuple(w for w in works if w.exists and w.work.source_id in named)


def render_bibliography(works: Sequence[Citable]) -> str:
    """`references.bib`: the entries of the works given."""
    header = "% Written by utux. Every reference here passed the citation existence check.\n"
    return "\n".join([header, *(w.entry for w in works if w.entry is not None)])


# What the searches showed, in words --------------------------------------------------------


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _joined(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


_FAILURE_TEXT = {
    "literature_unavailable": "service not reached or its server failed",
    "rate_limited": "rate limit",
    "invalid_response": "answer not usable",
}
"""Why a search failed, in words; another reason is shown as its code."""


def _failed_text(failed: Sequence[SearchRun]) -> str:
    """The failed searches by source and reason, as `arXiv 2 (rate limit; ...)`."""
    parts = []
    for name in dict.fromkeys(s.source for s in failed):
        reasons = Counter(str(s.reason) for s in failed if s.source == name)
        words = [
            _FAILURE_TEXT.get(reason, reason) + (f", {number} times" if number > 1 else "")
            for reason, number in reasons.items()
        ]
        parts.append(f"{_SHOWN.get(name, name)} {reasons.total()} ({'; '.join(words)})")
    return ", ".join(parts)


def _incomplete_text(search: LiteratureSearch) -> str:
    failed = [s for s in search.searches if s.outcome == "failed"]
    unread = sum(w.not_read_reason is NotRead.FETCH_FAILED for w in search.works)
    parts = []
    if failed:
        parts.append(
            f"{len(failed)} of {len(search.searches)} searches failed: {_failed_text(failed)}"
        )
    if unread:
        parts.append(f"{_count(unread, 'work')} found could not be fetched")
    return " and ".join(parts)


def _titled(work: FoundWork) -> str:
    """A work by title and identifier, on one line and without control characters."""
    title = " ".join((work.title or "untitled").split())
    title = "".join(c for c in title if c.isprintable())
    return f"{title} ({work.source_id or work.identifiers[0]})"


def _doubts(search: LiteratureSearch) -> str:
    """The works that may be close although the score does not say so, or an empty text."""
    text = ""
    possible = [_titled(w) for w in search.works if w.judgement and w.judgement.possibly_close]
    if possible:
        said = search.verdict is Verdict.POSSIBLE_CLOSE
        label = "Possibly close" if said else "Possible close match, not settled by the abstract"
        text += f" {label}: {'; '.join(possible)}."
    unread = [_titled(w) for w in search.works if w.may_be_close]
    if unread:
        text += f" Not read, but may be close by title: {'; '.join(unread)}."
    return text


def novelty_text(search: LiteratureSearch) -> str:
    """The result in words: the score with its meaning, and what it rests on.

    It never says that an idea is novel, and never gives the number alone. It
    names the works that may be close and that the score does not settle.
    """
    if search.verdict is Verdict.NO_SEARCH:
        return (
            "There is no novelty score: no search was made, because the data policy local_only "
            "refuses searches on external sources. Whether close work exists is not known."
        )
    read = sum(w.source_id is not None for w in search.works)
    gone = sum(w.not_read_reason in LEFT_OUT for w in search.works)
    unread = len(search.works) - read - gone
    names = _joined([_SHOWN.get(n, n) for n in dict.fromkeys(s.source for s in search.searches)])
    dates = sorted({s.searched_at[:10] for s in search.searches})
    on = dates[0] if len(dates) == 1 else f"{dates[0]} to {dates[-1]}"
    queries = _count(len({s.query for s in search.searches}), "query").replace("querys", "queries")
    basis = (
        f"{_count(read, 'work')} {'was' if read == 1 else 'were'} read and judged from their "
        "abstracts, not their full text"
    )
    unsettled = sum(
        w.judgement.question is Match.NOT_STATED and w.judgement.approach is Match.NOT_STATED
        for w in search.works
        if w.judgement is not None
    )
    if unsettled:
        basis += f"; for {unsettled} of them the abstract settles neither question nor approach"
    if unread:
        basis += f"; {unread} more {'was' if unread == 1 else 'were'} found but not read"
    if gone:
        basis += (
            f"; {gone} retracted {'work' if gone == 1 else 'works'} or retraction "
            f"{'notice was' if gone == 1 else 'notices were'} left out"
        )
    where = f"in {names} on {on}, with {queries}"
    if search.verdict is Verdict.INCOMPLETE:
        return (
            f"There is no novelty score: the search is incomplete. {_incomplete_text(search)}. "
            f"So finding no close match shows nothing. Searched {where}. {basis}."
            f"{_doubts(search)}"
        )
    if search.verdict is Verdict.TOO_FEW_READ:
        return (
            f"There is no novelty score: too few works read to judge (at least {MIN_WORKS_READ} "
            f"are needed). Searched {where}. {basis}.{_doubts(search)}"
        )
    meaning = {
        Verdict.CLOSE_SAME_DATA: (
            "a work read shares both the idea's question and its approach, on the same data, so "
            "the idea is not novel"
        ),
        Verdict.CLOSE_OTHER_DATA: (
            "a work read shares both the idea's question and its approach, on different data: "
            "the idea is a known question and approach applied to other data"
        ),
        Verdict.CLOSE_DATA_NOT_STATED: (
            "a work read shares both the idea's question and its approach: the idea is a known "
            "question and approach, and whether the data is the same is not stated"
        ),
        Verdict.POSSIBLE_CLOSE: (
            "possible close match, not settled by the abstract: a work read shares the idea's "
            "question or its approach, and its abstract does not say whether it shares the other"
        ),
        Verdict.PARTLY_SHARED: (
            "the nearest works read share the idea's question or its approach, and none shares both"
        ),
        Verdict.NO_MATCH: "no work read is shown to share the idea's question or its approach",
    }[search.verdict]
    text = f"Novelty score {search.score} of 2: {meaning}."
    if search.verdict in CLOSE_MATCHES:
        text += f" Found {where}."
        if is_incomplete(search.searches, search.works):
            text += f" The search is also incomplete: {_incomplete_text(search)}."
    elif search.verdict is Verdict.POSSIBLE_CLOSE:
        text += f" Searched {where}."
    else:
        text += f" No close match was found {where}."
    return f"{text} {basis}.{_doubts(search)}"


def nearest(search: LiteratureSearch) -> tuple[tuple[FoundWork, Judgement], ...]:
    """The works that share the question or the approach, the closest first."""
    sharing = [
        (w, w.judgement)
        for w in search.works
        if w.judgement is not None and Match.SAME in (w.judgement.question, w.judgement.approach)
    ]
    return tuple(sorted(sharing, key=lambda pair: (not pair[1].close, not pair[1].possibly_close)))


def match_reason(search: LiteratureSearch) -> str:
    """Why an idea has a close match, with the passages that show it."""
    lines = [novelty_text(search)]
    for work, judged in nearest(search):
        if judged.question_quote is None or judged.approach_quote is None:
            continue
        data = judged.data.value.replace("_", " ")
        stated = "" if judged.data_quote is None else f' ("{judged.data_quote.quote}")'
        lines.append(
            f'- {work.title} ({work.source_id}). Question: "{judged.question_quote.quote}" '
            f'({judged.question_quote.passage_id}). Approach: "{judged.approach_quote.quote}" '
            f"({judged.approach_quote.passage_id}). Data: {data}{stated}."
        )
    return "\n".join(lines)


def answers_text(path: str) -> str:
    """What each answer to an idea finding does (maintainer, 2026-12-29)."""
    return (
        f"approve keeps {path} as it is and continues, with this finding stated in literature.md. "
        "reject, with feedback, goes back to stage 1, which proposes ideas from your files, this "
        f"finding and your feedback. edit takes {path} as you changed it: save your change first, "
        "and the changed idea is checked and searched again."
    )


# literature.md -----------------------------------------------------------------------------


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def _table(header: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header)]
    lines += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return "\n".join(lines) + "\n"


def render_literature(
    search: LiteratureSearch, works: Sequence[Citable], review: Review | None
) -> str:
    """Write `literature.md` from the search, the checked references and the review.

    Statements are list items with their citations, which the support check
    reads (`utux.verification.document`); everything else that names a work
    is in a table, which it does not read.
    """
    by_source = {w.work.source_id: w for w in works}
    listed = {w.key for w in in_bibliography(search, works, review)}
    parts = [
        "# Literature review\n",
        f"The idea: `{search.idea_path}`, version {search.idea_artifact}.\n",
        "## Novelty\n",
        novelty_text(search) + "\n",
    ]
    if search.feasibility is not None:
        found = search.feasibility
        parts += [
            "## Feasibility of the hypothesis\n",
            f"{'Feasible' if found.feasible else 'Not feasible'}: {found.reason}\n",
            f"Data: {found.data.replace('_', ' ')}. {found.data_reason}\n",
        ]
        if found.supported_claim is not None:
            parts.append(f"Limit of the conclusions: {found.supported_claim}\n")
    near = nearest(search)
    if near:
        rows = []
        for work, judged in near:
            held = by_source.get(str(work.source_id))
            name = f"{work.title} ({work.source_id})"
            if held is not None and held.key in listed:
                name += f" @{held.key}"
            shown = [
                ("no" if match is Match.DIFFERENT else "not stated")
                if q is None
                else f'"{q.quote}" ({q.passage_id})'
                for match, q in (
                    (judged.question, judged.question_quote),
                    (judged.approach, judged.approach_quote),
                )
            ]
            data = judged.data.value.replace("_", " ")
            if judged.data_quote is not None:
                data += f': "{judged.data_quote.quote}" ({judged.data_quote.passage_id})'
            rows.append([name, *shown, data])
        parts += [
            "## Nearest works\n",
            _table(["Work", "Same question", "Same approach", "Same data"], rows),
        ]
    if review is not None:
        passages = _passages(w.work for w in works)
        keys = {w.work.name: w.key for w in works}

        def cite(names: Sequence[str]) -> str:
            cited = [
                f"@{keys[passages[n][0].name]}, {passages[n][1].passage_id}"
                for n in dict.fromkeys(names)
            ]
            return f"[{'; '.join(cited)}]"

        parts += [
            "## What the works say\n",
            "".join(f"- {s.text} {cite(s.passages)}\n" for s in review.statements),
        ]
        if review.gaps:
            parts += [
                "## Gaps in the works read\n",
                _table(
                    ["Topic", "Covered by", "Left open by the works read"],
                    ([g.topic, cite(g.passages), g.open] for g in review.gaps),
                ),
            ]
    elif search.works:
        parts += [
            "## What the works say\n",
            "Nothing is stated: no work read has a reference that passed its existence check.\n",
        ]
    if search.searches:
        parts += [
            "## Searches\n",
            _table(
                ["Query", "Source", "Asked at", "Outcome", "Works"],
                (
                    [
                        s.query,
                        _SHOWN.get(s.source, s.source),
                        s.searched_at,
                        s.outcome if s.reason is None else f"{s.outcome}: {s.reason}",
                        str(s.results),
                    ]
                    for s in search.searches
                ),
            ),
        ]
    if search.works:
        rows = []
        for work in search.works:
            held = by_source.get(str(work.source_id))
            read = "read" if work.not_read_reason is None else f"not read: {work.not_read_reason}"
            read += concerns_text(work.concerns)
            reference = "not checked" if held is None else held.status
            if held is not None and held.key in listed:
                reference = f"in references.bib as {held.key}"
            title = work.title or "no title"
            rows.append([title, str(work.year or ""), work.identifiers[0], read, reference])
        parts += [
            "## Works found\n",
            _table(["Title", "Year", "Identifier", "Abstract", "Reference"], rows),
        ]
    return "\n".join(parts)
