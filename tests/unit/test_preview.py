"""`preview`: which of your own items a rule change would block or let through."""

import random
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from key_extract.cli import main
from key_extract.preview import because, matches, preview, read_items, read_rules, say, words
from key_extract.syntax.nodes import And, Not, Or, Term
from key_extract.syntax.parser import parse

ROOT = Path(__file__).parents[2]
LISTINGS = ROOT / "examples" / "listings.csv"
BEFORE = "(knife OR dagger) AND NOT butter"
AFTER = "(knife OR dagger OR blade OR machete) AND NOT (butter OR cheese OR toy)"


def items(tmp_path, *rows, head="id,title,brand"):
    path = tmp_path / "items.csv"
    path.write_text("\n".join([head, *rows]) + "\n", encoding="utf-8")
    return path


def run(*args):
    return CliRunner().invoke(main, ["preview", *map(str, args)])


class TestMatching:
    @pytest.mark.parametrize(("rule", "hit"), [
        ("knife", True), ("KNIFE", True), ("kni", False), ("kni*", True), ("knives", False),
        ('"butter knife"', True), ('"knife butter"', False), ('"butter kn"*', True),
        ("brand:acme", True), ("title:acme", False), ("non-stick", True), ("acme-red", False),
        ("knife AND NOT butter", False), ("NOT fork", True), ('"stick acme"', False),
        ("caf\u00e9", True), ("cafe", False),
    ])
    def test_what_a_keyword_finds(self, tmp_path, rule, hit):
        [item] = read_items(items(tmp_path, "1,Butter  Knife (red) caf\u00e9 non-stick,Acme"))
        assert matches(parse(rule), item) is hit

    def test_against_a_real_search_engine(self):
        """3,000 random rules on random texts, compared with SQLite's own full-text search."""
        rng = random.Random(9)
        vocabulary = ["knife", "knives", "knit", "butter", "toy", "blade", "bl"]
        base = sqlite3.connect(":memory:")
        base.execute("create virtual table t using fts5(title, brand, every)")
        rows = [(" ".join(rng.choices(vocabulary, k=rng.randrange(6))), rng.choice(vocabulary))
                for _ in range(150)]
        base.executemany("insert into t values (?, ?, 'every')", rows)
        things = [type("I", (), {"texts": {"title": f" {words(a)} ", "brand": f" {words(b)} "}})()
                  for a, b in rows]

        def grow(depth):
            pick = rng.random()
            if depth == 0 or pick < 0.3:
                text = " ".join(rng.choices(vocabulary, k=rng.choice([1, 1, 2])))
                return Term(text[:rng.randrange(2, 9)] if " " not in text else text,
                            rng.choice(["", "", "title", "brand"]), " " in text, rng.random() < 0.3)
            if pick < 0.5:
                return Not(grow(depth - 1))
            kind = And if pick < 0.75 else Or
            return kind(tuple(grow(depth - 1) for _ in range(rng.choice([2, 3]))))

        def query(node):
            if isinstance(node, Term):
                column = node.field or "{title brand}"
                return f'({column} : "{node.surface}"{" *" if node.wildcard else ""})'
            if isinstance(node, Not):
                return f"(every : every NOT {query(node.operand)})"
            word = " AND " if isinstance(node, And) else " OR "
            return "(" + word.join(query(child) for child in node.children()) + ")"

        hits = 0
        for _ in range(3000):
            tree = grow(3)
            theirs = {n for (n,) in base.execute("select rowid from t where t match ?",
                                                 (query(tree),))}
            ours = {n for n, item in enumerate(things, start=1) if matches(tree, item)}
            assert ours == theirs, str(tree)
            hits += 0 < len(ours) < len(rows)
        assert hits > 1500


class TestTheReason:
    def test_the_words_given_settle_it(self, tmp_path):
        """Whatever the other keywords do, the reason alone leads to the same result."""
        rng = random.Random(10)
        names = ["a", "b", "c", "d", "e"]

        def grow(depth):
            if depth == 0 or rng.random() < 0.3:
                return Term(rng.choice(names))
            if rng.random() < 0.3:
                return Not(grow(depth - 1))
            return rng.choice([And, Or])((grow(depth - 1), grow(depth - 1)))

        def holding(present):
            return type("I", (), {"texts": {"t": f" {' '.join(present)} "}})()

        for _ in range(500):
            tree, present = grow(3), {n for n in names if rng.random() < 0.5}
            fixed = dict((name, has) for has, name in because(tree, holding(present)))
            for number in range(32):
                other = {n for i, n in enumerate(names)
                         if fixed.get(n, bool(number >> i & 1))}
                assert matches(tree, holding(other)) is matches(tree, holding(present)), str(tree)

    def test_in_words(self):
        assert say([(True, "a"), (False, "b"), (False, "c")]) == "it has a and doesn't have b or c"
        assert say([(False, "b")]) == "it doesn't have b"


class TestRuleSets:
    def test_blocked_by_another_rule_is_no_change(self, tmp_path):
        found = read_items(items(tmp_path, "1,toy knife,x", "2,toy gun,x", "3,knife,x"))
        (tmp_path / "a.csv").write_text("id,expression\nR1,knife\nR2,gun\n")
        (tmp_path / "b.csv").write_text("id,expression\nR1,knife AND NOT toy\nR3,toy AND knife\n")
        got = preview(read_rules(str(tmp_path / "a.csv")), read_rules(str(tmp_path / "b.csv")),
                      found)
        assert [(c.item.id, c.blocked, c.rule, c.why) for c in got.changes] == [
            ("2", False, "R2", "the rule that caught it is gone")]


class TestTheCommand:
    def test_the_example(self, tmp_path):
        out = tmp_path / "changed.csv"
        got = run(BEFORE, AFTER, "-i", LISTINGS, "--should", "weapon", "-o", out)
        assert got.exit_code == 1
        for line in ("400 items checked. This change would treat 91 of them differently.",
                     "Newly blocked: 63", "right for 12, wrong for 51",
                     "Newly let through: 28", "right for 17, wrong for 11"):
            assert line in got.output, line
        assert len(out.read_text(encoding="utf-8").splitlines()) == 92

    def test_exit_codes(self):
        assert run(BEFORE, "NOT butter AND (dagger OR knife)", "-i", LISTINGS).exit_code == 0
        assert run(BEFORE, AFTER, "-i", LISTINGS, "--ok-blocked", 63,
                   "--ok-through", 28).exit_code == 0
        assert run(BEFORE, AFTER, "-i", LISTINGS, "--ok-blocked", 62,
                   "--ok-through", 28).exit_code == 1

    def test_an_allow_list_turns_it_round(self):
        got = run(BEFORE, AFTER, "-i", LISTINGS, "--allow-list")
        assert "Newly blocked: 28" in got.output and "Newly let through: 63" in got.output
        assert "Blocked today: 350. Blocked after the change: 315." in got.output

    def test_a_keyword_no_item_has_is_named(self):
        got = run("knife", "knife OR sword", "-i", LISTINGS)
        assert got.exit_code == 0
        assert "None of your items has: sword" in got.output

    @pytest.mark.parametrize(("rule", "says"), [
        ("knife AND (", "Error:"), ("colour:red", "a column 'colour'"),
        ('"++"', "no letter or number"), ("missing.csv", "not found"),
    ])
    def test_what_cannot_be_read_exits_2(self, rule, says):
        got = run("knife", rule, "-i", LISTINGS)
        assert got.exit_code == 2 and says in got.output, got.output

    def test_bad_items(self, tmp_path):
        for path, extra, says in (
            (items(tmp_path, head="id,title"), (), "no items"),
            (LISTINGS, ("--should", "nope"), "no column 'nope'"),
            (LISTINGS, ("--should", "category"), "must be yes or no"),
        ):
            got = run("a", "b", "-i", path, *extra)
            assert got.exit_code == 2 and says in got.output, got.output

    def test_the_example_file_is_what_the_script_writes(self):
        before = LISTINGS.read_bytes()
        subprocess.run([sys.executable, str(ROOT / "examples" / "make.py")], check=True)
        assert before == LISTINGS.read_bytes()
