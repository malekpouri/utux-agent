"""A child process for the kill-and-resume test of check 1.

Usage: workflow_child.py PROJECT run-and-die | resume | run
       workflow_child.py PROJECT stages-1-to-5 [NODE MOMENT]

`run-and-die` kills its own process with SIGKILL just before the experiment
stage starts, after the implementation stage has ended and been committed.

`stages-1-to-5` starts or resumes a run with every scripted answer from
ideation on. With NODE it kills its own process there: at `before`, `staged`
or `moved` (`WorkflowServices.inside_stage`).
"""

import os
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from literature_scripts import CLEAR, scripted_sources
from test_ideation_stage import _critique, _ideas
from workflow_scripts import CODE, METHOD, services

from utux.core.workflow import resume_workflow, run_or_resume, run_workflow
from utux.schemas.common import Stage


def _die(node: str) -> None:
    if node == "experiment":
        os.kill(os.getpid(), signal.SIGKILL)


def _stages_1_to_5(project: Path, where: list[str]) -> None:
    def at(node: str, moment: str) -> None:
        if [node, moment] == where:
            os.kill(os.getpid(), signal.SIGKILL)

    every = services(project, (_ideas(), _critique(), *CLEAR, METHOD, CODE))
    every.literature = scripted_sources()
    every.before_stage = lambda node: at(node, "before")
    every.inside_stage = at
    run_or_resume(project, every)


def main() -> None:
    project, mode = Path(sys.argv[1]), sys.argv[2]
    if mode == "run-and-die":
        run_workflow(project, services(project, before_stage=_die), from_stage=Stage.METHODOLOGY)
    elif mode == "resume":
        # The model was asked twice before the kill; nothing more is needed.
        resume_workflow(project, services(project, replies=()))
    elif mode == "resume-with-code":
        resume_workflow(project, services(project, replies=(CODE,)))
    elif mode == "run":
        run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    elif mode == "stages-1-to-5":
        _stages_1_to_5(project, sys.argv[3:])
    else:
        raise SystemExit(f"unknown mode {mode}")


if __name__ == "__main__":
    main()
