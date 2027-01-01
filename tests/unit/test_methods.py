"""M3-11: the Methods section and the figures, from what the project records. All synthetic."""

import json
from pathlib import Path

import pytest
from utux.core.methods import figures_of, methods_section

from utux.core.agents import departures_in
from utux.errors import MethodsError
from utux.interfaces.writer import CodeText, Quotation
from utux.schemas.result_record import ResultRecord
from utux.workspace.hashing import hash_bytes, hash_file

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
METHOD = "# Method\n\n1. Fit a line.\n- metric: r2\n"
CODE = "fit(random_state=42)\n"
PNG = b"\x89PNG\r\n\x1a\nsynthetic"


def _write(path: Path, content: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content if isinstance(content, str) else json.dumps(content), "utf-8")


def _sidecar(project: Path, name: str, path: str, inputs: list[str], stage: str) -> None:
    document = {
        "schema_version": 1,
        "artifact_id": name,
        "path": path,
        "stage": stage,
        "created_by": "agent:synthetic",
        "created_at": "2026-11-15T09:00:00Z",
        "input_artifacts": inputs,
        "content_hash": hash_file(project / path),
        "state": "valid",
    }
    _write(project / ".utux" / "meta" / f"{name}.json", document)


def _manifest(project: Path, **changed: object) -> None:
    path = FIXTURES / "run_manifest" / "valid" / "cpu_run.json"
    document = json.loads(path.read_text("utf-8")) | {"outputs": []} | changed
    _write(project / "runs" / "r012" / "manifest.json", document)


def _approve(project: Path) -> None:
    version = {"artifact_id": "method-v001", "content_hash": hash_file(project / "method.md")}
    base = {"schema_version": 1, "approval_id": "a-000001", "kind": "artifact", **version}
    answer = {"decision": "approve", "answered_by": "human:tester", "feedback": None}
    answer |= {"answered_at": "2026-11-15T09:10:00Z"}
    answer |= {"edited_artifact_id": None, "edited_content_hash": None}
    _write(project / "approvals" / "a-000001.response.json", base | answer)


def _record(metric: str = "r2") -> ResultRecord:
    path = next((FIXTURES / "result_record" / "valid").glob("*.json"))
    document = json.loads(path.read_text("utf-8")) | {"metric": metric, "run_id": "r012"}
    return ResultRecord.model_validate_json(json.dumps(document))


@pytest.fixture
def project(tmp_path: Path) -> Path:
    _write(tmp_path / "method.md", METHOD)
    _write(tmp_path / "code" / "main.py", CODE)
    _sidecar(tmp_path, "method-v001", "method.md", ["idea-v001"], "methodology")
    _sidecar(tmp_path, "code-v001", "code/main.py", ["method-v001"], "implementation")
    _manifest(tmp_path)
    _write(tmp_path / "results.md", "# Results\n\n## What was done\n\nA fit.\n")
    return tmp_path


def _text(project: Path, records: list[ResultRecord] | None = None) -> str:
    parts = methods_section(project, "r012", [_record()] if records is None else records)
    blocks = [b for paragraph in parts for b in paragraph]
    assert all(isinstance(b, CodeText | Quotation) for b in blocks)
    return "\n".join(b.text for b in blocks if isinstance(b, CodeText | Quotation))


def test_the_plan_is_quoted_word_for_word_with_who_approved_it(project: Path) -> None:
    _approve(project)
    parts = methods_section(project, "r012", [_record()])
    (quoted,) = [b for p in parts for b in p if isinstance(b, Quotation)]
    assert quoted.text == METHOD.strip()
    text = _text(project)
    assert "method-v001" in text
    assert "approved by human:tester on 2026-11-15T09:10:00Z" in text
    assert "It is a plan: it does not say what was done." in text


def test_a_plan_that_no_person_approved_says_so(project: Path) -> None:
    assert "No person approved this version." in _text(project)


def test_what_was_run_comes_from_the_manifest(project: Path) -> None:
    text = _text(project)
    for part in (
        "r012",
        "python code/train.py --config code/config.yaml",
        "exit status 0",
        "numpy 2.1.0",
        "code-v001",
        hash_bytes(CODE.encode()),
        "dataset_x",
        "python = 0",
        "numpy = 0",
    ):
        assert part in text


def test_what_the_manifest_lacks_is_said_and_not_taken_from_the_plan(project: Path) -> None:
    _write(project / "method.md", METHOD + "Use the seed 42.\n")
    _sidecar(project, "method-v001", "method.md", ["idea-v001"], "methodology")
    _manifest(project, seeds={}, datasets=[], container=_container({}))
    text = _text(project)
    assert "The manifest records no random seed." in text
    assert "The manifest records no dataset." in text
    assert "The manifest records no package versions." in text


def _container(packages: dict[str, str]) -> dict[str, object]:
    return {
        "image_digest": "sha256:" + "a" * 64,
        "locked_packages": packages,
        "rootless": False,
    }


def test_seeds_found_in_the_code_are_never_called_proven(project: Path) -> None:
    found = {"path": "code/main.py", "line": 1, "argument": "random_state", "value": 42}
    _manifest(project, seeds={}, seeds_in_code=[found])
    text = _text(project)
    assert "Found in the code: random_state = 42 (code/main.py, line 1)." in text
    assert "does not prove that the run used them" in text


def test_what_code_confirmed_is_stated_and_no_more(project: Path) -> None:
    text = _text(project)
    assert "built from this version of the plan" in text
    assert "every measure that the plan names has a result record" in text
    assert "did not check that the code follows each step" in text
    missing = _text(project, [_record("mae")])
    assert "no result record for r2" in missing
    assert "every measure" not in missing


def test_departures_that_remain_are_listed(project: Path) -> None:
    assert "Departures" not in _text(project)
    _write(
        project / "results.md",
        "# Results\n\n## What was done\n\nA fit.\n\n## Departures from the plan\n\n"
        "The analyst reported these. No code checked them.\n\n"
        "- The line was fitted once, not twice.\n- No test was made.\n\n## Findings\n\n- x\n",
    )
    text = _text(project)
    assert "Departures from the plan" in text
    assert departures_in((project / "results.md").read_text("utf-8")) == (
        "The line was fitted once, not twice.",
        "No test was made.",
    )
    assert "No test was made." in text


def test_a_plan_or_code_that_changed_after_the_run_is_refused(project: Path) -> None:
    _write(project / "method.md", METHOD + "changed\n")
    with pytest.raises(MethodsError, match=r"method\.md"):
        _text(project)
    _write(project / "method.md", METHOD)
    _write(project / "code" / "main.py", CODE + "changed\n")
    with pytest.raises(MethodsError, match=r"code/main\.py"):
        _text(project)


def test_code_that_was_built_from_another_plan_is_refused(project: Path) -> None:
    _write(project / "method.md", METHOD + "second\n")
    _sidecar(project, "method-v002", "method.md", ["idea-v001"], "methodology")
    with pytest.raises(MethodsError, match="method-v002"):
        _text(project)


# Figures


def _figure(project: Path, name: str, content: bytes = PNG, digest: str | None = None) -> object:
    path = f"runs/r012/outputs/{name}"
    _write(project / path, content)
    return {"path": path, "hash": digest or hash_bytes(content)}


def test_only_png_files_of_the_run_with_their_hash_are_figures(project: Path) -> None:
    outputs = [
        _figure(project, "a.png"),
        _figure(project, "changed.png", digest="sha256:" + "0" * 64),
        _figure(project, "text.png", b"not a picture"),
        _figure(project, "table.csv"),
        _figure(project, "odd name}.png"),
        {"path": "runs/r012/outputs/gone.png", "hash": "sha256:" + "0" * 64},
    ]
    _figure(project, "unlisted.png")
    _manifest(project, outputs=outputs)
    (figure,) = figures_of(project, "r012")
    assert (figure.id, figure.path) == ("F1", "runs/r012/outputs/a.png")
    assert figure.caption == (
        "a.png, a file that execution r012 wrote. The content of the picture was not checked."
    )


def test_a_run_without_a_picture_has_no_figure(project: Path) -> None:
    assert figures_of(project, "r012") == ()
