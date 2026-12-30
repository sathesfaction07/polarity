"""What will this rule change do before it goes live?

`diff` says what a change means. This says what it does to your own items: which would newly be
blocked, which would newly be let through, and which words decide it.

A rule set blocks an item when any of its rules matches it. Matching is done on whole words, in
any column, without regard to capitals. `"butter knife"` needs both words next to each other,
`tit*` finds titanium, and `brand:acme` looks in the column brand only.
"""

from __future__ import annotations

import csv
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .io import load_expressions
from .syntax.nodes import And, Node, Not, Term, terms
from .syntax.parser import ParseError, parse
from .syntax.tokens import TokenizeError
from .text import normalize

YES, NO = {"yes", "y", "true", "1", "block"}, {"no", "n", "false", "0", "allow"}


def words(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", normalize(text)))


@dataclass(frozen=True)
class Item:
    id: str
    title: str
    """What to show a person: the first column that isn't the id."""
    texts: Mapping[str, str]
    """Column -> its words, with a space on both sides."""
    should: bool | None = None
    """Whether a person says it should be blocked. None: nobody said."""


@dataclass(frozen=True)
class Rule:
    id: str
    text: str
    tree: Node


def _needle(term: Term) -> str:
    found = words(term.surface)
    if not found:
        raise ValueError(f"{term} has no letter or number in it, so no item can contain it")
    return f" {found}" if term.wildcard else f" {found} "


def contains(term: Term, item: Item) -> bool:
    needle = _needle(term)
    if term.field:
        return needle in item.texts[normalize(term.field)]
    return any(needle in text for text in item.texts.values())


def matches(node: Node, item: Item) -> bool:
    if isinstance(node, Term):
        return contains(node, item)
    if isinstance(node, Not):
        return not matches(node.operand, item)
    results = (matches(child, item) for child in node.children())
    return all(results) if isinstance(node, And) else any(results)


def because(node: Node, item: Item) -> list[tuple[bool, str]]:
    """The keywords that settle it: (is in the item, keyword). The others could be anything."""
    if isinstance(node, Term):
        return [(contains(node, item), str(node))]
    if isinstance(node, Not):
        return because(node.operand, item)
    result = matches(node, item)
    children = node.children()
    if result is isinstance(node, And):  # all of them were needed
        found = [reason for child in children for reason in because(child, item)]
    else:  # any one is enough, so the one with the shortest story
        found = min((because(child, item) for child in children
                     if matches(child, item) is result), key=len)
    return list(dict.fromkeys(found))


def say(reasons: list[tuple[bool, str]]) -> str:
    has = [name for present, name in reasons if present]
    lacks = [name for present, name in reasons if not present]
    parts = []
    if has:
        parts.append("it has " + " and ".join(has))
    if lacks:
        parts.append(("it" if not has else "") + (" " if not has else "")
                     + "doesn't have " + " or ".join(lacks))
    return " and ".join(parts)


# -- reading -------------------------------------------------------------------------------------


def read_rules(given: str) -> list[Rule]:
    """A rule as it is, or a CSV or JSON file of rules."""
    pairs = [("", given)]
    if given.lower().endswith((".csv", ".json")):
        skipped: list[str] = []
        pairs = load_expressions(Path(given), skipped)
        if skipped:
            raise ValueError(f"{given}: no rule in {', '.join(skipped[:5])}")
        if not pairs:
            raise ValueError(f"{given}: no rules")
    out, seen = [], set()
    for name, text in pairs:
        if name in seen:
            raise ValueError(f"{given}: two rules are called {name}")
        seen.add(name)
        try:
            tree = parse(text)
        except (ParseError, TokenizeError) as error:
            raise ValueError(f"{name + ': ' if name else ''}{error}") from None
        for term in terms(tree):
            _needle(term)
        out.append(Rule(name, text, tree))
    return out


def read_items(path: Path, should: str = "") -> list[Item]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        columns = [c for c in reader.fieldnames or () if c]
        if should and should not in columns:
            raise ValueError(f"{path.name}: no column {should!r} (found: {', '.join(columns)})")
        shown = [c for c in columns if normalize(c) != "id" and c != should]
        if not shown:
            raise ValueError(f"{path.name}: no column with text")
        items = []
        for number, row in enumerate(reader, start=1):
            texts = {normalize(c): f" {words(row[c] or '')} " for c in shown}
            named = next((row[c] for c in columns if normalize(c) == "id"), "") or f"row {number}"
            answer = normalize(row[should] or "") if should else ""
            if answer and answer not in YES | NO:
                raise ValueError(f"{path.name}, {named}: {should} must be yes or no, "
                                 f"not {answer!r}")
            items.append(Item(named, " ".join((row[shown[0]] or "").split()), texts,
                              answer in YES if answer else None))
    if not items:
        raise ValueError(f"{path.name}: no items")
    return items


def _check_columns(rules: Iterable[Rule], items: list[Item]) -> None:
    known = items[0].texts
    for rule in rules:
        for term in terms(rule.tree):
            if term.field and normalize(term.field) not in known:
                raise ValueError(f"{term} asks for a column {term.field!r}, and your items have: "
                                 f"{', '.join(known)}")


# -- the preview ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Change:
    item: Item
    blocked: bool
    """True: newly blocked. False: newly let through."""
    rule: str
    why: str


@dataclass
class Preview:
    items: int
    before: int
    after: int
    changes: list[Change] = field(default_factory=list)
    unseen: list[str] = field(default_factory=list)
    """Keywords that no item contains. What they would do can't be shown with these items."""

    def of(self, blocked: bool) -> list[Change]:
        return [c for c in self.changes if c.blocked is blocked]


def _let_through(item: Item, before: list[Rule], after: list[Rule]) -> tuple[str, str]:
    """Which rule used to catch it, and why its new version doesn't."""
    old = next(rule for rule in before if matches(rule.tree, item))
    new = next((rule for rule in after if rule.id == old.id), None)
    if new is None:
        return old.id, "the rule that caught it is gone"
    return old.id, say(because(new.tree, item))


def preview(before: list[Rule], after: list[Rule], items: list[Item]) -> Preview:
    _check_columns([*before, *after], items)
    result = Preview(len(items), 0, 0)
    for item in items:
        was = any(matches(rule.tree, item) for rule in before)
        now = next((rule for rule in after if matches(rule.tree, item)), None)
        result.before += was
        result.after += now is not None
        if was and now is None:
            result.changes.append(Change(item, False, *_let_through(item, before, after)))
        elif now and not was:
            result.changes.append(Change(item, True, now.id, say(because(now.tree, item))))
    all_terms = {str(t): t for rule in [*before, *after] for t in terms(rule.tree)}
    result.unseen = [name for name, term in all_terms.items()
                     if not any(contains(term, item) for item in items)]
    return result


def write_changes(result: Preview, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        out = csv.writer(handle, lineterminator="\n")
        out.writerow(["id", "title", "change", "rule", "because", "should_be_blocked"])
        for c in result.changes:
            should = "" if c.item.should is None else "yes" if c.item.should else "no"
            out.writerow([c.item.id, c.item.title,
                          "newly blocked" if c.blocked else "newly let through",
                          c.rule, c.why, should])
