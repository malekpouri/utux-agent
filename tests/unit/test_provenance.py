"""What a run manifest says of the data and the seeds. All scripts are synthetic."""

import json
from pathlib import Path

import pytest

from utux.core.provenance import bundled_datasets, input_dataset, reported_seeds, seeds_in_code
from utux.workspace.hashing import hash_file

PACKAGES = {"scikit-learn": "1.9.1"}


def _script(project: Path, text: str, name: str = "main.py") -> Path:
    (project / "code").mkdir(exist_ok=True)
    (project / "code" / name).write_text(text, encoding="utf-8")
    return project


# Datasets


def test_every_file_of_inputs_is_hashed(tmp_path: Path) -> None:
    (tmp_path / "inputs" / "deep").mkdir(parents=True)
    (tmp_path / "inputs" / ".gitkeep").touch()
    for name in ("question.md", "deep/table.csv", ".hidden"):
        (tmp_path / "inputs" / name).write_text(f"synthetic {name}", encoding="utf-8")
    found = input_dataset(tmp_path)
    assert found is not None
    # The empty placeholder of utux init is not data.
    assert [f.path for f in found.files] == [
        "inputs/.hidden",
        "inputs/deep/table.csv",
        "inputs/question.md",
    ]
    assert all(f.hash == hash_file(tmp_path / f.path) for f in found.files)


def test_without_an_input_file_there_is_no_input_dataset(tmp_path: Path) -> None:
    assert input_dataset(tmp_path) is None


@pytest.mark.parametrize(
    "text",
    [
        "from sklearn.datasets import load_iris\nX = load_iris()\n",
        "from sklearn.datasets import load_iris as get\nX = get()\n",
        "from sklearn import datasets\nX = datasets.load_iris()\n",
        "import sklearn.datasets as d\nX = d.load_iris()\n",
    ],
)
def test_a_bundled_dataset_is_named_as_the_script_names_it(tmp_path: Path, text: str) -> None:
    (found,) = bundled_datasets(_script(tmp_path, text), PACKAGES)
    assert found.name == "iris"
    assert found.version == "scikit-learn 1.9.1"
    assert "code/main.py" in found.obtained_from
    assert "load_iris" in found.obtained_from
    assert found.files == ()


@pytest.mark.parametrize(
    "text",
    [
        "# load_iris\nname = 'load_iris'\n",
        "from sklearn.datasets import load_files\nload_files('inputs')\n",
        "def load_iris():\n    return 1\n\nload_iris()\n",
        "this is not Python (",
    ],
)
def test_what_is_not_a_bundled_dataset_is_not_named(tmp_path: Path, text: str) -> None:
    assert bundled_datasets(_script(tmp_path, text), PACKAGES) == ()


def test_an_unknown_package_version_is_said(tmp_path: Path) -> None:
    text = "from sklearn.datasets import load_wine\nload_wine()\n"
    (found,) = bundled_datasets(_script(tmp_path, text), {})
    assert found.version == "scikit-learn, version not recorded"


# Seeds that the script reports


def _outputs(tmp_path: Path, **files: object) -> Path:
    for name, document in files.items():
        text = document if isinstance(document, str) else json.dumps(document)
        (tmp_path / f"{name}.json").write_text(text, encoding="utf-8")
    return tmp_path


def test_the_seeds_that_an_output_reports_are_taken(tmp_path: Path) -> None:
    outputs = _outputs(tmp_path, details={"seeds": {"outer": 42, "inner": 0}}, more={"seed": 7})
    assert reported_seeds(outputs) == {"outer": 42, "inner": 0, "seed": 7}


def test_what_is_not_a_reported_seed_is_ignored(tmp_path: Path) -> None:
    outputs = _outputs(
        tmp_path,
        a={"seeds": {"flag": True, "text": "1", "": 3}},
        b="not json",
        c=[1],
        d="[" * 100_000,
        e={"note": {"seed": 3}},
    )
    assert reported_seeds(outputs) == {}
    assert reported_seeds(tmp_path / "missing") == {}


def test_two_files_that_report_a_seed_differently_are_both_kept(tmp_path: Path) -> None:
    outputs = _outputs(tmp_path, a={"seed": 1}, b={"seed": 2})
    assert reported_seeds(outputs) == {"a.json:seed": 1, "b.json:seed": 2}


# Seeds found in the code


def test_the_literal_seed_arguments_of_the_code_are_listed(tmp_path: Path) -> None:
    text = (
        "import random\n"
        "import numpy as np\n"
        "SEED = 42\n"
        "random.seed(1)\n"
        "np.random.seed(2)\n"
        "rng = np.random.default_rng(3)\n"
        "split(5, random_state=SEED)\n"
        "fit(seed=4, random_state=None)\n"
        "other(n_splits=5, random_state=rng)\n"
        "flag(random_state=True)\n"
        "low(random_state=-1)\n"
    )
    found = seeds_in_code(_script(tmp_path, text))
    assert [(s.path, s.line, s.argument, s.value) for s in found] == [
        ("code/main.py", 4, "random.seed", 1),
        ("code/main.py", 5, "np.random.seed", 2),
        ("code/main.py", 6, "np.random.default_rng", 3),
        ("code/main.py", 7, "random_state=SEED", 42),
        ("code/main.py", 8, "seed", 4),
        ("code/main.py", 11, "random_state", -1),
    ]


def test_a_name_that_is_set_twice_gives_no_seed(tmp_path: Path) -> None:
    text = "SEED = 1\nSEED = 2\nfit(random_state=SEED)\n"
    assert seeds_in_code(_script(tmp_path, text)) == ()
    loop = "SEED = 1\nfor SEED in range(3):\n    fit(random_state=SEED)\n"
    assert seeds_in_code(_script(tmp_path, loop)) == ()


def test_every_script_is_read_and_none_is_run(tmp_path: Path) -> None:
    _script(tmp_path, "raise SystemExit\nfit(random_state=1)\n")
    _script(tmp_path, "fit(random_state=2)\n", "helper.py")
    _script(tmp_path, "not Python (", "broken.py")
    assert [(s.path, s.value) for s in seeds_in_code(tmp_path)] == [
        ("code/helper.py", 2),
        ("code/main.py", 1),
    ]
