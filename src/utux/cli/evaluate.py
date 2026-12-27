"""`utux eval`: scoring the protocol on a gold release (M2-17), thin over `utux.evalkit.scoring`."""

from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated

import typer

from utux.errors import UtuxError
from utux.evalkit import scoring
from utux.evalkit.evaluation_record import Configuration
from utux.evalkit.gold import GoldSplit
from utux.evalkit.report import write_dev_report

eval_app = typer.Typer(help="Score the verification protocol on a frozen gold release.")

ALL = "all"


def _configurations(value: str) -> tuple[Configuration, ...]:
    if value == ALL:
        return tuple(Configuration)
    try:
        return (Configuration(value),)
    except ValueError:
        names = ", ".join([ALL, *(c.value for c in Configuration)])
        raise typer.BadParameter(f"{value!r} is not a configuration; give one of {names}") from None


def _budget(value: str) -> Decimal:
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise typer.BadParameter(f"{value!r} is not an amount in USD") from None
    if not amount.is_finite() or amount <= 0:
        raise typer.BadParameter("the budget must be more than zero")
    return amount


@eval_app.command("verify")
def verify(
    gold: Annotated[Path, typer.Option("--gold", help="The frozen release, a JSON Lines file.")],
    split: Annotated[GoldSplit, typer.Option("--split", help="dev, or test for a test look.")],
    out: Annotated[
        Path, typer.Option("--out", help="The directory of evaluations, outside any git work tree.")
    ],
    budget_usd: Annotated[
        str, typer.Option("--budget-usd", help="The most this evaluation may spend, in USD.")
    ],
    sources: Annotated[
        Path | None,
        typer.Option(
            "--sources", help="The source texts by hash. Default: sources/ beside --gold."
        ),
    ] = None,
    project: Annotated[
        Path,
        typer.Option("--project", help="The project whose utux.yaml is the system configuration."),
    ] = Path(),
    config: Annotated[
        str,
        typer.Option("--config", help="all, full, single_model, s1_s3 or same_model."),
    ] = ALL,
    runs: Annotated[
        int, typer.Option("--runs", help="Runs per configuration: 3, or fewer on dev only.")
    ] = scoring.RUNS,
    allow_unknown_cost: Annotated[
        bool,
        typer.Option("--allow-unknown-cost", help="Go on when a model's price is unknown."),
    ] = False,
    price_from: Annotated[
        Path | None,
        typer.Option(
            "--price-from",
            help="Also price the estimate from earlier evaluations in this directory.",
        ),
    ] = None,
    test_look: Annotated[
        bool, typer.Option("--test-look", help="Confirm a run on the test split; it is recorded.")
    ] = False,
    seed: Annotated[
        int, typer.Option("--seed", help="The seed of the cluster bootstrap.")
    ] = scoring.DEFAULT_SEED,
) -> None:
    """Run the protocol and its baselines over a split and print the metrics of RFC-002.

    The test split prints and writes numbers only, and is refused before the
    protocol lock (tag eval-protocol-v0.1).
    """
    chosen = _configurations(config)
    budget = _budget(budget_usd)
    try:
        result = scoring.evaluate_release(
            gold,
            sources=sources if sources is not None else gold.parent / "sources",
            split=split,
            project=project,
            out=out,
            budget_usd=budget,
            configurations=chosen,
            runs=runs,
            allow_unknown_cost=allow_unknown_cost,
            price_from=price_from,
            test_look=test_look,
            repository=scoring.default_repository(),
            seed=seed,
            report=typer.echo,
        )
    except UtuxError as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(code=1) from error
    for line in result.lines():
        typer.echo(line)


@eval_app.command("report")
def report(
    evaluation: Annotated[
        Path, typer.Option("--evaluation", help="The evaluation's directory, <out>/ev-NNNN.")
    ],
    gold: Annotated[Path, typer.Option("--gold", help="The frozen release the evaluation scored.")],
    sources: Annotated[
        Path | None,
        typer.Option(
            "--sources", help="The source texts by hash. Default: sources/ beside --gold."
        ),
    ] = None,
    run: Annotated[
        str, typer.Option("--run", help="The run, <configuration>-r<number>.")
    ] = "full-r1",
) -> None:
    """Write report.md for one dev run: per-step scores, error groups and passage boundaries.

    The report holds item ids and numbers only, never a claim or a source text.
    A test evaluation is refused.
    """
    try:
        path = write_dev_report(
            evaluation,
            gold=gold,
            sources=sources if sources is not None else gold.parent / "sources",
            run=run,
        )
    except UtuxError as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(code=1) from error
    typer.echo(f"Wrote {path}")
