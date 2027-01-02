"""Scripted services for the workflow tests: a scripted model and executor.

Everything here is synthetic. The model answers by role, from fixed replies;
the executor runs nothing and writes a fixed metrics file into the run's
output directory.
"""

import json
import re
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from utux.core.workflow import WorkflowServices
from utux.errors import ModelUnavailableError
from utux.executors.scripted import ScriptedExecutor, ScriptedRun
from utux.interfaces.model_provider import FinishReason, ModelRequest, ModelResponse, Usage
from utux.verification.claims import load_claim_prompt
from utux.verification.evidence import load_evidence_prompt
from utux.verification.independent import load_independent_prompt
from utux.verification.scope import load_scope_prompt
from utux.verification.semantic import load_agreement_prompt

REPO_ROOT = Path(__file__).resolve().parents[2]
PROMPTS = REPO_ROOT / "packs" / "generic" / "prompts"


def plan(title: str, metrics: Sequence[str] = ("r2",)) -> dict[str, object]:
    """A methodologist's plan of one step."""
    return {
        "steps": [
            {
                "title": title,
                "description": f"Synthetic step: {title.lower()}.",
                "success_criterion": "The synthetic metric is reported.",
                "metrics": list(metrics),
            }
        ]
    }


def rendered(title: str, metrics: Sequence[str] = ("r2",)) -> str:
    """The method.md that `plan(title, metrics)` gives, written out by hand."""
    lines = "".join(f"- metric: {m}\n" for m in metrics)
    return (
        "# Method\n\n"
        f"## Step 1: {title}\n\n"
        f"Synthetic step: {title.lower()}.\n\n"
        "Success criterion: The synthetic metric is reported.\n\n"
        f"{lines}"
    )


METHOD = plan("Fit a line")
METHOD_MD = rendered("Fit a line")
METHOD_AFTER_QUESTION_EDIT = plan("Fit a line, second version")
METHOD_AFTER_QUESTION_EDIT_MD = rendered("Fit a line, second version")
CODE = "print('synthetic experiment')\n"
CODE_AFTER_EDIT = "print('synthetic experiment, second version')\n"
QUESTION = "Synthetic question: does a line fit the synthetic data?\n"
IMAGE = "sha256:" + "a" * 64

METRICS = (
    json.dumps(
        {
            "schema_version": 1,
            "entries": [
                {
                    "metric": "r2",
                    "value": 0.97,
                    "unit": "score",
                    "dataset": "synthetic_line",
                    "model": "linear",
                    "split": "test",
                    "tolerance": 0.005,
                }
            ],
        },
        indent=2,
    )
    + "\n"
).encode("utf-8")


@dataclass(frozen=True)
class Raw:
    """A reply given as it is, for a role: for example one that is not JSON."""

    role: str
    text: str
    finish_reason: FinishReason = FinishReason.STOP


Reply = dict[str, object] | str | Raw

_ROLE = re.compile(r"^# Role: (\w+)")
_RECORD_ID = re.compile(r"\bR\d{4,}\b")


DONE = "A synthetic line was fitted to the training part and scored on the test part."

_SLOTS: dict[str, object] = {
    "population": [],
    "method": None,
    "comparator": None,
    "outcome": [],
    "direction": "none",
    "magnitude": [],
    "conditions": [],
    "certainty": "established",
    "study_type": "experimental",
    "causal": False,
}


class VerifierSteps:
    """Synthetic answers of S1 to S5: each unit is one claim, and each is supported.

    S1 invents the excerpt of a unit that holds one of the words `unreadable`.
    `scope_outages` is how many calls of S4 fail as an unavailable model. S4
    calls a claim that holds one of the words `broader` broader than what it
    is compared with. The steps asked are kept in `asked`, and the claims S4
    was given in `scoped`. S1 finds no claim in the texts `states_nothing`.
    With `reworded`, S1 words every claim another way.
    """

    def __init__(self) -> None:
        self.broader: tuple[str, ...] = ()
        self.invalid_scope = False
        self.states_nothing: tuple[str, ...] = ()
        self.unreadable: tuple[str, ...] = ()
        self.scope_outages = 0
        self.reworded = False
        self.scoped: list[str] = []
        self.asked: list[str] = []
        self._quote = ""

    def answer(self, system: str, user: str) -> object:
        """The answer of the step whose prompt `system` is."""
        prompts = {
            "s1": load_claim_prompt().text,
            "s2": load_evidence_prompt().text,
            "s3": load_agreement_prompt().text,
            "s4": load_scope_prompt().text,
            "s5": load_independent_prompt().text,
        }
        step = next(name for name, text in prompts.items() if text == system)
        self.asked.append(step)
        if step == "s1":
            return self._claims(user)
        if step == "s3":
            label = {"label": "entails", "sentence": self._quote, "rationale": "Synthetic."}
            pairs = dict.fromkeys(re.findall(r'pair number="(\d+)"', user))
            return {"labels": [{"pair": pair, **label} for pair in pairs]}
        if step == "s4":
            return self._scope(user)
        found = re.search(r'<source id="([^"]+)">\n\[([^\]]+)\] ([^\n]+)', user)
        assert found is not None
        source, passage, self._quote = found.groups()
        picked = {"source_id": source, "passage_id": passage, "quote": self._quote}
        if step == "s2":
            return {"candidates": [picked]}
        return {"sources": [{**picked, "label": "entails"}]}

    def _claims(self, user: str) -> object:
        unit = user.split("<text_unit>\n", 1)[1].split("\n</text_unit>", 1)[0]
        if unit in self.states_nothing:
            return {"claims": []}
        text = unit.split(" [@", 1)[0].removeprefix("- ")
        keys = list(dict.fromkeys(re.findall(r"@([\w:-]+)", unit)))
        excerpt = "Invented words" if any(w in unit for w in self.unreadable) else text
        text = f"In other words: {text}" if self.reworded else text
        claim = {"text": text, "excerpt": excerpt, "citations": keys, "kind": "finding"}
        return {"claims": [claim]}

    def _scope(self, user: str) -> object:
        claim = user.split("<claim>\n", 1)[1].split("\n</claim>", 1)[0]
        self.scoped.append(claim)
        if self.scope_outages:
            self.scope_outages -= 1
            raise ModelUnavailableError("synthetic outage")
        if self.invalid_scope:
            return {"claim": _SLOTS, "evidence": []}
        pairs = re.findall(r'<passage pair="(\d+)">', user)
        if not any(word in claim for word in self.broader):
            return {"claim": _SLOTS, "evidence": [{"pair": p, **_SLOTS} for p in pairs]}
        one = {
            **_SLOTS,
            "population": ["one table"],
            "relations": {"population": "claim_broader"},
        }
        return {
            "claim": {**_SLOTS, "population": ["everything"]},
            "evidence": [{"pair": p, **one} for p in pairs],
        }


def sentences(project: Path) -> list[str]:
    """The sentences and the table rows of the manuscript.

    Two runs give the same ones. The rest of the file states the times and the
    commit of its own run, in Methods, so its hash differs.
    """
    text = (project / "paper" / "manuscript.md").read_text(encoding="utf-8")
    return [line for line in text.splitlines() if "<!-- " in line]


def every_claim(request: str) -> dict[str, object]:
    """A draft that places every claim of the writer's request, and no linking text."""
    found: dict[str, list[dict[str, str]]] = {"background": [], "results": []}
    place = ""
    for line in request.splitlines():
        if line.startswith("## "):
            place = "background" if "literature" in line else "results" if "results" in line else ""
        elif place and (claim := re.match(r"- (C\d+): ", line)):
            found[place].append({"claim": claim.group(1)})
    return {"sections": [{"section": s, "paragraphs": [b]} for s, b in found.items() if b]}


class RoleScriptedProvider:
    """A scripted `ModelProvider` that answers each role from its own replies.

    The role is read from the first line of the request's first message, the
    prompt's `# Role:` line. A plan (a dict) answers the methodologist, a
    string answers the implementer as code, and `Raw` answers its role as
    given. Unless replies are given for it, the analyst refers to the first
    result id its request lists, and the writer places every claim it is given.
    """

    def __init__(self, replies: Sequence[Reply], *, cost_usd: float = 0.0) -> None:
        self._queues: dict[str, list[tuple[str, FinishReason]]] = {
            role: []
            for role in (
                "ideator",
                "idea_critic",
                "hypothesis_critic",
                "query_writer",
                "literature_judge",
                "literature_review",
                "methodologist",
                "implementer",
                "analyst",
                "analyst_relations",
                "writer",
            )
        }
        for reply in replies:
            if isinstance(reply, Raw):
                self._queues[reply.role].append((reply.text, reply.finish_reason))
            elif isinstance(reply, dict):
                self._queues["methodologist"].append((json.dumps(reply), FinishReason.STOP))
            else:
                self._queues["implementer"].append((json.dumps({"code": reply}), FinishReason.STOP))
        self.steps = VerifierSteps()
        self._cost = cost_usd
        self._lock = threading.Lock()
        self.requests: list[ModelRequest] = []

    @property
    def name(self) -> str:
        return "scripted"

    @property
    def is_external(self) -> bool:
        return False

    def complete(self, request: ModelRequest) -> ModelResponse:
        found = _ROLE.match(request.messages[0].content)
        if found is None:
            return self._verified(request)
        role = found.group(1)
        finish_reason = FinishReason.STOP
        with self._lock:
            self.requests.append(request)
            queue = self._queues[role]
            if queue:
                content, finish_reason = queue.pop(0)
            elif role == "analyst":
                ids = _RECORD_ID.findall(request.messages[-1].content)
                text = (
                    f"The synthetic line fits: linear reached [{ids[0]}]." if ids else "No records."
                )
                content = json.dumps({"done": DONE, "text": text, "answer": [], "departures": []})
            elif role == "analyst_relations":
                content = json.dumps({"relations": []})
            elif role == "writer":
                content = json.dumps(every_claim(request.messages[-1].content))
            else:
                raise AssertionError(f"no scripted reply left for the {role}")
        return ModelResponse(
            model=request.model,
            content=content,
            finish_reason=finish_reason,
            usage=Usage(tokens_in=1, tokens_out=1),
            cost_usd=self._cost,
        )

    def _verified(self, request: ModelRequest) -> ModelResponse:
        """Answer a step of the support check: every claim is supported, within its scope."""
        with self._lock:
            self.requests.append(request)
            content = self.steps.answer(request.messages[0].content, request.messages[-1].content)
        return ModelResponse(
            model=request.model,
            content=json.dumps(content),
            finish_reason=FinishReason.STOP,
            usage=Usage(tokens_in=1, tokens_out=1),
            cost_usd=self._cost,
        )

    def of(self, role: str) -> list[ModelRequest]:
        """The requests made for one role, in order."""
        return [r for r in self.requests if r.messages[0].content.startswith(f"# Role: {role}\n")]


def configure_models(project: Path) -> None:
    """Give the project a model for the standard tier, as a user would."""
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    assert text.count("  tiers: {}\n") == 1
    config.write_text(
        text.replace("  tiers: {}\n", "  tiers:\n    standard: scripted/standard-model\n"),
        encoding="utf-8",
    )


def switch_gates_off(project: Path) -> None:
    """Switch the method and experiment-plan gates off, as a user can."""
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    for gate in ("method", "experiment_plan"):
        old = f"    {gate}: null\n"
        assert text.count(old) == 1, old
        text = text.replace(old, f"    {gate}: false\n")
    config.write_text(text, encoding="utf-8")


def services(
    project: Path,
    replies: Sequence[Reply] = (METHOD, CODE),
    *,
    cost_usd: float = 0.0,
    runs: int = 1,
    before_stage: Callable[[str], None] | None = None,
    inside_stage: Callable[[str, str], None] | None = None,
    executions: Sequence[ScriptedRun] | None = None,
) -> WorkflowServices:
    """Scripted services: replies by role, and `runs` passing scripted runs."""
    passing = ScriptedRun(stdout=b"synthetic\n", files={"metrics.json": METRICS})
    return WorkflowServices(
        provider=RoleScriptedProvider(replies, cost_usd=cost_usd),
        executor=ScriptedExecutor(
            project, list(executions) if executions is not None else [passing] * runs
        ),
        image_digest=IMAGE,
        locked_packages=lambda digest: {"numpy": "2.5.5"},
        rootless=False,
        prompts=PROMPTS,
        before_stage=before_stage,
        inside_stage=inside_stage,
        wait=lambda seconds: None,
    )
