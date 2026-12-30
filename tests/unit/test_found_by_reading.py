"""Faults found by reading the code and using it, after every other test had passed."""

from __future__ import annotations

import csv
import json
from itertools import product

import pytest
from click.testing import CliRunner

from key_extract import cli
from key_extract.core.diff import diff_expressions
from key_extract.core.extract import extract
from key_extract.io import load_expressions
from key_extract.models import Extraction, Polarity
from key_extract.providers.base import Provider
from key_extract.providers.llm import GeminiProvider
from key_extract.syntax.parser import parse
from tests.conftest import evaluate, generated_expressions, truth_table

RANDOM = generated_expressions(400, seed=4711)


def run(*args: str):
    return CliRunner().invoke(cli.main, list(args))


class TestExact:
    @pytest.mark.parametrize("expression", RANDOM[:200])
    def test_every_label_equals_the_truth_table(self, expression):
        truth, _ = truth_table(parse(expression))
        found = extract(expression)
        assert found.can_match is (truth is not None)
        if truth is None:
            assert found.impossible
            return
        for keyword in found.keywords:
            strong = {Polarity.REQUIRED: "REQUIRED", Polarity.EXCLUDED: "EXCLUDED"}
            assert strong.get(keyword.polarity, "VARIES") == truth[keyword.surface]

    @pytest.mark.parametrize("pair", list(zip(RANDOM[::2], RANDOM[1::2], strict=True)))
    def test_the_comparison_equals_the_truth_table(self, pair):
        left, right = map(parse, pair)
        cases = [
            {n for n, on in zip("abcd", bits, strict=True) if on}
            for bits in product([False, True], repeat=4)
        ]
        outcomes = [(evaluate(left, case), evaluate(right, case)) for case in cases]
        found = diff_expressions(*pair)
        assert found.same_meaning is all(old == new for old, new in outcomes)
        assert bool(found.newly_matches) is ((False, True) in outcomes)
        assert bool(found.no_longer_matches) is ((True, False) in outcomes)
        for text, wanted in ((found.newly_matches, (False, True)),
                             (found.no_longer_matches, (True, False))):
            if text:
                named = text.split(" and without ")[0].removeprefix("with ")
                present = set() if named == "none of them" else set(named.split(", "))
                assert (evaluate(left, present), evaluate(right, present)) == wanted

    def test_a_rule_that_can_never_match_without_one_word_contradicting_itself(self):
        found = extract("(a OR b) AND NOT a AND NOT b")
        assert found.impossible
        assert run("extract", "(a OR b) AND NOT a AND NOT b").exit_code == 1

    def test_a_keyword_that_does_nothing_is_named(self):
        assert extract("(a AND b) OR a").no_effect == ["b"]
        assert extract("a OR NOT a").matches_everything

    def test_twenty_keywords_are_exact_and_more_are_said_not_to_be(self):
        rule = " AND ".join(f"k{i}" for i in range(20))
        assert extract(rule).can_match is True
        assert extract(rule + " AND extra").can_match is None
        assert diff_expressions(rule, rule + " AND extra").same_meaning is None
        assert run("diff", rule, rule + " AND extra").exit_code == 1


class TestWildcards:
    def test_adding_a_star_is_a_change(self):
        found = diff_expressions("knife", "knife*")
        assert found.changes
        assert found.newly_matches == "with knife* and without knife"

    def test_the_word_and_its_star_do_not_contradict(self):
        assert not extract("tit* AND NOT tit").impossible
        assert extract("tit AND NOT tit*").impossible

    def test_a_quoted_star_is_not_a_wildcard(self):
        assert diff_expressions('"tit*"', "tit*").same_meaning is False

    @pytest.mark.parametrize("rule", ["*", "kn*fe", "*knife"])
    def test_a_star_that_would_not_work_is_refused(self, rule):
        assert not extract(rule).ok


class TestWhatPeoplePaste:
    @pytest.mark.parametrize("rule, meant", [
        ("knife&&blade", "knife AND blade"),
        ("knife||blade", "knife OR blade"),
        ("knife -butter", "knife AND NOT butter"),
        ('knife -"butter knife"', 'knife AND NOT "butter knife"'),
        ("+knife", "knife"),
        ("\u201cbutter knife\u201d OR blade", '"butter knife" OR blade'),
    ])
    def test_it_means_what_was_meant(self, rule, meant):
        assert diff_expressions(rule, meant).same_meaning is True

    @pytest.mark.parametrize("rule", [
        "a XOR b", "a NEAR/5 b", "a, b", "a | b", "a & b", "a|b", '""', "a - b", "title:x,",
    ])
    def test_what_this_language_does_not_have_is_an_error_not_a_keyword(self, rule):
        assert not extract(rule).ok

    @pytest.mark.parametrize("word", ["H&M", "-20C", "well-known", "24/7", "C++", "xor"])
    def test_names_and_numbers_still_pass(self, word):
        assert [k.surface for k in extract(word).keywords] == [word]

    def test_a_group_after_a_field_says_what_to_write(self):
        assert "title:a OR title:b" in extract("title:(x OR y)").error

    def test_deep_nesting_is_an_error_not_a_crash(self):
        assert "levels deep" in extract("(" * 3000 + "a" + ")" * 3000).error
        assert "levels deep" in extract("NOT " * 3000 + "a").error


class TestDiffMeaning:
    @pytest.mark.parametrize("before, after", [
        ("a AND b", "b AND a"), ("NOT (a OR b)", "NOT a AND NOT b"),
        ("Category:x", "category:x"), ("a", "(a AND b) OR a"),
    ])
    def test_the_same_rule_written_differently_passes_the_gate(self, before, after):
        done = run("diff", before, after)
        assert done.exit_code == 0
        assert "same meaning" in done.output

    def test_a_note_does_not_claim_what_is_untrue(self):
        # a stays mandatory here. It used to say "no longer mandatory" for a as well.
        found = diff_expressions("a AND b", "(a AND b) OR a")
        assert [change.keyword for change in found.changes] == ["b"]

    def test_a_rule_that_cannot_be_read_has_its_own_exit_code(self):
        assert run("diff", "a(", "b").exit_code == 2


class Model(Provider):
    name = "gemini"

    def __init__(self, answer: Extraction | None) -> None:
        self.answer, self.asked = answer, []

    def extract(self, expression):
        self.asked.append(expression)
        return self.answer


class TestTheModelIsTheLastResort:
    def test_it_is_not_asked_about_a_rule_the_parser_reads(self, monkeypatch):
        model = Model(None)
        monkeypatch.setattr(cli, "get_provider", lambda *_: model)
        assert run("extract", "a AND b", "--provider", "gemini").exit_code == 0
        assert model.asked == []

    def test_it_is_asked_about_one_the_parser_refuses(self, monkeypatch):
        model = Model(None)
        monkeypatch.setattr(cli, "get_provider", lambda *_: model)
        done = run("extract", "a XOR b", "--provider", "gemini")
        assert model.asked == ["a XOR b"]
        assert "XOR is not an operator" in done.output

    def test_a_keyword_it_made_up_is_refused(self, monkeypatch):
        answer = {"keywords": [{"surface": "sword", "polarity": "required"}]}
        monkeypatch.setattr(GeminiProvider, "_complete", lambda *_: json.dumps(answer))
        assert GeminiProvider("m").extract("knife XOR blade") is None

    def test_a_missing_package_is_one_line_for_a_file_too(self, tmp_path, monkeypatch):
        monkeypatch.setitem(__import__("sys").modules, "boto3", None)
        path = tmp_path / "r.csv"
        path.write_text("id,expression\n1,a\n")
        done = run("extract", "-i", str(path), "--provider", "bedrock", "-o", str(tmp_path))
        assert done.exit_code == 1
        assert "boto3 is not installed" in done.output


class TestFiles:
    def test_the_id_is_in_every_output(self, tmp_path):
        path = tmp_path / "r.csv"
        path.write_text("id,expression\nR-7,knife\nR-8,\n")
        done = run("extract", "-i", str(path), "-o", str(tmp_path / "out"))
        assert "skipped, no expression: R-8" in done.output
        with (tmp_path / "out" / "keywords.csv").open() as handle:
            assert next(csv.DictReader(handle))["id"] == "R-7"
        report = json.loads((tmp_path / "out" / "full_report.json").read_text())
        assert report["results"][0]["id"] == "R-7"

    def test_a_missing_column_is_named(self, tmp_path):
        path = tmp_path / "r.csv"
        path.write_text("id,rule\n1,knife\n")
        with pytest.raises(ValueError, match="no column named 'expression'.*id, rule"):
            load_expressions(path)

    def test_text_that_starts_with_equals_is_not_run_by_excel(self, tmp_path):
        openpyxl = pytest.importorskip("openpyxl")
        path = tmp_path / "r.json"
        path.write_text(json.dumps(["=1+1"]))
        run("extract", "-i", str(path), "-o", str(tmp_path), "-f", "excel")
        sheet = openpyxl.load_workbook(tmp_path / "keywords.xlsx").active
        assert sheet["B2"].data_type == "s"

    def test_a_bad_setting_is_named(self, monkeypatch):
        monkeypatch.setenv("KE_OUTPUT_FORMAT", "pdf")
        done = run("doctor")
        assert done.exit_code == 1
        assert "KE_OUTPUT_FORMAT" in done.output
