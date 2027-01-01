"""What a run manifest says of the data and the seeds of a run.

Nothing here is inferred as a fact of the run. Input files are hashed. A
dataset that a package bundles is named as the script names it, which does not
prove that the script used it. Seeds are those that the script's own output
reports; without any, the literal seed arguments of the code are listed as
found in the code (maintainer, 2027-01-01).

The scripts are parsed and never run or imported.
"""

import ast
import json
from collections.abc import Iterator, Mapping
from pathlib import Path

from utux.schemas.run_manifest import Dataset, FileRef, SeedInCode
from utux.workspace.hashing import hash_file

INPUTS = "inputs"
CODE = "code"
_PLACEHOLDER = ".gitkeep"
_MAX_OUTPUT_BYTES = 20 * 1024 * 1024

BUNDLED = {
    f"load_{name}": name
    for name in ("breast_cancer", "diabetes", "digits", "iris", "linnerud", "wine")
}
"""The functions of `sklearn.datasets` that read a dataset bundled with scikit-learn."""
_SKLEARN, _SKLEARN_DATASETS = "sklearn", "sklearn.datasets"

_SEED_ARGUMENTS = frozenset({"random_state", "seed", "random_seed"})
_SEED_CALLS = frozenset({"seed", "default_rng", "RandomState", "manual_seed", "SeedSequence"})


def input_dataset(project: Path) -> Dataset | None:
    """Every file under `inputs/` with its hash, or None without one."""
    directory = project / INPUTS
    paths = sorted(p for p in directory.rglob("*") if p.is_file() and p.name != _PLACEHOLDER)
    if not paths:
        return None
    return Dataset(
        name=INPUTS,
        version="identified by the hashes of its files",
        obtained_from="the files under inputs/ when the run started",
        files=tuple(
            FileRef(path=p.relative_to(project).as_posix(), hash=hash_file(p)) for p in paths
        ),
    )


def _scripts(project: Path) -> Iterator[tuple[str, ast.Module]]:
    """Each Python file under `code/` that parses, by path."""
    for path in sorted((project / CODE).rglob("*.py")):
        try:
            tree = ast.parse(path.read_bytes())
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            continue
        yield path.relative_to(project).as_posix(), tree


def _dotted(node: ast.expr) -> str:
    """A name such as `np.random.seed`, or empty for anything else."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        before = _dotted(node.value)
        return f"{before}.{node.attr}" if before else ""
    return ""


def _bundled_in(tree: ast.Module) -> Iterator[tuple[str, int]]:
    """The bundled loaders a script names, with their lines."""
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == _SKLEARN_DATASETS:
            yield from ((a.name, node.lineno) for a in node.names if a.name in BUNDLED)
        elif isinstance(node, ast.ImportFrom) and node.module == _SKLEARN:
            modules |= {a.asname or a.name for a in node.names if a.name == "datasets"}
        elif isinstance(node, ast.Import):
            modules |= {a.asname or a.name for a in node.names if a.name == _SKLEARN_DATASETS}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute) or node.attr not in BUNDLED:
            continue
        if _dotted(node.value) in modules:
            yield node.attr, node.lineno


def bundled_datasets(project: Path, packages: Mapping[str, str]) -> tuple[Dataset, ...]:
    """The datasets bundled with scikit-learn that the scripts name, each once.

    `packages` are the locked packages of the image, for the version.
    """
    version = packages.get("scikit-learn")
    package = f"scikit-learn {version}" if version else "scikit-learn, version not recorded"
    found: dict[str, Dataset] = {}
    for path, tree in _scripts(project):
        for function, line in sorted(_bundled_in(tree), key=lambda item: item[1]):
            found.setdefault(
                function,
                Dataset(
                    name=BUNDLED[function],
                    version=package,
                    obtained_from=(
                        f"bundled with the package; {path}, line {line}, names "
                        f"{_SKLEARN_DATASETS}.{function}"
                    ),
                    files=(),
                ),
            )
    return tuple(found.values())


def _is_integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def reported_seeds(outputs: Path) -> dict[str, int]:
    """The seeds that the JSON files of a run's output directory report.

    A file reports them at its top level, as `"seeds": {"<name>": <integer>}`
    or `"seed": <integer>`. Two files that give a name different values are
    both kept, with the file in the name. The output is data: what does not
    have this form is ignored.
    """
    given: dict[str, dict[str, int]] = {}
    for path in sorted(outputs.glob("*.json")):
        if not path.is_file() or path.stat().st_size > _MAX_OUTPUT_BYTES:
            continue
        try:
            document = json.loads(path.read_bytes())
        except (ValueError, RecursionError):
            continue
        if not isinstance(document, dict):
            continue
        named = document.get("seeds")
        seeds = dict(named) if isinstance(named, dict) else {}
        if "seed" in document:
            seeds.setdefault("seed", document["seed"])
        for name, value in seeds.items():
            if name.strip() and _is_integer(value):
                given.setdefault(name, {})[path.name] = value
    found: dict[str, int] = {}
    for name, values in given.items():
        if len(set(values.values())) == 1:
            found[name] = next(iter(values.values()))
        else:
            found |= {f"{file}:{name}": value for file, value in values.items()}
    return found


def _integer(node: ast.expr) -> int | None:
    """The value of a literal integer, or None."""
    sign = 1
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        sign, node = -1, node.operand
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return sign * node.value
    return None


def _constants(tree: ast.Module) -> dict[str, int]:
    """The names a script sets exactly once, to a literal integer."""
    times: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            times[node.id] = times.get(node.id, 0) + 1
        elif isinstance(node, ast.arg):
            times[node.arg] = times.get(node.arg, 0) + 1
    found = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target, value = statement.targets[0], _integer(statement.value)
            if isinstance(target, ast.Name) and value is not None and times[target.id] == 1:
                found[target.id] = value
    return found


def seeds_in_code(project: Path) -> tuple[SeedInCode, ...]:
    """The literal seed arguments of the scripts, in order.

    An argument is literal when it is an integer, or a name that the script
    sets once to one. This says what is written in the code, not that the line
    ran or that it decides the result.
    """
    found: list[SeedInCode] = []
    for path, tree in _scripts(project):
        constants = _constants(tree)
        own = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            named = [(k.arg, k.value) for k in node.keywords if k.arg in _SEED_ARGUMENTS]
            called = _dotted(node.func)
            if called.rpartition(".")[2] in _SEED_CALLS and node.args:
                named.append((called, node.args[0]))
            for argument, given in named:
                value, label = _integer(given), str(argument)
                if value is None and isinstance(given, ast.Name):
                    value, label = constants.get(given.id), f"{argument}={given.id}"
                if value is not None:
                    place = (given.lineno, given.col_offset)
                    own.append(
                        (place, SeedInCode(path=path, line=place[0], argument=label, value=value))
                    )
        found += [seed for _, seed in sorted(own, key=lambda item: item[0])]
    return tuple(found)
