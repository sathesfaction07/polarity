from __future__ import annotations

import dataclasses
import logging
import sys
from pathlib import Path

import click
from pydantic import ValidationError

from . import __version__
from .config import Settings
from .core.diff import diff_expressions
from .core.extract import extract as parser_extract
from .io import load_expressions, write_results
from .models import ChangeKind, Extraction, Polarity
from .preview import Change, preview, read_items, read_rules, write_changes
from .providers import Provider, availability, get_provider

_POLARITY_COLOUR = {
    Polarity.REQUIRED: "green",
    Polarity.OPTIONAL: "cyan",
    Polarity.EXCLUDED: "red",
    Polarity.CONDITIONAL: "yellow",
}

_CHANGE_COLOUR = {
    ChangeKind.ADDED: "green",
    ChangeKind.REMOVED: "red",
    ChangeKind.POLARITY_FLIPPED: "yellow",
    ChangeKind.COSMETIC: "white",
}


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )
    for noisy in ("botocore", "boto3", "urllib3", "google"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _settings(**overrides) -> Settings:
    return Settings(**{k: v for k, v in overrides.items() if v is not None})


def _run(expression: str, provider: Provider) -> Extraction:
    """
    Read the rule with the parser, and ask the model only about one it cannot read.

    The parser's answer is exact and free, so a model has nothing to add to it. (This used to
    be the other way round: every rule went to the model first.) When the model cannot help
    either, the parser's error stands, because it names a column.
    """
    result = parser_extract(expression)
    if result.ok or provider.name == "parser":
        return result
    return provider.extract(expression) or result


class _OneLineErrors(click.Group):
    def invoke(self, ctx: click.Context):
        try:
            return super().invoke(ctx)
        except ValidationError as error:
            first = error.errors()[0]
            name = f"KE_{str(first['loc'][0]).upper()}"
            raise click.ClickException(f"{name}: {first['msg']}") from error


def _installed_version() -> str:
    """The installed distribution's version, or the source tree's when running uninstalled
    (`click.version_option(package_name=...)` raises in that case instead of answering)."""
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("polarity")
    except PackageNotFoundError:
        return __version__


@click.group(cls=_OneLineErrors)
@click.version_option(version=_installed_version())
def main() -> None:
    """Parse classification expressions and extract keywords with their polarity."""


@main.command()
@click.argument("expression", required=False)
@click.option("--input", "-i", "input_path", type=click.Path(exists=True, path_type=Path))
@click.option("--output", "-o", type=click.Path(path_type=Path))
@click.option("--format", "-f", "fmt", type=click.Choice(["csv", "json", "excel"]))
@click.option("--provider", type=click.Choice(["parser", "bedrock", "gemini"]))
@click.option("--tree", is_flag=True, help="Show the parsed tree.")
@click.option("--ok-only", is_flag=True, help="Emit only parsed rows. The report keeps all.")
@click.option("--log-level", type=click.Choice(["DEBUG", "INFO", "WARNING", "ERROR"]))
def extract(
    expression: str | None,
    input_path: Path | None,
    output: Path | None,
    fmt: str | None,
    provider: str | None,
    tree: bool,
    ok_only: bool,
    log_level: str | None,
) -> None:
    """
    Extract keywords from one EXPRESSION, or from a file with --input.

    Exits non-zero if anything failed to parse or is self-contradictory, so a
    pre-commit hook or pipeline step can gate on rule health.
    """
    settings = _settings(
        output_dir=output, output_format=fmt, provider=provider, log_level=log_level
    )
    _configure_logging(settings.log_level)

    if not expression and not input_path:
        raise click.UsageError("give an EXPRESSION or use --input")
    if expression and input_path:
        raise click.UsageError("give an EXPRESSION or --input, not both")

    try:
        reader = get_provider(settings.provider, settings)
        if expression:
            result = _run(expression, reader)
            _print_one(result, show_tree=True)
            if not result.ok or result.impossible:
                sys.exit(1)
            return

        skipped: list[str] = []
        pairs = load_expressions(input_path, skipped)  # type: ignore[arg-type]
    except (OSError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc

    if not pairs:
        raise click.ClickException(f"no expressions found in {input_path}")

    if skipped:
        click.echo(f"skipped, no expression: {', '.join(skipped[:20])}", err=True)

    results = [_run(text, reader) for _, text in pairs]
    for (identifier, _), result in zip(pairs, results, strict=True):
        result.id = identifier
        _print_row(identifier, result, show_tree=tree)

    click.echo("")
    ok = sum(1 for result in results if result.ok)
    bad = len(results) - ok
    impossible = sum(1 for result in results if result.impossible)
    click.echo(f"{'total':<16}{len(results)}")
    click.echo(f"{'parsed':<16}{ok}")
    click.echo(f"{'errors':<16}{bad}")
    click.echo(f"{'never match':<16}{impossible}")

    emit = [result for result in results if result.ok] if ok_only else None
    try:
        written = write_results(results, settings.output_dir, settings.output_format, emit=emit)
    except (ImportError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc

    click.echo("")
    for path in written:
        click.echo(f"wrote {path}")

    if bad or impossible:
        sys.exit(1)


def _print_one(result: Extraction, *, show_tree: bool) -> None:
    if not result.ok:
        click.echo(click.style("could not parse", fg="red"))
        click.echo(result.error)
        return

    if show_tree:
        click.echo(f"{'tree':<14}{result.tree}")
        click.echo(f"{'depth':<14}{result.depth}")
        click.echo(f"{'source':<14}{result.source}")
        click.echo("")

    for keyword in result.keywords:
        label = click.style(keyword.polarity.value, fg=_POLARITY_COLOUR[keyword.polarity])
        click.echo(f"  {keyword.render():<34}{label}")

    if result.contradictions:
        click.echo("")
        for keyword in result.contradictions:
            click.echo(
                click.style("contradiction  ", fg="red")
                + f"{keyword} is both required and excluded; the rule cannot match"
            )
    elif result.impossible:
        click.echo("")
        click.echo(click.style("impossible     ", fg="red") + "the rule can never match")
    if result.matches_everything:
        click.echo("")
        click.echo(click.style("pointless      ", fg="yellow") + "the rule matches everything")
    elif result.no_effect:
        click.echo("")
        click.echo(
            click.style("no effect      ", fg="yellow")
            + f"{', '.join(result.no_effect)}: the rule does the same without"
        )
    if result.can_match is None and result.source == "parser":
        click.echo("")
        click.echo("more than 20 keywords, so optional and conditional may understate the truth")


def _print_row(identifier: str, result: Extraction, *, show_tree: bool) -> None:
    if not result.ok:
        first = result.error.splitlines()[0]
        click.echo(f"{identifier:<8}" + click.style("error   ", fg="red") + first)
        return

    counts = result.counts()
    summary = " ".join(
        click.style(f"{counts[polarity.value]}{polarity.value[:3]}", fg=_POLARITY_COLOUR[polarity])
        for polarity in Polarity
        if counts[polarity.value]
    )
    flag = click.style("  NEVER MATCHES", fg="red") if result.impossible else ""
    if result.matches_everything:
        flag = click.style("  MATCHES EVERYTHING", fg="yellow")
    click.echo(f"{identifier:<8}ok      d{result.depth} {summary}{flag}")
    if show_tree:
        click.echo(f"{'':<8}        {result.tree}")


@main.command()
@click.argument("before")
@click.argument("after")
@click.option("--tree", is_flag=True, help="Show both parsed trees.")
def diff(before: str, after: str, tree: bool) -> None:
    """
    Compare two versions of an expression, BEFORE and AFTER.

    Reports polarity flips as single changes rather than as a removal plus an addition,
    because a keyword moving from excluded to required is the most consequential edit a
    rule can receive and a set difference buries it.

    Exits 1 when the two versions can treat an item differently (or that is not known), 2 when
    one of them cannot be read, and 0 when they mean the same.
    """
    result = diff_expressions(before, after)

    if not result.ok:
        click.echo(f"Error: {result.error}", err=True)
        sys.exit(2)

    if tree:
        click.echo(f"{'before':<10}{result.left_tree}")
        click.echo(f"{'after':<10}{result.right_tree}")
        click.echo("")

    if result.unchanged:
        click.echo("no change")
    elif result.structural_only:
        click.echo(click.style("regrouped", fg="yellow") + "  same keywords and polarities")
        click.echo(f"  before  {result.left_tree}")
        click.echo(f"  after   {result.right_tree}")

    for change in result.changes:
        label = click.style(f"{change.kind.value:<17}", fg=_CHANGE_COLOUR[change.kind])
        click.echo(f"  {label}{change.render()}")
        if change.note:
            click.echo(f"  {'':<17}{click.style(change.note, dim=True)}")

    for side, found in (
        ("before", result.left_contradictions),
        ("after", result.right_contradictions),
    ):
        for keyword in found:
            click.echo(
                click.style("  contradiction    ", fg="red")
                + f"{keyword} is both required and excluded in the {side} expression"
            )

    if not result.unchanged:
        click.echo("")
    if result.same_meaning and not result.unchanged:
        click.echo("same meaning: both versions match exactly the same items")
    if result.newly_matches:
        click.echo(f"now matches       an item {result.newly_matches}")
    if result.no_longer_matches:
        click.echo(f"no longer matches an item {result.no_longer_matches}")
    if result.same_meaning is None:
        click.echo("more than 20 keywords, so whether the meaning changed is not known")

    if not result.unchanged and not result.same_meaning:
        sys.exit(1)


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _show_changes(title: str, changes: list[Change], show: int) -> None:
    """The changes put together by reason, the most common one first."""
    click.echo("")
    click.echo(click.style(f"{title}: {len(changes)}", bold=True))
    judged = [c.item.should for c in changes if c.item.should is not None]
    if judged:
        blocked = changes[0].blocked
        fine = sum(should is blocked for should in judged)
        click.echo(f"  right for {fine}, wrong for {len(judged) - fine}, going by what a person "
                   "said about them")
    groups: dict[tuple[str, str], list[Change]] = {}
    for change in changes:
        groups.setdefault((change.rule, change.why), []).append(change)
    for (rule, why), found in sorted(groups.items(), key=lambda g: -len(g[1])):
        click.echo(f"  {len(found)} because {why}" + (f"  (rule {rule})" if rule else ""))
        for change in found[:show]:
            click.echo(f"      {change.item.id:<8} {change.item.title[:70]}")
        if len(found) > show:
            click.echo(f"      and {len(found) - show} more")


@main.command(name="preview")
@click.argument("before")
@click.argument("after")
@click.option("-i", "--items", required=True, help="CSV with your items, one in each row.",
              type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--should", default="", metavar="COLUMN",
              help="Column that says, yes or no, whether an item should be blocked.")
@click.option("--allow-list", is_flag=True,
              help="A match lets an item through, instead of blocking it.")
@click.option("--ok-blocked", default=0, metavar="N", help="Accept up to N newly blocked.")
@click.option("--ok-through", default=0, metavar="N", help="Accept up to N newly let through.")
@click.option("--show", default=3, show_default=True, help="Examples for each reason.")
@click.option("-o", "--output", type=click.Path(dir_okay=False, path_type=Path),
              help="Write every changed item to this CSV.")
def preview_command(before: str, after: str, items: Path, should: str, allow_list: bool,
                    ok_blocked: int, ok_through: int, show: int, output: Path | None) -> None:
    """
    What will this rule change do before it goes live?

    BEFORE and AFTER are rules, or CSV or JSON files of rules. Shows which of your items would
    newly be blocked and which newly let through, and which words decide it.

    Exits 1 when more items change than you accept, and 2 when something cannot be read.
    """
    try:
        result = preview(read_rules(before), read_rules(after), read_items(items, should))
    except (OSError, ValueError) as error:
        click.echo(f"Error: {error}", err=True)
        sys.exit(2)

    if allow_list:  # a match is good news here: turn both the words and the judgement round
        result.before, result.after = result.items - result.before, result.items - result.after
        result.changes = [dataclasses.replace(c, blocked=not c.blocked) for c in result.changes]
    blocked, through = result.of(True), result.of(False)
    click.echo(f"{_plural(result.items, 'item')} checked. This change would treat "
               f"{len(result.changes) or 'none'} of them differently.")
    click.echo(f"Blocked today: {result.before}. Blocked after the change: {result.after}.")
    if blocked:
        _show_changes("Newly blocked", blocked, show)
    if through:
        _show_changes("Newly let through", through, show)
    if result.unseen:
        click.echo("")
        click.echo(f"None of your items has: {', '.join(result.unseen)}")
        click.echo("So this says nothing about items that do.")
    if output:
        write_changes(result, output)
        click.echo(f"\nwrote {output}")
    if len(blocked) > ok_blocked or len(through) > ok_through:
        sys.exit(1)


@main.command()
def doctor() -> None:
    """Report which providers this machine can use, and what the grammar accepts."""
    settings = Settings()

    click.echo("providers (a model is only asked about a rule the parser cannot read)")
    for name, (ready, reason) in sorted(availability().items()):
        if ready:
            click.echo(f"  {name:<10}" + click.style("available", fg="green"))
        else:
            click.echo(f"  {name:<10}" + click.style("unavailable", fg="yellow") + f"  {reason}")

    click.echo("")
    click.echo("grammar, loosest precedence first")
    click.echo("  OR         a OR b, a || b")
    click.echo("  AND        a AND b, a && b, and adjacent terms (implicit AND)")
    click.echo("  NOT        NOT a, !a, -a")
    click.echo('  atom       knife, "butter knife", category:kitchen, tit*, ( ... )')

    click.echo("")
    click.echo("polarity")
    for polarity, meaning in (
        (Polarity.REQUIRED, "must be present   e.g. a in `a AND b`"),
        (Polarity.OPTIONAL, "one alternative   e.g. a in `a OR b`"),
        (Polarity.EXCLUDED, "must be absent    e.g. a in `NOT a`"),
        (Polarity.CONDITIONAL, "negated in a combination only, e.g. a in `NOT (a AND b)`"),
    ):
        click.echo(f"  {click.style(polarity.value, fg=_POLARITY_COLOUR[polarity]):<22}{meaning}")

    click.echo("")
    click.echo(f"{'settings':<12}provider={settings.provider} format={settings.output_format}")
    click.echo("")
    click.echo("NOT distributes by De Morgan: NOT (a OR b) excludes both terms,")
    click.echo("NOT (a AND b) excludes only the combination.")


__all__ = ["main"]
