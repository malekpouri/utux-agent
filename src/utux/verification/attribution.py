"""Which model, dataset, split and measure a sentence gives each number to (M3-10).

A sentence can hold the right numbers for the wrong models. So when the
records in scope are of two or more models, each marked number must be tied
to its own model by a fixed pattern, whether the sentence names two models,
one or none (maintainer, 2026-12-30). A dataset or a split must be tied where
the sentence names two or more. Code decides three things, and never guesses:

- a pattern ties the number to its record's own name: nothing is found;
- a pattern ties it to another: `context_mismatch`;
- no pattern matches, or two disagree: the kind's `..._not_attributed`,
  and the claim stays `unverified`.

The rules, each on closed lists of words (`docs/numeric-traceability.md`):

- **Models.** "N for M", "N by M", "N (M)", "M (N)", "M: N", "M reached N"
  and a second "and M N", "the accuracy of M was N", and "respectively".
  "A minus B" is one name, a third beside A and B. A table row that names one
  model gives it every number of the row. The last word of a name, such as
  "tree", stands for it when no other model's name has that word.
- **Counts of folds won.** Always tied to a side: "M won N", "M was more
  accurate in N", "higher accuracy for M was N", "tied in N".
- **Datasets and splits.** "N on D", "On D, ... N" and "respectively".
- **Means and spreads.** A standard deviation is one only where the text
  calls it so, and a mean is never called one.
- **Comparisons.** "more than", "highest", "won" and the like need a relation
  that code computed from the records, in the same direction.
- **Negation.** A number in a negated sentence is not verified.
- **Sentences that code wrote** from the records pass as a whole.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from utux.schemas.claim_ledger import ClaimRelation, RelationKind
from utux.schemas.result_record import ResultRecord

Undecided = Literal[
    "model_not_attributed",
    "dataset_not_attributed",
    "split_not_attributed",
    "measure_not_attributed",
    "comparison_not_checked",
    "negated_number",
]
Kind = Literal["model", "dataset", "split", "measure"]
Split = tuple[str, int | None]

_UNDECIDED: Mapping[Kind, Undecided] = {
    "model": "model_not_attributed",
    "dataset": "dataset_not_attributed",
    "split": "split_not_attributed",
    "measure": "measure_not_attributed",
}


@dataclass(frozen=True)
class Marked:
    """A number of the sentence: its span, its marker included, and its record."""

    start: int
    end: int
    record: ResultRecord


@dataclass(frozen=True)
class Attribution:
    """What is wrong with one number's place in its sentence.

    `code` is `context_mismatch`, with the names expected and found, or the
    reason why code cannot decide.
    """

    code: Literal["context_mismatch"] | Undecided
    kind: Kind | None = None
    expected: str | None = None
    found: str | None = None


# Words -------------------------------------------------------------------------------------

_VERBS = r"(?:reached|achieved|had|scored|obtained|attained|got|yielded|gave|showed|recorded|was)"
_SPREAD_WORDS = r"(?:standard deviations?|standard errors?|std|sd|sds|stdev)"
_CENTRE_WORDS = r"(?:mean|means|average|averages)"
_QUANTITY = (
    r"(?:accuracy|accuracies|auc|auroc|auprc|f1|r2|r²|score|scores|precision|recall|sensitivity|"
    r"specificity|rmse|mse|mae|log loss|perplexity|bleu|error|difference)"
)
_MEASURE = (
    rf"(?:(?:an?|the|its|of|at|nested|balanced|macro|roc|S\d+|{_CENTRE_WORDS}|{_SPREAD_WORDS}|"
    rf"{_QUANTITY}) )*"
)
"""The words that may stand between a model's verb and its number."""
_AMONG = (
    r"(?:(?:an?|the|its|their|of|in|for|by|over|on|across|was|were|is|are|and|outer|folds?|"
    rf"nested|balanced|with|M\d+|D\d+|S\d+|N\d+|\(|\)|,|{_CENTRE_WORDS}|{_QUANTITY}) )*?"
)
"""The words that may stand between the name of a measure and a number of it."""
_ALIAS_BEFORE = frozenset(
    {
        "the", "a", "an", "by", "for", "of", "and", "or", "while", "whereas", "but", "that",
        "than", "with", "unlike", "both", "between", "minus", "compared",
    }
)  # fmt: skip
_ALIAS_AFTER = frozenset(
    {
        "and", "or", "but", "while", "whereas", "minus", "model", "classifier", "on", "in",
        "with", "for", "across", "over", "at", "by", "than", "reached", "achieved", "had",
        "scored", "obtained", "attained", "got", "yielded", "gave", "showed", "recorded",
        "was", "is", "won", "tied", "respectively",
    }
)  # fmt: skip
"""The words beside a short name; any other, as in "tree ensemble", makes another name of it."""
_NO_ALIAS = frozenset(
    {
        "model", "classifier", "regressor", "estimator", "baseline", "method", "learner",
        "algorithm", "mean", "average", "accuracy", "score", "error", "difference", "data",
        "dataset", "test", "train", "training", "validation",
    }
)  # fmt: skip
_START = r"(?:(?<=^ )|(?<=[,;:.] )|(?<= while )|(?<= whereas )|(?<= but )|(?<=(?<!.M\d )and ))"
"""Where a subject may begin: a clause's start, and not the second name of "A and B"."""

_COMPARISON = re.compile(
    r"(?<!\w)(?:than|more|most|less|least|fewer|higher|highest|lower|lowest|greater|greatest|"
    r"smaller|smallest|larger|largest|better|best|worse|worst|superior|inferior|win|wins|won|"
    r"winner|lose|loses|lost|outperform\w*|beats?|beaten|exceed\w*|surpass\w*|"
    r"behind|ahead|equall?ed|match(?:es|ed)(?! (?:\w+ )?folds?(?!\w)))(?!\w)"
)
_NEGATION = re.compile(
    r"(?<!\w)(?:not|no|never|neither|nor|none|cannot|without|unable|fail|fails|failed|failing|"
    r"hardly|barely|scarcely|false|untrue|incorrect|rather than|instead of|\w+n['\u2019]t)(?!\w)"
)
_UP = r"(?:more|higher|greater|larger)"
_DOWN = r"(?:less|lower|smaller)"
_SPREAD_METRIC = re.compile(
    r"(?<!\w)(?:std|sd|stdev|se|sem|var|variance|standard deviation|standard error)(?!\w)"
)
_WON = re.compile(r"folds? won (?:by )?(.+)")
_TIED = re.compile(r"(?:folds? tied|tied folds?|tied|ties)")


def compares(text: str) -> bool:
    """Whether a text holds a word of comparison, such as `higher` or `outperforms`."""
    return _COMPARISON.search(text.lower()) is not None


def norm(text: str) -> str:
    """Lower case, with runs of spaces, `_` and `-` as one space."""
    return re.sub(r"[\s_\-]+", " ", text.lower()).strip()


def is_spread(metric: str) -> bool:
    """Whether a metric's name is of a spread, such as `accuracy_std`."""
    return _SPREAD_METRIC.search(norm(metric)) is not None


def model_count(records: Iterable[ResultRecord]) -> int:
    """How many models the records are of; "A minus B" is of two."""
    names = {norm(r.model) for r in records if r.model is not None}
    return len({part for name in names for part in name.split(" minus ")})


def counts_folds(record: ResultRecord) -> bool:
    """Whether a record counts the folds a side won, or the ties."""
    name = norm(record.metric)
    return _WON.fullmatch(name) is not None or _TIED.fullmatch(name) is not None


def _side(record: ResultRecord) -> str:
    won = _WON.fullmatch(norm(record.metric))
    return "tied" if won is None else won.group(1)


# The sentence as tokens --------------------------------------------------------------------


@dataclass
class _Names:
    """The names of one kind, as tokens of one letter and a number."""

    letter: str
    known: list[str] = field(default_factory=list)

    def token(self, name: str) -> str:
        if name not in self.known:
            self.known.append(name)
        return f"{self.letter}{self.known.index(name)}"

    def named(self, tokens: str) -> list[str]:
        """The distinct names the text holds, in order."""
        found = dict.fromkeys(re.findall(rf"(?<!\w){self.letter}(\d+)(?!\w)", tokens))
        return [self.known[int(n)] for n in found]


def _replace(text: str, name: str, token: str) -> str:
    return re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", token, text)


class _Sentence:
    """A sentence with its numbers, models, datasets and splits as tokens."""

    def __init__(
        self,
        text: str,
        numbers: Sequence[Marked],
        records: Sequence[ResultRecord],
        splits: Sequence[tuple[str, str]],
        folds: Mapping[str, int],
    ) -> None:
        self.models, self.datasets, self.splits = _Names("M"), _Names("D"), _Names("S")
        pieces, at = [], 0
        for index, number in enumerate(numbers):
            # A private-use letter keeps the numbers apart from the text's own words.
            pieces += [text[at : number.start], f" \ue000{index}\ue001 "]
            at = number.end
        tokens = norm("".join([*pieces, text[at:]]))
        for pattern, kind in splits:

            def split_token(found: re.Match[str], kind: str = kind) -> str:
                count = found.group(1) if found.groups() else None
                number = None if count is None else folds.get(count) or int(count)
                return f" {self.splits.token(f'{kind}{number or ""}')} "

            tokens = re.sub(pattern, split_token, tokens)
        tokens = " ".join(tokens.split())
        # "5-fold cross-validation" is one split, and so is "cross-validation" beside it.
        if "cv" in self.splits.known:
            counted = [s for s in self.splits.named(tokens) if re.fullmatch(r"cv\d+", s)]
            if len(counted) == 1:
                tokens = _replace(tokens, self.splits.token("cv"), self.splits.token(counted[0]))
        tokens = re.sub(r"(S\d+)(?: \1(?!\d))+", r"\1", tokens)
        models = {norm(r.model) for r in records if r.model is not None}
        models |= {part for m in models if " minus " in m for part in m.split(" minus ")}
        named = [(m, self.models) for m in models]
        named += [(norm(r.dataset), self.datasets) for r in records]
        for name, names in sorted(_once(named), key=lambda n: (-len(n[0]), n[0])):
            tokens = _replace(tokens, name, names.token(name))
        tokens = re.sub(r"([,;:.()\u00b1!?|])", r" \1 ", tokens)
        tokens = f" {' '.join(tokens.split())} "
        self.in_full = frozenset(self.models.named(tokens))
        for short, name in _short_names(models).items():
            tokens = _replace_short(tokens, short, self.models.token(name))
        tokens = re.sub(r"(?<= )(?:the|an?) (?=[MDS]\d)", "", tokens)
        tokens = re.sub(r"(M\d+) (?:model|classifier)(?= )", r"\1", tokens)
        tokens = re.sub(r"(D\d+) (?:dataset|data set|data|table)(?= )", r"\1", tokens)
        tokens = re.sub(r"(?<= )(?:dataset|data set) (D\d+)", r"\1", tokens)
        self.tokens = re.sub(
            r"M(\d+) minus M(\d+)",
            lambda m: self.models.token(
                f"{self.models.known[int(m[1])]} minus {self.models.known[int(m[2])]}"
            ),
            tokens,
        )
        self.tokens = re.sub("\ue000(\\d+)\ue001", r"N\1", self.tokens)


def _short_names(models: Iterable[str]) -> dict[str, str]:
    """The last word of each model's name that no other model's name has, with that name."""
    single = [m for m in sorted(models) if " minus " not in m]
    found = {}
    for name in single:
        *rest, last = name.split()
        shared = any(last in other.split() for other in single if other != name)
        if rest and not shared and last.isalpha() and len(last) > 2 and last not in _NO_ALIAS:
            found[last] = name
    return found


def _replace_short(tokens: str, short: str, token: str) -> str:
    """Put a model's token for its short name, where the words beside it allow that."""
    words = tokens.split()
    given = [
        token
        if word == short
        and (n == 0 or words[n - 1] in _ALIAS_BEFORE or not words[n - 1][-1].isalnum())
        and (n + 1 == len(words) or words[n + 1] in _ALIAS_AFTER or not words[n + 1][0].isalnum())
        else word
        for n, word in enumerate(words)
    ]
    return f" {' '.join(given)} "


def _once(names: Iterable[tuple[str, _Names]]) -> list[tuple[str, _Names]]:
    """The names once each; `_Names` is not hashable."""
    found: dict[tuple[str, str], tuple[str, _Names]] = {}
    for name, names_of_kind in names:
        found[(name, names_of_kind.letter)] = (name, names_of_kind)
    return list(found.values())


# Ties --------------------------------------------------------------------------------------

Ties = dict[int, set[str]]


def _listed(tokens: str, letter: str) -> list[list[int]]:
    """The lists of one kind of token: "N0 and N1", "M0 , M1 and M2"."""
    found = re.findall(rf"(?<!\w){letter}\d+(?: (?:, and|,|and) {letter}\d+)+(?!\w)", tokens)
    return [[int(n) for n in re.findall(rf"{letter}(\d+)", item)] for item in found]


def _respectively(tokens: str, names: _Names, ties: Ties) -> None:
    """Tie two lists of equal length in their order, where the text says "respectively"."""
    if tokens.count(" respectively ") != 1:
        return
    before = tokens.split(" respectively ")[0]
    # Only the clause of the word: an earlier part of the sentence has its own ties.
    numbers = _listed(before, "N")
    if len(numbers) != 1:
        return
    order = numbers[0]
    lists = _listed(before, names.letter)
    if len(lists) == 1 and len(set(lists[0])) == len(order) == len(lists[0]):
        for number, name in zip(order, lists[0], strict=True):
            ties[number].add(names.known[name])
    elif not lists:
        # The order in which the sentence tied the numbers before the list.
        earlier = [n for n in sorted(ties) if n < order[0]]
        known = [next(iter(ties[n])) for n in earlier if len(ties[n]) == 1]
        if len(known) == len(earlier) == len(set(known)) == len(order):
            for number, one in zip(order, known, strict=True):
                ties[number].add(one)


def _model_ties(sentence: _Sentence, count: int) -> Ties:
    tokens, known = sentence.tokens, sentence.models.known
    ties: Ties = {n: set() for n in range(count)}

    def tie(pattern: str) -> None:
        for m in re.finditer(pattern, tokens):
            ties[int(m["n"])].add(known[int(m["m"])])

    alone = r"(?! (?:and|or|,|, and) M\d)"
    tie(rf"(?<!\w)N(?P<n>\d+) (?:for|by) M(?P<m>\d+)(?!\d){alone}")
    tie(r"(?<!\w)N(?P<n>\d+) \( M(?P<m>\d+) \)")
    tie(rf"(?<!\w)M(?P<m>\d+) \( {_MEASURE}N(?P<n>\d+) \)")
    tie(rf"{_START}M(?P<m>\d+) : N(?P<n>\d+)(?!\d)")
    tie(rf"{_START}M(?P<m>\d+) {_VERBS} {_MEASURE}N(?P<n>\d+)(?!\d)")
    tie(
        rf"(?<!\w)(?:{_QUANTITY}|{_CENTRE_WORDS}|{_SPREAD_WORDS}) (?:of|for) M(?P<m>\d+) "
        r"(?:was|is|reached) N(?P<n>\d+)(?!\d)"
    )
    tie(rf"{_START}for M(?P<m>\d+) , {_MEASURE}(?:was|is) N(?P<n>\d+)(?!\d)")
    tie(r"(?<!\w)difference \( M(?P<m>\d+) \) (?:was|is) N(?P<n>\d+)(?!\d)")
    # "M0 reached N0 and M1 N1": the verb is left out the second time.
    if re.search(rf"{_START}M\d+ {_VERBS} {_MEASURE}N\d+", tokens):
        tie(r"(?<= and )M(?P<m>\d+) N(?P<n>\d+)(?!\d)")
    _respectively(tokens, sentence.models, ties)
    # One spread that follows a number at once is of the same model. Several, as in
    # "with standard deviations of N and N, respectively", are a list.
    for m in re.finditer(
        r"(?<!\w)N(\d+) (?:for M\d+ |by M\d+ |\( M\d+ \) )?(?:\u00b1|(?:, )?(?:with|and) "
        r"(?:(?:an?|the|its) )?(?:standard deviation|standard error|std|sd|stdev) (?:of|was)) "
        r"N(\d+)"
        r"(?!\d)(?! and N\d)",
        tokens,
    ):
        ties[int(m[2])] |= ties[int(m[1])]
    named = sentence.models.named(tokens)
    if tokens.startswith(" | ") and len(named) == 1:
        # The row of a table that names one model.
        ties = {n: {named[0]} for n in ties}
    return ties


_FOLD_FORMS = (
    rf"{_START}M(?P<m>\d+) won (?:in )?N(?P<n>\d+)(?!\d)",
    rf"{_START}M(?P<m>\d+) was more accurate in N(?P<n>\d+)(?!\d)",
    rf"{_START}M(?P<m>\d+) had (?:the )?higher {_QUANTITY} in N(?P<n>\d+)(?!\d)",
    rf"(?<!\w)higher {_QUANTITY} for M(?P<m>\d+) was N(?P<n>\d+)(?!\d)",
    r"(?<!\w)N(?P<n>\d+) (?:was|were) won by M(?P<m>\d+)(?!\d)",
)
_TIE_FORM = rf"(?<!\w)tied (?:{_QUANTITY} )?(?:in |was |were )?N(?P<n>\d+)(?!\d)"


def _side_ties(sentence: _Sentence, numbers: Sequence[Marked]) -> tuple[Ties, str]:
    """The side each count of folds is given to, and the text without what said so."""
    tokens, known = sentence.tokens, sentence.models.known
    ties: Ties = {n: set() for n in range(len(numbers))}
    used: list[tuple[int, int]] = []
    for pattern in (*_FOLD_FORMS, _TIE_FORM):
        for m in re.finditer(pattern, tokens):
            number = int(m["n"])
            if counts_folds(numbers[number].record):
                ties[number].add("tied" if pattern == _TIE_FORM else known[int(m["m"])])
                used.append(m.span())
    left = list(tokens)
    for start, end in used:
        left[start:end] = " " * (end - start)
    return ties, "".join(left)


def _place_ties(sentence: _Sentence, names: _Names, count: int) -> Ties:
    """The dataset or split each number is given to."""
    tokens, x = sentence.tokens, names.letter
    ties: Ties = {n: set() for n in range(count)}
    alone = rf"(?! (?:and|or|,|, and) {x}\d)"
    for m in re.finditer(
        rf"(?<!\w)N(\d+) (?:for M\d+ )?(?:on|for|in) {x}(\d+)(?!\d){alone}", tokens
    ):
        ties[int(m[1])].add(names.known[int(m[2])])
    # "On D, ... N": up to the next place of the same kind.
    places = list(re.finditer(rf"(?<!\w){x}(\d+)(?!\w)", tokens))
    for place, after in zip(places, [*places[1:], None][: len(places)], strict=True):
        if not re.search(rf"{_START}(?:on|in) $", tokens[: place.start()]):
            continue
        end = len(tokens) if after is None else after.start()
        for n in re.findall(r"(?<!\w)N(\d+)(?!\w)", tokens[place.end() : end]):
            ties[int(n)].add(names.known[int(place[1])])
    _respectively(tokens, names, ties)
    return ties


def _measures(tokens: str, count: int) -> dict[int, str | None]:
    """What the text calls each number: `spread`, `mean`, `plain`, or None if unclear.

    `plain` is a number that no word calls a mean or a spread, before any
    word of a spread.
    """
    text = re.sub(rf"(?<!\w){_SPREAD_WORDS}(?!\w)", "SPREAD", tokens)
    # "the standard deviation of the mean difference" is a spread.
    text = re.sub(rf"SPREAD (of|in) (the )?{_CENTRE_WORDS}(?= )", r"SPREAD \1", text)
    text = re.sub(rf"(?<!\w){_CENTRE_WORDS}(?!\w)", "MEAN", text)
    pair = re.search(r"(SPREAD|MEAN) and (?:the )?(SPREAD|MEAN)(?= )", text)
    found: dict[int, str | None] = {}
    names = {"SPREAD": "spread", "MEAN": "mean"}
    if pair is not None:
        lists = _listed(text.split(" respectively ")[0], "N")
        told = text.count(" respectively ") == 1 and len(lists) == 1 and len(lists[0]) == 2
        first, second = lists[0] if told else (-1, -1)
        given = {first: names[pair[1]], second: names[pair[2]]}
        return {n: given.get(n) for n in range(count)}
    for number in range(count):
        here = re.search(rf"(?<!\w)N{number}(?!\d)", text)
        assert here is not None
        before = text[: here.start()]
        if before.endswith("\u00b1 "):
            found[number] = "spread"
            continue
        close = re.search(rf"(?<!\w)(SPREAD|MEAN) {_AMONG}$", before)
        nearest = re.findall(r"(?<!\w)(SPREAD|MEAN)(?!\w)", before)
        if close is not None and nearest[-1] == _nearest(close[0]):
            found[number] = names[nearest[-1]]
        else:
            found[number] = None if "SPREAD" in before else "plain"
    return found


def _nearest(text: str) -> str:
    return str(re.findall(r"SPREAD|MEAN", text)[-1])


# Comparisons -------------------------------------------------------------------------------


def _backed(
    left: str,
    sentence: _Sentence,
    numbers: Sequence[Marked],
    records: Sequence[ResultRecord],
    relations: Iterable[ClaimRelation],
) -> bool:
    """Whether the sentence's one comparison is a relation code computed, in its direction."""
    if len(re.findall(r"(?<!\w)M\d+(?!\w)", left)) != 2 or len(_COMPARISON.findall(left)) != 2:
        return False
    between = rf"(?:(?:accurate|N\d+|,|an?|the|S\d+|{_CENTRE_WORDS}|{_QUANTITY}) )*"
    m = re.search(
        rf"{_START}M(?P<a>\d+) (?:{_VERBS} )?{between}(?:(?P<up>{_UP})|{_DOWN}) "
        rf"(?P<of>{between})than (?:(?:that|the {_QUANTITY}) of )?M(?P<b>\d+)(?!\d)",
        left,
    )
    if m is None:
        return False
    one, two = (sentence.models.known[int(m[g])] for g in ("a", "b"))
    if m["up"] is None:
        one, two = two, one
    by_id = {r.id: r for r in records}
    marked = {n.record.id for n in numbers}
    quantities = set(re.findall(rf"(?<!\w){_QUANTITY}(?!\w)", m["of"]))
    quantities |= {"accuracy"} if " accurate " in f" {m['of']} " else set()
    for relation in relations:
        if relation.kind is not RelationKind.GREATER or not marked & set(relation.records):
            continue
        high, low = (by_id[i] for i in relation.records)
        same = (norm(high.model or ""), norm(low.model or "")) == (one, two)
        if same and all(q in norm(high.metric).split() for q in quantities):
            return True
    return False


# The check ---------------------------------------------------------------------------------


def _judged(
    kind: Kind, own: str, tied: set[str], shown: Mapping[str, str] | None = None
) -> Attribution | None:
    if tied == {own}:
        return None
    named = (shown or {}).get(own, own)
    if len(tied) == 1:
        (other,) = tied
        return Attribution("context_mismatch", kind, named, (shown or {}).get(other, other))
    return Attribution(_UNDECIDED[kind], kind, named)


def attribute(
    sentence: str,
    numbers: Sequence[Marked],
    records: Sequence[ResultRecord],
    relations: Mapping[str, ClaimRelation],
    *,
    splits: Sequence[tuple[str, str]],
    folds: Mapping[str, int],
    split_of: Mapping[str, Split | None],
    several_models: bool,
) -> list[list[Attribution]]:
    """What is wrong with each marked number's place in its sentence.

    Args:
        sentence: One sentence, table row or caption.
        numbers: Its marked numbers, in order.
        records: The project's records, whose names are looked for.
        relations: The sentences that code wrote from the records, with the
            relation each states.
        splits: The words of each split, as patterns.
        folds: The numbers written as words.
        split_of: Each record's split as the check reads it, by record id.
        several_models: Whether the records in scope are of two or more models.
    """
    found: list[list[Attribution]] = [[] for _ in numbers]
    if " ".join(sentence.split()).removeprefix("- ") in relations:
        return found
    read = _Sentence(sentence, numbers, records, splits, folds)
    tokens = read.tokens
    named = read.models.named(tokens)
    several = several_models or len(named) > 1
    # The one model named in full, for a number that nothing ties to another.
    only = (
        named[0]
        if len(named) == 1 and named[0] in read.in_full | {n for n in named if " minus " in n}
        else None
    )
    models = _model_ties(read, len(numbers))
    sides, left = _side_ties(read, numbers)
    datasets = _place_ties(read, read.datasets, len(numbers))
    places = _place_ties(read, read.splits, len(numbers))
    measures = _measures(tokens, len(numbers))
    negated = _NEGATION.search(tokens) is not None
    compared = _COMPARISON.search(left) is not None and not _backed(
        left, read, numbers, records, relations.values()
    )
    shown = {norm(r.model): r.model for r in records if r.model is not None}
    for index, number in enumerate(numbers):
        record, own = number.record, found[index]

        def add(problem: Attribution | None, own: list[Attribution] = own) -> None:
            if problem is not None:
                own.append(problem)

        if counts_folds(record):
            add(_judged("model", _side(record), sides[index]))
        else:
            tied = models[index]
            if record.model is None:
                if tied:
                    # Its record is of no model, so nothing says it is this one's.
                    add(Attribution("model_not_attributed", "model", found=min(tied)))
            elif only is not None and not tied and only != norm(record.model):
                add(_judged("model", norm(record.model), {only}, shown))
            elif several:
                add(_judged("model", norm(record.model), tied, shown))
            add(_measure_problem(record, measures[index]))
        if len(read.datasets.named(tokens)) > 1:
            add(_judged("dataset", norm(record.dataset), datasets[index]))
        own_split = split_of.get(record.id)
        if own_split is not None and len(read.splits.named(tokens)) > 1:
            kind, count = own_split
            fitting = {f"{kind}{count or ''}", kind} if count else {kind}
            tied = places[index]
            if not (len(tied) == 1 and tied <= fitting):
                add(_judged("split", f"{kind}{count or ''}", tied))
        if negated:
            add(Attribution("negated_number"))
        if compared:
            add(Attribution("comparison_not_checked"))
    return found


def _measure_problem(record: ResultRecord, called: str | None) -> Attribution | None:
    spread = is_spread(record.metric)
    if called == "spread":
        wrong = Attribution("context_mismatch", "measure", record.metric, "standard deviation")
        return None if spread else wrong
    if spread:
        if called == "mean":
            return Attribution("context_mismatch", "measure", record.metric, "mean")
        return Attribution("measure_not_attributed", "measure", record.metric)
    return (
        Attribution("measure_not_attributed", "measure", record.metric) if called is None else None
    )
