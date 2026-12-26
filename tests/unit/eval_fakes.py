"""Synthetic gold releases and a fake model provider for the scoring tests (M2-17).

Everything here is synthetic. The items are invented sentences about
"synthetic method A" on invented datasets; their ids are `G9100` and up,
their sources `synthetic:eval-...`, and their labels were chosen to exercise
the scoring, not by reading any source. They must never be used as
reference labels. No item of any real gold release is read or copied.

A spec's `kind` is one of the source kinds gold v0 holds (counted from the
release's metadata only, 2026-12-19): `abstract`, a SciFact-like abstract
checked as `abstract`, and `table`, a SciClaimEval-like table rendered as
text by `render_table` and checked as `full_text`, with every passage as
its evidence, as the importer gives it.

The provider answers each step of the protocol from a plan: for each claim,
the label S3 gives, the label S5 gives, and the label of the single-model
baseline. It recognises the step by the system prompt and the claim by its
text in the user message, and reports a fixed cost per call.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path

from utux.evalkit.public import render_table
from utux.interfaces.model_provider import FinishReason, ModelRequest, ModelResponse, Usage
from utux.schemas.claim_ledger import CheckedText
from utux.sources.passages import split_passages
from utux.workspace.hashing import hash_bytes

COST_PER_CALL = 0.001
"""The cost the fake provider reports for every call, in USD."""

SLOTS = {
    "population": ["dataset x"],
    "method": "method a",
    "comparator": None,
    "outcome": ["accuracy"],
    "direction": "none",
    "magnitude": [],
    "conditions": [],
    "certainty": "established",
    "study_type": "experimental",
    "causal": False,
}


@dataclass(frozen=True)
class Spec:
    """One synthetic item: its reference labels and what the fake models answer."""

    number: int
    split: str
    status: str
    agreement_label: str
    s3: str = "entails"
    s5: str = "entails"
    baseline: str = "entails"
    domain: str = "ml"
    with_span: bool = True
    s3_invalid: bool = False
    s4_invalid: bool = False
    kind: str = "abstract"

    @property
    def item_id(self) -> str:
        """The item's id, `G91NN`."""
        return f"G{9100 + self.number}"

    @property
    def claim(self) -> str:
        """The claim's text."""
        return f"Synthetic method A reached 81.0 percent accuracy on dataset {self.item_id}."

    @property
    def key_sentence(self) -> str:
        """The sentence of the source the answers quote: a row, for a table."""
        if self.kind == "table":
            return f"Method A | 81.0 | synthetic dataset {self.item_id}"
        return f"Method A reached 81.0 percent accuracy on synthetic dataset {self.item_id}."

    @property
    def source_text(self) -> str:
        """The synthetic abstract, or the synthetic table rendered as text."""
        if self.kind == "table":
            return render_table(
                {
                    "table_caption": f"Table 1: Synthetic results on dataset {self.item_id}.",
                    "table_column_names": ["Method", "Accuracy", "Dataset"],
                    "table_content_values": [
                        ["Method A", "81.0", f"synthetic dataset {self.item_id}"],
                        ["Method B", "70.2", f"synthetic dataset {self.item_id}"],
                    ],
                }
            )
        return (
            f"We study synthetic dataset {self.item_id}. {self.key_sentence} "
            "Further synthetic work is planned."
        )

    @property
    def checked_text(self) -> CheckedText:
        """Which text of the source is checked: a rendered table is full text."""
        return CheckedText.FULL_TEXT if self.kind == "table" else CheckedText.ABSTRACT

    @property
    def source_id(self) -> str:
        """The source's id."""
        if self.kind == "table":
            return f"synthetic:eval-table-{self.item_id.lower()}"
        return f"synthetic:eval-{self.item_id.lower()}"


DEV_SPECS = (
    Spec(0, "dev", "verified", "entails"),
    # A contradicted claim that every configuration marks verified: a critical miss.
    Spec(1, "dev", "contradicted", "contradicts"),
    Spec(2, "dev", "insufficient_evidence", "neutral", "neutral", "neutral", "neutral",
         domain="biomedicine", with_span=False),
    # S5 contradicts where S3 entails: insufficient evidence, for a human.
    Spec(3, "dev", "verified", "entails", "entails", "contradicts", "entails"),
)  # fmt: skip
TEST_SPECS = (
    Spec(4, "test", "verified", "entails"),
    Spec(5, "test", "contradicted", "contradicts", "contradicts", "contradicts", "contradicts"),
)
KIND_SPECS = (
    Spec(6, "dev", "verified", "entails", kind="abstract"),
    Spec(7, "dev", "verified", "entails", kind="table"),
)
"""One dev item for each source kind of gold v0."""


def passage_of(spec: Spec) -> tuple[str, tuple[int, int]]:
    """The id and offsets of the passage that holds the key sentence."""
    for passage in split_passages(spec.source_text, spec.checked_text):
        if spec.key_sentence in passage.text:
            return passage.passage_id, passage.offsets
    raise AssertionError("the key sentence is in no passage")


def _item(spec: Spec, gold_version: str) -> dict[str, object]:
    text_hash = hash_bytes(spec.source_text.encode("utf-8"))
    pid, offsets = passage_of(spec)
    spans = [{"passage_id": pid, "offsets": list(offsets)}] if spec.with_span else []
    if spec.kind == "table":
        # The dataset gives the whole table as evidence: every passage.
        spans = [
            {"passage_id": p.passage_id, "offsets": list(p.offsets)}
            for p in split_passages(spec.source_text, spec.checked_text)
        ]
    return {
        "schema_version": 1,
        "item_id": spec.item_id,
        "gold_version": gold_version,
        "split": spec.split,
        "domain": spec.domain,
        "origin": "public",
        "hard_case": None,
        "text_unit": spec.claim,
        "claims": [
            {
                "claim_id": f"{spec.item_id}-c1",
                "text": spec.claim,
                "span": [0, len(spec.claim)],
                "kind": None,
                "pairs": [
                    {
                        "pair_id": f"{spec.item_id}-c1-s1",
                        "source_id": spec.source_id,
                        "source_group": f"sg-synthetic-eval-{spec.number}",
                        "text_hash": text_hash,
                        "checked_text": spec.checked_text.value,
                        "extraction_quality": "clean",
                        "evidence_spans": spans,
                        "agreement_label": spec.agreement_label,
                        "scope_flags": [],
                        "raw": {},
                        "adjudicated": False,
                        "adjudication_reason": None,
                    }
                ],
                "status": spec.status,
                "expert_would_review": None,
                "raw": {},
                "adjudicated": False,
                "adjudication_reason": None,
                "ambiguous": False,
            }
        ],
        "annotation": None,
        "provenance": _provenance(spec),
    }


def _provenance(spec: Spec) -> dict[str, object]:
    if spec.kind != "table":
        return {
            "dataset": "scifact",
            "dataset_split": "train",
            "original_id": str(spec.number),
            "licence": "CC BY-NC 2.0",
            "text_redistributable": False,
            "evidence_modified": False,
            "not_scored": ["S4"],
        }
    return {
        "dataset": "sciclaimeval",
        "dataset_split": "dev",
        "original_id": f"synthetic-{spec.number}",
        "licence": "CC BY 4.0",
        "text_redistributable": True,
        "evidence_modified": False,
        "not_scored": ["S2", "S4"],
    }


def write_release(
    directory: Path, specs: Sequence[Spec] = DEV_SPECS + TEST_SPECS, gold_version: str = "0.1"
) -> tuple[Path, Path]:
    """Write a synthetic release and its sources; return the release file and sources dir."""
    directory.mkdir(parents=True, exist_ok=True)
    release = directory / "synthetic-release.jsonl"
    release.write_text(
        "".join(json.dumps(_item(spec, gold_version)) + "\n" for spec in specs), encoding="utf-8"
    )
    sources = directory / "sources"
    sources.mkdir(exist_ok=True)
    for spec in specs:
        digest = hash_bytes(spec.source_text.encode("utf-8")).removeprefix("sha256:")
        (sources / f"{digest}.txt").write_text(spec.source_text, encoding="utf-8")
    return release, sources


def _prompt(package: str, name: str) -> str:
    return files(package).joinpath(f"prompts/{name}.md").read_text("utf-8")


_STEPS = {
    "s2": ("utux.verification", "evidence-selection@2"),
    "s3": ("utux.verification", "semantic-agreement@2"),
    "s4": ("utux.verification", "scope-slots@3"),
    "s5": ("utux.verification", "independent-assessment@2"),
    "baseline": ("utux.evalkit", "baseline-single@1"),
}


@dataclass
class FakeProvider:
    """A model provider that answers each step from the specs' plan."""

    specs: Sequence[Spec]
    cost_usd: float | None = COST_PER_CALL
    requests: list[tuple[str, str]] = field(default_factory=list)

    @property
    def name(self) -> str:
        """The provider's name."""
        return "synthetic"

    @property
    def is_external(self) -> bool:
        """Reported as local, so that any data policy allows it."""
        return False

    def _step(self, system: str) -> str:
        for step, (package, name) in _STEPS.items():
            if system == _prompt(package, name):
                return step
        raise AssertionError("an unknown system prompt")

    def _answer(self, step: str, spec: Spec) -> object:
        pid, _ = passage_of(spec)
        quote = spec.key_sentence
        if step == "s2":
            return {
                "candidates": [{"source_id": spec.source_id, "passage_id": pid, "quote": quote}]
            }
        if step == "s3":
            sentence = "Not in the passage." if spec.s3_invalid else quote
            label = {"pair": "1", "label": spec.s3, "sentence": sentence, "rationale": "Synthetic."}
            return {"labels": [label]}
        if step == "s4":
            # An invalid answer leaves pair 1 without a template, twice: ScopeAssessmentError.
            evidence = [] if spec.s4_invalid else [{"pair": "1", **SLOTS}]
            return {"claim": SLOTS, "evidence": evidence}
        if step == "s5":
            entry = {"source_id": spec.source_id, "label": spec.s5, "passage_id": pid}
            return {"sources": [{**entry, "quote": quote}]}
        return {"label": spec.baseline, "sentence": quote, "rationale": "Synthetic."}

    def complete(self, request: ModelRequest) -> ModelResponse:
        """Answer the request as its step and claim call for."""
        system = request.messages[0].content
        user = request.messages[-1].content
        step = self._step(system)
        spec = next(s for s in self.specs if s.claim in user)
        self.requests.append((step, spec.item_id))
        return ModelResponse(
            model=request.model,
            content=json.dumps(self._answer(step, spec)),
            finish_reason=FinishReason.STOP,
            usage=Usage(tokens_in=10, tokens_out=10),
            cost_usd=self.cost_usd,
        )


def steps_by_item(provider: FakeProvider) -> Mapping[str, list[str]]:
    """The steps the provider answered, by item id, in order."""
    found: dict[str, list[str]] = {}
    for step, item_id in provider.requests:
        found.setdefault(item_id, []).append(step)
    return found
