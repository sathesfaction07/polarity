"""What a rule means, worked out completely instead of read off its shape.

Every combination of keywords present and absent is one bit of a Python integer, so a rule over
twenty keywords is a number of a million bits, and AND, OR and NOT are single operations on it.
That is what makes the complete answer affordable. Above `LIMIT` keywords the answer is "not
known", never a guess.

Keywords count as independent, with one exception: a text containing `titanium` always contains
`tit*`. That a text with "butter knife" also contains knife is NOT known here.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..syntax.nodes import And, Node, Not, Term
from ..text import identity

LIMIT = 20

Key = tuple[str, str]


def key_of(term: Term) -> Key:
    """Identity of a keyword: `tit` and `tit*` are different ones."""
    return identity(term.field, term.surface, term.wildcard)


class Space:
    """All combinations of a set of keywords that can occur together."""

    def __init__(self, *trees: Node) -> None:
        found: dict[Key, bool] = {}
        for tree in trees:
            for node in tree.walk():
                if isinstance(node, Term):
                    found[key_of(node)] = node.wildcard
        self.keys = list(found)
        self.full = (1 << (1 << len(self.keys))) - 1
        self.columns = {key: self._column(place) for place, key in enumerate(self.keys)}
        self.possible = self.full
        for (field, text), wildcard in found.items():
            if not wildcard:
                continue
            for other in self.keys:
                if other != (field, text) and other[0] == field and other[1].startswith(text[:-1]):
                    self.possible &= ~self.columns[other] | self.columns[(field, text)]

    def _column(self, place: int) -> int:
        """The combinations that contain keyword number `place`: 0110 0110 ... by doubling."""
        half = 1 << place
        pattern, width = ((1 << half) - 1) << half, half * 2
        while width < 1 << len(self.keys):
            pattern |= pattern << width
            width *= 2
        return pattern

    def matches(self, node: Node) -> int:
        """The combinations a rule matches."""
        return self._matches(node) & self.possible

    def _matches(self, node: Node) -> int:
        if isinstance(node, Term):
            return self.columns[key_of(node)]
        if isinstance(node, Not):
            return self.full & ~self._matches(node.operand)
        tables = [self._matches(child) for child in node.children()]
        result = tables[0]
        for table in tables[1:]:
            result = result & table if isinstance(node, And) else result | table
        return result

    def matters(self, key: Key, table: int) -> bool:
        """Whether adding this keyword to any text changes the outcome."""
        shift = 1 << self.keys.index(key)
        column = self.columns[key]
        with_it = (table & column) >> shift
        both_possible = (self.possible & column) >> shift & self.possible & ~column
        return bool((with_it ^ table) & both_possible)

    def example(self, table: int) -> tuple[list[Key], list[Key]] | None:
        """The simplest text in the table: keywords it has, and ones it must not have."""
        if not table:
            return None
        index = (table & -table).bit_length() - 1
        for place in range(len(self.keys)):
            fewer = index & ~(1 << place)
            if fewer != index and table >> fewer & 1:
                index = fewer
        present = [key for place, key in enumerate(self.keys) if index >> place & 1]
        without = [
            key for place, key in enumerate(self.keys)
            if not index >> place & 1
            and self.possible >> (index | 1 << place) & 1
            and not table >> (index | 1 << place) & 1
        ]
        return present, without


def space_for(*trees: Node) -> Space | None:
    """None when there are too many keywords to work it out."""
    keys = {key_of(node) for tree in trees for node in tree.walk() if isinstance(node, Term)}
    return Space(*trees) if len(keys) <= LIMIT else None


@dataclass(frozen=True)
class Meaning:
    can_match: bool
    matches_everything: bool
    required: frozenset[Key]
    excluded: frozenset[Key]
    no_effect: tuple[Key, ...]


def meaning(tree: Node) -> Meaning | None:
    space = space_for(tree)
    if space is None:
        return None
    table = space.matches(tree)
    if not table:
        return Meaning(False, False, frozenset(), frozenset(), ())
    return Meaning(
        can_match=True,
        matches_everything=table == space.possible,
        required=frozenset(k for k in space.keys if not table & ~space.columns[k]),
        excluded=frozenset(k for k in space.keys if not table & space.columns[k]),
        no_effect=tuple(k for k in space.keys if not space.matters(k, table)),
    )
