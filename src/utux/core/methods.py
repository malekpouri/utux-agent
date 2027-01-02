"""The Methods section and the figures of a manuscript, from what the project records (M3-11).

Methods has two labelled parts (maintainer, 2027-01-01). "Planned procedure" is
`method.md` word for word, with its version and who approved it. "What was run"
is fixed sentences that code fills from the run manifest and the sidecars. What
the manifest does not record is said to be not recorded, and is never taken from
the plan. A seed that was only found in the code is never said to be used.

Code knows that a script was built from a version of the plan and that every
measure the plan names has a result record. It does not know that the script
follows each step, and the section says so.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from utux.core.agents import DEPARTURES_HEADING, DEPARTURES_NOTE, departures_in, named_metrics
from utux.errors import MethodsError
from utux.interfaces.writer import CodeText, Figure, Quotation
from utux.schemas.approval import ApprovalResponse, Decision, load_approval_response
from utux.schemas.artifact_metadata import ArtifactMetadata
from utux.schemas.result_record import ResultRecord
from utux.schemas.run_manifest import RunManifest, load_run_manifest
from utux.workspace.hashing import hash_bytes, hash_file
from utux.workspace.staleness import current_versions, sidecars

METHOD_FILE, CODE_FILE, RESULTS_TEXT = "method.md", "code/main.py", "results.md"
METRICS_NAME = "metrics.json"
_PNG = b"\x89PNG\r\n\x1a\n"
_PLAIN_PATH = re.compile(r"[A-Za-z0-9_./-]+")


def _manifest_path(run: str) -> str:
    return f"runs/{run}/manifest.json"


def _recorded(project: Path, path: str) -> ArtifactMetadata:
    """The current version of a file, which must be the file as it is now."""
    for version in current_versions(project):
        if version.path == path:
            if hash_file(project / path) != version.content_hash:
                raise MethodsError(
                    f"{path} is not {version.artifact_id} any more, so Methods cannot be "
                    "written from it; continue the run, which records the change"
                )
            return version
    raise MethodsError(f"no version of {path} is recorded, so Methods cannot be written from it")


def _plans_of(code: ArtifactMetadata, by_id: Mapping[str, ArtifactMetadata]) -> set[str]:
    """The versions of the plan that a script, or the version it was edited from, was built from."""
    found: set[str] = set()
    waiting, seen = [code], {code.artifact_id}
    while waiting:
        for name in waiting.pop().input_artifacts:
            source = by_id.get(name)
            if source is None or name in seen:
                continue
            seen.add(name)
            if source.path == METHOD_FILE:
                found.add(name)
            elif source.path == CODE_FILE:
                waiting.append(source)
    return found


def _approval(project: Path, plan: ArtifactMetadata) -> ApprovalResponse | None:
    """The last answer of a person that approved this version, or made it by an edit."""
    answers = []
    for path in sorted((project / "approvals").glob("*.response.json")):
        answer = load_approval_response(path)
        version = {
            Decision.APPROVE: (answer.artifact_id, answer.content_hash),
            Decision.EDIT: (answer.edited_artifact_id, answer.edited_content_hash),
        }.get(answer.decision)
        if version == (plan.artifact_id, plan.content_hash):
            answers.append(answer)
    return max(answers, key=lambda a: a.answered_at) if answers else None


def _names(items: Iterable[str]) -> str:
    return ", ".join(items)


def _what_ran(manifest: RunManifest, code: ArtifactMetadata) -> list[str]:
    source = _manifest_path(manifest.run_id)
    command = " ".join(manifest.command)
    ended = (
        f"ended with exit status {manifest.exit_status}"
        if manifest.exit_status is not None
        else "ended without an exit status"
    )
    if manifest.stopped_by is not None:
        ended += f", stopped by its {manifest.stopped_by.value} limit"
    container, git, hardware = manifest.container, manifest.git, manifest.hardware
    packages = _names(f"{n} {v}" for n, v in container.locked_packages.items())
    datasets = "; ".join(
        f"{d.name} (version: {d.version}; obtained from: {d.obtained_from})"
        for d in manifest.datasets
    )
    tree = "had uncommitted changes" if git.dirty else "had no uncommitted changes"
    texts = [
        f"What was run, as {source} records it.",
        f"Execution {manifest.run_id} ran the command {command} from {manifest.started_at} to "
        f"{manifest.ended_at} and {ended}.",
        f"The script was {CODE_FILE}, version {code.artifact_id}, by {code.created_by}, with the "
        f"hash {code.content_hash}.",
        f"The project was at commit {git.commit} and {tree}.",
        f"The container image was {container.image_digest}.",
        f"Packages: {packages}." if packages else "The manifest records no package versions.",
        f"Datasets: {datasets}." if datasets else "The manifest records no dataset.",
    ]
    if manifest.seeds:
        seeds = _names(f"{name} = {value}" for name, value in manifest.seeds.items())
        texts.append(f"Random seeds that the run reported: {seeds}.")
    else:
        texts.append("The manifest records no random seed.")
    if manifest.seeds_in_code:
        found = _names(
            f"{s.argument} = {s.value} ({s.path}, line {s.line})" for s in manifest.seeds_in_code
        )
        texts.append(f"Found in the code: {found}. This does not prove that the run used them.")
    gpu = "no GPU" if hardware.gpu is None else f"the GPU {hardware.gpu}"
    texts.append(
        f"The machine had {hardware.cpu_count} processors ({hardware.cpu}), "
        f"{hardware.memory_mb} MB of memory and {gpu}."
    )
    return texts


def methods_section(
    project: Path, run: str, records: Sequence[ResultRecord]
) -> tuple[tuple[CodeText | Quotation, ...], ...]:
    """The paragraphs of Methods for the execution that the results come from.

    Args:
        project: The project.
        run: The execution.
        records: Its result records.

    Raises:
        MethodsError: The plan or the script changed after its version was
            recorded, the script was built from another version of the plan, or
            the execution ran another version of the script.
    """
    plan, code = _recorded(project, METHOD_FILE), _recorded(project, CODE_FILE)
    by_id = {s.artifact_id: s for s in sidecars(project)}
    built_from = _plans_of(code, by_id)
    if built_from and plan.artifact_id not in built_from:
        raise MethodsError(
            f"{CODE_FILE} ({code.artifact_id}) was built from {_names(sorted(built_from))}, and "
            f"the plan is now {plan.artifact_id}; run the implementation again"
        )
    metrics = f"runs/{run}/outputs/{METRICS_NAME}"
    ran = {i for s in by_id.values() if s.path == metrics for i in s.input_artifacts}
    if ran and code.artifact_id not in ran:
        raise MethodsError(
            f"execution {run} ran {_names(sorted(ran))}, and {CODE_FILE} is now "
            f"{code.artifact_id}; run the experiment again"
        )
    manifest = load_run_manifest(project / _manifest_path(run))
    answer = _approval(project, plan)
    if answer is None:
        approved = "No person approved this version."
    else:
        how = "approved" if answer.decision is Decision.APPROVE else "edited and so approved"
        approved = f"It was {how} by {answer.answered_by} on {answer.answered_at}."
    method = (project / METHOD_FILE).read_text(encoding="utf-8")
    missing = sorted(named_metrics(method) - {r.metric for r in records})
    checked = (
        "Code confirmed that the script was built from this version of the plan."
        if built_from
        else "No record says which plan the script was built from."
    )
    measures = (
        f"There is no result record for {_names(missing)}, which the plan names."
        if missing
        else "Code confirmed that every measure that the plan names has a result record."
    )
    unproven = "Code did not check that the code follows each step of the plan."
    source = _manifest_path(run)
    parts: list[tuple[CodeText | Quotation, ...]] = [
        (
            CodeText(
                text=f"Planned procedure. This is {METHOD_FILE} word for word, version "
                f"{plan.artifact_id}, by {plan.created_by}. {approved} It is a plan: it does not "
                "say what was done.",
                source=METHOD_FILE,
            ),
        ),
        (Quotation(text=method.strip(), source=METHOD_FILE),),
        tuple(CodeText(text=text, source=source) for text in _what_ran(manifest, code)),
        tuple(CodeText(text=text, source="code") for text in (checked, measures, unproven)),
    ]
    results = project / RESULTS_TEXT
    departures = departures_in(results.read_text(encoding="utf-8")) if results.is_file() else ()
    if departures:
        lead = f"{DEPARTURES_HEADING}. {DEPARTURES_NOTE}"
        parts.append((CodeText(text=lead, source=RESULTS_TEXT),))
        parts += [(CodeText(text=text, source=RESULTS_TEXT),) for text in departures]
    return tuple(parts)


def figures_of(project: Path, run: str) -> tuple[Figure, ...]:
    """The PNG files among the outputs of an execution, each with its recorded hash.

    A file that changed, that is no PNG, or whose path holds other characters
    than letters, digits, `_`, `.`, `/` and `-` is left out. No step looks at a
    picture, and its caption says so.
    """
    found: list[Figure] = []
    for output in load_run_manifest(project / _manifest_path(run)).outputs:
        path = project / output.path
        plain = _PLAIN_PATH.fullmatch(output.path) is not None
        if not (plain and output.path.endswith(".png") and path.is_file()) or path.is_symlink():
            continue
        data = path.read_bytes()
        if hash_bytes(data) != output.hash or not data.startswith(_PNG):
            continue
        found.append(
            Figure(
                id=f"F{len(found) + 1}",
                path=output.path,
                caption=f"{path.name}, a file that execution {run} wrote. The content of the "
                "picture was not checked.",
            )
        )
    return tuple(found)
