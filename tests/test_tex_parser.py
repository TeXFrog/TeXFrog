"""Tests for texfrog.tex_parser — parsing .tex files with TeXFrog commands."""

from __future__ import annotations

from pathlib import Path

import pytest

from texfrog.tex_parser import (
    find_brace_group,
    find_bracket_group,
    resolve_tag_ranges,
    resolve_tfonly,
    filter_for_game_from_text,
    parse_tex_proof,
    parse_tex_proofs,
    _extract_one_arg,
    _extract_two_args,
    _extract_three_args,
    _extract_opt_two_args,
    _extract_one_plus_opt_two_args,
    _extract_tfsource,
    _extract_texfrog_package_option,
)


# ---------------------------------------------------------------------------
# resolve_tag_ranges
# ---------------------------------------------------------------------------

TAG_LABELS = ["G0", "G1", "Red1", "G2", "G3", "G4", "G5"]


def test_single_label():
    assert resolve_tag_ranges("G1", TAG_LABELS) == frozenset({"G1"})


def test_multiple_labels():
    assert resolve_tag_ranges("G0,G2", TAG_LABELS) == frozenset({"G0", "G2"})


def test_simple_range():
    assert resolve_tag_ranges("G1-G3", TAG_LABELS) == frozenset({"G1", "Red1", "G2", "G3"})


def test_range_spanning_reduction():
    assert resolve_tag_ranges("G0-Red1", TAG_LABELS) == frozenset({"G0", "G1", "Red1"})


def test_range_start_equals_end():
    assert resolve_tag_ranges("G2-G2", TAG_LABELS) == frozenset({"G2"})


def test_range_full_list():
    assert resolve_tag_ranges("G0-G5", TAG_LABELS) == frozenset(TAG_LABELS)


def test_mixed_single_and_range():
    assert resolve_tag_ranges("G0,G3-G5", TAG_LABELS) == frozenset({"G0", "G3", "G4", "G5"})


def test_reversed_range_raises():
    with pytest.raises(ValueError, match="reversed"):
        resolve_tag_ranges("G3-G1", TAG_LABELS)


def test_whitespace_around_tokens():
    assert resolve_tag_ranges(" G0 , G2 ", TAG_LABELS) == frozenset({"G0", "G2"})


def test_unknown_label_accepted_verbatim():
    # Unknown labels are passed through without error (user responsibility)
    result = resolve_tag_ranges("G0,UNKNOWN", TAG_LABELS)
    assert "G0" in result
    assert "UNKNOWN" in result


# ---------------------------------------------------------------------------
# Brace/bracket helpers
# ---------------------------------------------------------------------------


class TestFindBraceGroup:
    def test_simple(self):
        content, end = find_brace_group("{hello}", 0)
        assert content == "hello"
        assert end == 7

    def test_nested(self):
        content, end = find_brace_group("{a{b}c}", 0)
        assert content == "a{b}c"
        assert end == 7

    def test_with_backslash(self):
        content, end = find_brace_group(r"{a\}b}", 0)
        assert content == r"a\}b"
        assert end == 6

    def test_offset(self):
        content, end = find_brace_group("xx{hi}yy", 2)
        assert content == "hi"
        assert end == 6

    def test_not_brace(self):
        with pytest.raises(ValueError, match="Expected '{'"):
            find_brace_group("hello", 0)

    def test_unbalanced(self):
        with pytest.raises(ValueError, match="Unbalanced"):
            find_brace_group("{hello", 0)


class TestFindBracketGroup:
    def test_simple(self):
        content, end = find_bracket_group("[opt]", 0)
        assert content == "opt"
        assert end == 5

    def test_nested(self):
        content, end = find_bracket_group("[a[b]c]", 0)
        assert content == "a[b]c"
        assert end == 7


# ---------------------------------------------------------------------------
# Command extraction
# ---------------------------------------------------------------------------


class TestExtractOneArg:
    def test_simple(self):
        text = r"\tfmacrofile{macros.tex}"
        result = _extract_one_arg(text, "tfmacrofile")
        assert result == ["macros.tex"]

    def test_multiple(self):
        text = r"\tfmacrofile{a.tex} \tfmacrofile{b.tex}"
        result = _extract_one_arg(text, "tfmacrofile")
        assert result == ["a.tex", "b.tex"]

    def test_no_match(self):
        result = _extract_one_arg("no commands here", "tfmacrofile")
        assert result == []

    def test_partial_name_not_matched(self):
        text = r"\tfmacrofilefoo{bar}"
        result = _extract_one_arg(text, "tfmacrofile")
        assert result == []


class TestExtractTexfrogPackageOption:
    def test_cryptocode(self):
        text = r"\usepackage[package=cryptocode]{texfrog}"
        assert _extract_texfrog_package_option(text) == "cryptocode"

    def test_nicodemus(self):
        text = r"\usepackage[package=nicodemus]{texfrog}"
        assert _extract_texfrog_package_option(text) == "nicodemus"

    def test_no_option(self):
        text = r"\usepackage{texfrog}"
        assert _extract_texfrog_package_option(text) is None

    def test_multiple_options(self):
        text = r"\usepackage[other=foo,package=nicodemus]{texfrog}"
        assert _extract_texfrog_package_option(text) == "nicodemus"

    def test_no_package_key(self):
        text = r"\usepackage[other=foo]{texfrog}"
        assert _extract_texfrog_package_option(text) is None


class TestExtractTwoArgs:
    def test_simple(self):
        text = r"\tfgames{s}{G0,G1}"
        result = _extract_two_args(text, "tfgames")
        assert result == [("s", "G0,G1")]

    def test_with_latex_content(self):
        text = r"\tfreduction{s}{Red1}"
        result = _extract_two_args(text, "tfreduction")
        assert result == [("s", "Red1")]


class TestExtractThreeArgs:
    def test_simple(self):
        text = r"\tfgamename{s}{G0}{G_0}"
        result = _extract_three_args(text, "tfgamename")
        assert result == [("s", "G0", "G_0")]

    def test_with_latex_content(self):
        text = r"\tfgamename{s}{Red1}{\mathcal{B}_1}"
        result = _extract_three_args(text, "tfgamename")
        assert result == [("s", "Red1", r"\mathcal{B}_1")]


class TestExtractOptTwoArgs:
    def test_no_opt(self):
        text = r"\tffigure{all}{G0,G1}"
        result = _extract_opt_two_args(text, "tffigure")
        assert result == [(None, "all", "G0,G1")]

    def test_with_opt(self):
        text = r"\tffigure[My Figure]{all}{G0,G1}"
        result = _extract_opt_two_args(text, "tffigure")
        assert result == [("My Figure", "all", "G0,G1")]


class TestExtractOnePlusOptTwoArgs:
    def test_no_opt(self):
        text = r"\tffigure{s}{all}{G0,G1}"
        result = _extract_one_plus_opt_two_args(text, "tffigure")
        assert result == [("s", None, "all", "G0,G1")]

    def test_with_opt(self):
        text = r"\tffigure{s}[My Figure]{all}{G0,G1}"
        result = _extract_one_plus_opt_two_args(text, "tffigure")
        assert result == [("s", "My Figure", "all", "G0,G1")]


# ---------------------------------------------------------------------------
# tfsource extraction
# ---------------------------------------------------------------------------


class TestExtractTfsource:
    def test_simple(self):
        text = r"\begin{tfsource}{myproof}BODY\end{tfsource}"
        result = _extract_tfsource(text)
        assert result == {"myproof": "BODY"}

    def test_multiline(self):
        text = "\\begin{tfsource}{src}\nline1\nline2\n\\end{tfsource}"
        result = _extract_tfsource(text)
        assert "line1\nline2\n" in result["src"]

    def test_unterminated(self):
        text = r"\begin{tfsource}{src}BODY"
        with pytest.raises(ValueError, match="Unterminated"):
            _extract_tfsource(text)


# ---------------------------------------------------------------------------
# resolve_tfonly
# ---------------------------------------------------------------------------


LABELS = ["G0", "G1", "Red1", "G2"]


class TestResolveTfonly:
    def test_matching_game(self):
        src = r"\tfonly{G0}{content for G0}"
        result = resolve_tfonly(src, "G0", LABELS)
        assert result == "content for G0"

    def test_non_matching_game(self):
        src = r"\tfonly{G0}{content for G0}"
        result = resolve_tfonly(src, "G1", LABELS)
        assert result == ""

    def test_bare_text_preserved(self):
        src = "bare text"
        result = resolve_tfonly(src, "G0", LABELS)
        assert result == "bare text"

    def test_mixed(self):
        src = r"before \tfonly{G0}{AAA} middle \tfonly{G1}{BBB} after"
        result = resolve_tfonly(src, "G0", LABELS)
        assert result == "before AAA middle  after"

    def test_range(self):
        src = r"\tfonly{G0-G1}{shared}"
        result_g0 = resolve_tfonly(src, "G0", LABELS)
        result_g1 = resolve_tfonly(src, "G1", LABELS)
        result_g2 = resolve_tfonly(src, "G2", LABELS)
        assert result_g0 == "shared"
        assert result_g1 == "shared"
        assert result_g2 == ""

    def test_comma_list(self):
        src = r"\tfonly{G0,G2}{listed}"
        assert resolve_tfonly(src, "G0", LABELS) == "listed"
        assert resolve_tfonly(src, "G2", LABELS) == "listed"
        assert resolve_tfonly(src, "G1", LABELS) == ""

    def test_nested_braces(self):
        src = r"\tfonly{G0}{y \gets f\{k\}}"
        result = resolve_tfonly(src, "G0", LABELS)
        assert result == r"y \gets f\{k\}"

    def test_multiple_consecutive(self):
        src = (
            r"\tfonly{G0}{Game $G_0$}%"
            "\n"
            r"\tfonly{G1}{Game $G_1$}%"
        )
        result = resolve_tfonly(src, "G0", LABELS)
        assert "Game $G_0$" in result
        assert "Game $G_1$" not in result

    def test_missing_brace_raises(self):
        src = r"\tfonly G0 content"
        with pytest.raises(ValueError, match="Expected '{'"):
            resolve_tfonly(src, "G0", LABELS)

    def test_star_variant_behaves_like_tfonly(self):
        src = r"\tfonly*{G0}{content for G0}"
        assert resolve_tfonly(src, "G0", LABELS) == "content for G0"
        assert resolve_tfonly(src, "G1", LABELS) == ""

    def test_star_variant_mixed(self):
        src = r"\tfonly*{G0}{AAA}\tfonly{G1}{BBB}"
        assert resolve_tfonly(src, "G0", LABELS) == "AAA"
        assert resolve_tfonly(src, "G1", LABELS) == "BBB"

    def test_tffigonly_stripped(self):
        src = r"\tffigonly{Figure title}"
        assert resolve_tfonly(src, "G0", LABELS) == ""

    def test_tffigonly_with_surrounding_text(self):
        src = r"before \tffigonly{hidden} after"
        assert resolve_tfonly(src, "G0", LABELS) == "before  after"

    def test_star_and_tffigonly_combined(self):
        src = (
            r"\tfonly*{G0}{Game $G_0$}%"
            "\n"
            r"\tfonly*{G1}{Game $G_1$}%"
            "\n"
            r"\tffigonly{Games $G_0$--$G_1$}%"
        )
        result = resolve_tfonly(src, "G0", LABELS)
        assert "Game $G_0$" in result
        assert "Game $G_1$" not in result
        assert "Games $G_0$--$G_1$" not in result

    def test_tffigonly_nested_braces(self):
        src = r"\tffigonly{Games $\mathcal{A}$}"
        assert resolve_tfonly(src, "G0", LABELS) == ""


# ---------------------------------------------------------------------------
# filter_for_game_from_text
# ---------------------------------------------------------------------------


class TestFilterForGameFromText:
    def test_basic(self):
        src = (
            "\\begin{pcvstack}\n"
            "  \\tfonly{G0}{line1 \\\\}\n"
            "  common \\\\\n"
            "  \\pcreturn x\n"
            "\\end{pcvstack}"
        )
        lines = filter_for_game_from_text(src, "G0", LABELS)
        # Should contain the resolved content
        joined = "\n".join(lines)
        assert "line1" in joined
        assert "common" in joined

    def test_strips_trailing_separator(self):
        src = "  a \\\\\n  b \\\\"
        lines = filter_for_game_from_text(src, "G0", LABELS)
        # Last non-empty line should NOT end with \\
        non_empty = [l for l in lines if l.strip()]
        if non_empty:
            assert not non_empty[-1].rstrip().endswith("\\\\")


# ---------------------------------------------------------------------------
# parse_tex_proof (integration)
# ---------------------------------------------------------------------------


_PROJECT_ROOT = Path(__file__).resolve().parent.parent


class TestParseTexProof:
    def test_tutorial_cryptocode_quickstart(self):
        tex_path = _PROJECT_ROOT / "examples" / "tutorial-cryptocode-quickstart" / "main.tex"
        proof = parse_tex_proof(tex_path)
        assert proof.package == "cryptocode"
        assert len(proof.games) == 5
        assert proof.games[0].label == "G0"
        assert proof.games[0].latex_name == "G_0"
        assert proof.games[2].label == "Red1"
        assert proof.games[2].reduction is True
        assert proof.games[2].related_games == ["G0", "G1"]
        assert proof.source_text is not None
        assert len(proof.source_text) > 0
        assert proof.macros == ["macros.tex"]

    def test_missing_tfgames_raises(self, tmp_path):
        tex = tmp_path / "bad.tex"
        tex.write_text(
            r"\begin{tfsource}{s}body\end{tfsource}",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match=r"Source 's' has no \\tfgames definition"):
            parse_tex_proof(tex)

    def test_tfsource_in_input_file(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "s.tex").write_text(
            "\\begin{tfsource}{s}\n\\tfonly{G1}{x}\n\\end{tfsource}\n",
            encoding="utf-8",
        )
        (tmp_path / "other.tex").write_text("no source here", encoding="utf-8")
        tex = tmp_path / "main.tex"
        tex.write_text(
            "\\tfgames{s}{G0, G1}\n"
            "% \\input{missing.tex}\n"
            "\\input{other.tex}\n"
            "\\input{src/s}\n",
            encoding="utf-8",
        )
        proof = parse_tex_proof(tex)
        assert [g.label for g in proof.games] == ["G0", "G1"]
        assert "\\tfonly{G1}{x}" in proof.source_text

    _SRC = "\\begin{tfsource}{s}\nfrom %s\n\\end{tfsource}\n"

    @pytest.mark.parametrize("line", [
        "\\input{other}\\input{src}",
        "50\\% \\input{src}",
        "\\input {src}",
        "text \\\\ \\input{src.tex} % \\input{missing}",
    ])
    def test_tfsource_input_found_anywhere_on_line(self, tmp_path, line):
        (tmp_path / "src.tex").write_text(self._SRC % "src", encoding="utf-8")
        (tmp_path / "other.tex").write_text("no source", encoding="utf-8")
        tex = tmp_path / "main.tex"
        tex.write_text("\\tfgames{s}{G0}\n" + line + "\n", encoding="utf-8")
        assert "from src" in parse_tex_proof(tex).source_text

    @pytest.mark.parametrize("line", [
        "% \\input{src}",
        "a \\\\% \\input{src}",  # a line break, then a comment
        "\\input{outer}",  # nested \input files are not followed
        "\\input{missing}",
        "\\inputfoo{src}",
    ])
    def test_tfsource_input_not_followed(self, tmp_path, line):
        (tmp_path / "src.tex").write_text(self._SRC % "src", encoding="utf-8")
        (tmp_path / "outer.tex").write_text("\\input{src}", encoding="utf-8")
        tex = tmp_path / "main.tex"
        tex.write_text("\\tfgames{s}{G0}\n" + line + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match="No .*tfsource.* found"):
            parse_tex_proof(tex)

    def test_input_prefers_tex_extension_like_latex(self, tmp_path):
        (tmp_path / "src").write_text(self._SRC % "bare", encoding="utf-8")
        (tmp_path / "src.tex").write_text(self._SRC % "dottex", encoding="utf-8")
        tex = tmp_path / "main.tex"
        tex.write_text("\\tfgames{s}{G0}\n\\input{src}\n", encoding="utf-8")
        assert "from dottex" in parse_tex_proof(tex).source_text

    def test_tfsource_input_with_crlf_line_endings(self, tmp_path):
        (tmp_path / "src.tex").write_bytes(
            (self._SRC % "src").replace("\n", "\r\n").encode("utf-8"),
        )
        tex = tmp_path / "main.tex"
        tex.write_text("\\tfgames{s}{G0}\n\\input{src}\n", encoding="utf-8")
        assert "\r" not in parse_tex_proof(tex).source_text

    def test_non_utf8_input_without_tfsource_is_harmless(self, tmp_path):
        (tmp_path / "intro.tex").write_bytes("caf\xe9".encode("latin-1"))
        tex = tmp_path / "main.tex"
        tex.write_text(
            "\\tfgames{s}{G0}\n\\input{intro}\n" + self._SRC % "main",
            encoding="utf-8",
        )
        assert "from main" in parse_tex_proof(tex).source_text

    def test_non_utf8_input_with_tfsource_names_the_file(self, tmp_path):
        (tmp_path / "src.tex").write_bytes(
            (self._SRC % "caf\xe9").encode("latin-1"),
        )
        tex = tmp_path / "main.tex"
        tex.write_text("\\tfgames{s}{G0}\n\\input{src}\n", encoding="utf-8")
        with pytest.raises(ValueError, match=r"src\.tex.*UTF-8"):
            parse_tex_proof(tex)

    def test_missing_tfsource_raises(self, tmp_path):
        tex = tmp_path / "bad.tex"
        tex.write_text(r"\tfgames{s}{G0}", encoding="utf-8")
        with pytest.raises(ValueError, match="tfsource"):
            parse_tex_proof(tex)

    def test_unsafe_label_raises(self, tmp_path):
        tex = tmp_path / "bad.tex"
        tex.write_text(
            "\\tfgames{s}{G 0}\n"
            "\\begin{tfsource}{s}body\\end{tfsource}",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="unsafe characters"):
            parse_tex_proof(tex)

    def test_related_games_on_non_reduction_raises(self, tmp_path):
        tex = tmp_path / "bad.tex"
        tex.write_text(
            "\\tfgames{s}{G0, G1}\n"
            "\\tfrelatedgames{s}{G0}{G1}\n"
            "\\begin{tfsource}{s}body\\end{tfsource}",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="not a reduction"):
            parse_tex_proof(tex)

    def test_unknown_related_game_raises(self, tmp_path):
        tex = tmp_path / "bad.tex"
        tex.write_text(
            "\\tfgames{s}{G0, Red1}\n"
            "\\tfreduction{s}{Red1}\n"
            "\\tfrelatedgames{s}{Red1}{G0, G99}\n"
            "\\begin{tfsource}{s}body\\end{tfsource}",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="unknown related game"):
            parse_tex_proof(tex)

    def test_tfrendergame_diff_target_parsed(self, tmp_path):
        tex = tmp_path / "diff.tex"
        tex.write_text(
            "\\tfgames{s}{G0, G1a, G1b}\n"
            "\\begin{tfsource}{s}body\\end{tfsource}\n"
            "\\tfrendergame{s}{G0}\n"
            "\\tfrendergame[diff=G0]{s}{G1a}\n"
            "\\tfrendergame[diff=G0]{s}{G1b}\n",
            encoding="utf-8",
        )
        proof = parse_tex_proof(tex)
        by_label = {g.label: g for g in proof.games}
        assert by_label["G0"].diff_target is None
        assert by_label["G1a"].diff_target == "G0"
        assert by_label["G1b"].diff_target == "G0"

    def test_tfrendergame_without_diff_key_ignored(self, tmp_path):
        tex = tmp_path / "diff.tex"
        tex.write_text(
            "\\tfgames{s}{G0, G1}\n"
            "\\begin{tfsource}{s}body\\end{tfsource}\n"
            "\\tfrendergame[crop=off]{s}{G1}\n",
            encoding="utf-8",
        )
        proof = parse_tex_proof(tex)
        by_label = {g.label: g for g in proof.games}
        assert by_label["G1"].diff_target is None

    def test_tfrendergame_diff_target_unknown_label_warns(self, tmp_path):
        """An unknown target falls back to the default baseline with a warning.

        The scan can't recognize every inactive call, so a stale target must
        not cost the user the whole site.
        """
        tex = tmp_path / "bad.tex"
        tex.write_text(
            "\\tfgames{s}{G0, G1}\n"
            "\\begin{tfsource}{s}body\\end{tfsource}\n"
            "\\tfrendergame[diff=G99]{s}{G1}\n",
            encoding="utf-8",
        )
        proof = parse_tex_proof(tex)
        assert proof.games[1].diff_target is None
        assert any(
            "G99" in w and "not in" in w for w in proof.parse_warnings
        )

    def test_tfrendergame_diff_target_self_reference_recorded_not_fatal(
        self, tmp_path,
    ):
        r"""A self-referential diff= is valid LaTeX, so it must not abort parsing.

        It is meaningless for the HTML viewer, but that is reported as a
        warning by validate_proof() -- the parser records it faithfully.
        """
        tex = tmp_path / "self.tex"
        tex.write_text(
            "\\tfgames{s}{G0, G1}\n"
            "\\begin{tfsource}{s}body\\end{tfsource}\n"
            "\\tfrendergame[diff=G1]{s}{G1}\n",
            encoding="utf-8",
        )
        proof = parse_tex_proof(tex)
        by_label = {g.label: g for g in proof.games}
        assert by_label["G1"].diff_target == "G1"

    def test_tfrendergame_diff_target_on_first_game_recorded_not_fatal(
        self, tmp_path,
    ):
        r"""diff= on the first \tfgames entry compiles under pdflatex.

        The HTML viewer cannot show it (nothing precedes the first game), but
        that is an HTML limitation, not a malformed document.
        """
        tex = tmp_path / "first.tex"
        tex.write_text(
            "\\tfgames{s}{G0, G1}\n"
            "\\begin{tfsource}{s}body\\end{tfsource}\n"
            "\\tfrendergame[diff=G1]{s}{G0}\n",
            encoding="utf-8",
        )
        proof = parse_tex_proof(tex)
        by_label = {g.label: g for g in proof.games}
        assert by_label["G0"].diff_target == "G1"

    def test_tfrendergame_forward_diff_target_recorded_not_fatal(self, tmp_path):
        """A forward (later-in-list) diff target parses without raising."""
        tex = tmp_path / "forward.tex"
        tex.write_text(
            "\\tfgames{s}{G0, G1, G2}\n"
            "\\begin{tfsource}{s}body\\end{tfsource}\n"
            "\\tfrendergame[diff=G2]{s}{G1}\n",
            encoding="utf-8",
        )
        proof = parse_tex_proof(tex)
        by_label = {g.label: g for g in proof.games}
        assert by_label["G1"].diff_target == "G2"

    @pytest.mark.parametrize("targets, expected", [
        (["G2", "G0"], "G2"),  # one hop in the body, cumulative appendix
        (["G0", "G2"], "G2"),
        (["G0", "G1"], "G1"),  # neither is the predecessor: last call wins
        (["G1", "G0"], "G0"),
        (["G2", "G0", "G1"], "G2"),
    ])
    def test_tfrendergame_conflicting_diff_targets(
        self, tmp_path, targets, expected,
    ):
        r"""Conflicting diff= values must not abort; the predecessor wins.

        Each call renders correctly in the PDF; HTML has one SVG per game and
        so can only show one. validate_proof() reports which.
        """
        tex = tmp_path / "conflict.tex"
        tex.write_text(
            "\\tfgames{s}{G0, G1, G2, G3}\n"
            "\\begin{tfsource}{s}body\\end{tfsource}\n"
            + "".join(f"\\tfrendergame[diff={x}]{{s}}{{G3}}\n" for x in targets),
            encoding="utf-8",
        )
        proof = parse_tex_proof(tex)
        assert proof.games[3].diff_target == expected
        (warning,) = proof.parse_warnings
        assert "conflicting" in warning
        assert f"will use '{expected}'" in warning

    def test_conflict_preference_skips_intervening_reduction(self, tmp_path):
        """The preferred target is the viewer's default baseline."""
        tex = tmp_path / "conflict.tex"
        tex.write_text(
            "\\tfgames{s}{G0, G1, R, G2}\n\\tfreduction{s}{R}\n"
            "\\begin{tfsource}{s}body\\end{tfsource}\n"
            "\\tfrendergame[diff=G1]{s}{G2}\n"
            "\\tfrendergame[diff=G0]{s}{G2}\n",
            encoding="utf-8",
        )
        assert parse_tex_proof(tex).games[3].diff_target == "G1"

    def test_unknown_diff_target_does_not_displace_valid_one(self, tmp_path):
        tex = tmp_path / "p.tex"
        tex.write_text(
            self._DIFF_DOC
            + "\\tfrendergame[diff=G0]{s}{G2}\n"
            + "\\tfrendergame[diff=Gold]{s}{G2}\n",
            encoding="utf-8",
        )
        assert parse_tex_proof(tex).games[2].diff_target == "G0"

    @pytest.mark.parametrize("inactive", [
        "\\begin{comment}\n%s\n\\end{comment}",
        "\\begin{filecontents}{x.tex}\n%s\n\\end{filecontents}",
        "\\iffalse %s \\fi",
        "\\iffalse %s \\else shown \\fi",
        "\\lstinline|%s|",
        "\\lstinline[basicstyle=\\small]!%s!",
        "\\end{document}\n%s",
    ])
    def test_tfrendergame_in_inactive_region_ignored(self, tmp_path, inactive):
        tex = tmp_path / "p.tex"
        tex.write_text(
            self._DIFF_DOC + "\\tfrendergame[diff=G0]{s}{G2}\n"
            + inactive.replace("%s", "\\tfrendergame[diff=Gold]{s}{G2}") + "\n",
            encoding="utf-8",
        )
        proof = parse_tex_proof(tex)
        assert proof.games[2].diff_target == "G0"
        assert proof.parse_warnings == []

    @pytest.mark.parametrize("live", [
        "\\iffalse x \\else %s \\fi",
        "\\iffalse x \\fi %s",
        "\\let\\ifdraft\\iffalse\n%s\n\\ifdraft x\\fi",
        "\\let\\ifdraft=\\iffalse\n%s\n\\ifdraft x\\fi",
        "\\begin{comment}x\\end{comment}%s",
    ])
    def test_tfrendergame_next_to_inactive_region_still_seen(
        self, tmp_path, live,
    ):
        tex = tmp_path / "p.tex"
        tex.write_text(
            self._DIFF_DOC
            + live.replace("%s", "\\tfrendergame[diff=G0]{s}{G2}") + "\n",
            encoding="utf-8",
        )
        assert parse_tex_proof(tex).games[2].diff_target == "G0"

    @pytest.mark.parametrize("call", [
        "\\tfrendergame[diff=#1]{s}{G2}",
        "\\tfrendergame[diff=G0]{s}{#1}",
        "\\tfrendergame[diff=G0]{#1}{G2}",
    ])
    def test_tfrendergame_with_macro_parameter_ignored(self, tmp_path, call):
        """A wrapper macro's definition is not a render call."""
        tex = tmp_path / "p.tex"
        tex.write_text(
            "\\newcommand{\\cmp}[1]{" + call + "}\n" + self._DIFF_DOC,
            encoding="utf-8",
        )
        proof = parse_tex_proof(tex)
        assert proof.games[2].diff_target is None
        assert proof.parse_warnings == []

    def test_tfrendergame_diff_in_comment_ignored(self, tmp_path):
        r"""A commented-out \tfrendergame must not contribute a diff target.

        pdflatex ignores everything after an unescaped %, so the parser must
        too -- otherwise commenting out a render call changes the build.
        """
        tex = tmp_path / "comment.tex"
        tex.write_text(
            "\\tfgames{s}{G0, G1, G2}\n"
            "\\begin{tfsource}{s}body\\end{tfsource}\n"
            "% \\tfrendergame[diff=Gold]{s}{G1}\n"
            "\\tfrendergame[diff=G0]{s}{G1}\n",
            encoding="utf-8",
        )
        proof = parse_tex_proof(tex)
        by_label = {g.label: g for g in proof.games}
        assert by_label["G1"].diff_target == "G0"
        assert proof.parse_warnings == []

    def test_tfrendergame_diff_after_escaped_percent_still_seen(self, tmp_path):
        r"""An escaped \% does not start a comment, so the call still counts."""
        tex = tmp_path / "escaped.tex"
        tex.write_text(
            "\\tfgames{s}{G0, G1}\n"
            "\\begin{tfsource}{s}body\\end{tfsource}\n"
            "100\\% \\tfrendergame[diff=G0]{s}{G1}\n",
            encoding="utf-8",
        )
        proof = parse_tex_proof(tex)
        by_label = {g.label: g for g in proof.games}
        assert by_label["G1"].diff_target == "G0"

    def test_tfrendergame_diff_in_verbatim_ignored(self, tmp_path):
        r"""A \tfrendergame inside verbatim is documentation, not a real call."""
        tex = tmp_path / "verb.tex"
        tex.write_text(
            "\\tfgames{s}{G0, G1}\n"
            "\\begin{tfsource}{s}body\\end{tfsource}\n"
            "\\begin{verbatim}\n"
            "\\tfrendergame[diff=Gxx]{s}{G1}\n"
            "\\end{verbatim}\n"
            "\\tfrendergame[diff=G0]{s}{G1}\n",
            encoding="utf-8",
        )
        proof = parse_tex_proof(tex)
        by_label = {g.label: g for g in proof.games}
        assert by_label["G1"].diff_target == "G0"

    def test_tfrendergame_diff_target_braced_value(self, tmp_path):
        r"""diff={G0} is standard keyval syntax and texfrog.sty accepts it."""
        tex = tmp_path / "braced.tex"
        tex.write_text(
            "\\tfgames{s}{G0, G1}\n"
            "\\begin{tfsource}{s}body\\end{tfsource}\n"
            "\\tfrendergame[diff={G0}]{s}{G1}\n",
            encoding="utf-8",
        )
        proof = parse_tex_proof(tex)
        by_label = {g.label: g for g in proof.games}
        assert by_label["G1"].diff_target == "G0"

    _DIFF_DOC = (
        "\\tfgames{s}{G0, G1, G2}\n"
        "\\tfgamename{s}{G0}{G_0}\n"
        "\\tfgamename{s}{G1}{G_1}\n"
        "\\tfgamename{s}{G2}{G_2}\n"
        "\\begin{tfsource}{s}\nbody\n\\end{tfsource}\n"
    )

    @pytest.mark.parametrize("option", ["diff=", "diff={}", "diff= , crop=on"])
    def test_tfrendergame_empty_diff_means_no_target(self, tmp_path, option):
        """texfrog.sty renders an empty diff= like a call without diff=."""
        tex = tmp_path / "p.tex"
        tex.write_text(
            self._DIFF_DOC + f"\\tfrendergame[{option}]{{s}}{{G2}}\n",
            encoding="utf-8",
        )
        proof = parse_tex_proof(tex)
        assert proof.games[2].diff_target is None
        assert proof.parse_warnings == []

    def test_tfrendergame_empty_diff_keeps_other_target(self, tmp_path):
        """An undiffed render is not a competing baseline."""
        tex = tmp_path / "p.tex"
        tex.write_text(
            self._DIFF_DOC
            + "\\tfrendergame[diff=G0]{s}{G2}\n"
            + "\\tfrendergame[diff=]{s}{G2}\n",
            encoding="utf-8",
        )
        proof = parse_tex_proof(tex)
        assert proof.games[2].diff_target == "G0"
        assert proof.parse_warnings == []

    def test_commented_begin_verbatim_does_not_hide_live_calls(self, tmp_path):
        r"""A \begin{verbatim} inside a comment opens nothing."""
        tex = tmp_path / "p.tex"
        tex.write_text(
            self._DIFF_DOC
            + "% \\begin{verbatim}\n"
            + "\\tfrendergame[diff=G0]{s}{G2}\n"
            + "\\begin{verbatim}\nquoted\n\\end{verbatim}\n",
            encoding="utf-8",
        )
        assert parse_tex_proof(tex).games[2].diff_target == "G0"

    def test_percent_in_verbatim_does_not_hide_the_end(self, tmp_path):
        """A % in a verbatim body is text, not a comment."""
        tex = tmp_path / "p.tex"
        tex.write_text(
            self._DIFF_DOC
            + "\\begin{verbatim}\n50% \\end{verbatim}\n"
            + "\\tfrendergame[diff=G0]{s}{G2}\n",
            encoding="utf-8",
        )
        assert parse_tex_proof(tex).games[2].diff_target == "G0"

    def test_inline_verb_tfrendergame_ignored(self, tmp_path):
        r"""A \verb-quoted call is documentation, not a render call."""
        tex = tmp_path / "p.tex"
        tex.write_text(
            self._DIFF_DOC
            + "Use \\verb|\\tfrendergame[diff=Gold]{s}{G2}| or 100\\% of\n"
            + "\\verb!%! \\tfrendergame[diff=G0]{s}{G2}\n",
            encoding="utf-8",
        )
        assert parse_tex_proof(tex).games[2].diff_target == "G0"

    def test_multiple_tfsource_raises(self, tmp_path):
        tex = tmp_path / "multi.tex"
        tex.write_text(
            "\\tfgames{s1}{G0}\n"
            "\\tfgames{s2}{G1}\n"
            "\\begin{tfsource}{s1}body1\\end{tfsource}\n"
            "\\begin{tfsource}{s2}body2\\end{tfsource}",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="Expected exactly one proof"):
            parse_tex_proof(tex)


# ---------------------------------------------------------------------------
# parse_tex_proofs — multi-proof documents
# ---------------------------------------------------------------------------


class TestParseTexProofsMulti:
    """Tests for documents with multiple independent proofs."""

    def _write_multiproof(self, tmp_path: Path) -> Path:
        """Write a minimal two-proof .tex document."""
        tex = tmp_path / "multi.tex"
        tex.write_text(
            "\\tfgames{alpha}{A0, A1}\n"
            "\\tfgamename{alpha}{A0}{A_0}\n"
            "\\tfgamename{alpha}{A1}{A_1}\n"
            "\\tfdescription{alpha}{A0}{First game of alpha.}\n"
            "\\tfdescription{alpha}{A1}{Second game of alpha.}\n"
            "\\tfmacrofile{macros.tex}\n"
            "\n"
            "\\tfgames{beta}{B0, B1, RedB}\n"
            "\\tfgamename{beta}{B0}{B_0}\n"
            "\\tfgamename{beta}{B1}{B_1}\n"
            "\\tfgamename{beta}{RedB}{\\mathcal{R}}\n"
            "\\tfdescription{beta}{B0}{First game of beta.}\n"
            "\\tfdescription{beta}{B1}{Second game of beta.}\n"
            "\\tfdescription{beta}{RedB}{Reduction in beta.}\n"
            "\\tfreduction{beta}{RedB}\n"
            "\\tfrelatedgames{beta}{RedB}{B0, B1}\n"
            "\n"
            "\\begin{tfsource}{alpha}\n"
            "  \\tfonly{A0}{alpha-line-A0}\n"
            "  \\tfonly{A1}{alpha-line-A1}\n"
            "  common-alpha\n"
            "\\end{tfsource}\n"
            "\n"
            "\\begin{tfsource}{beta}\n"
            "  \\tfonly{B0}{beta-line-B0}\n"
            "  \\tfonly{B1}{beta-line-B1}\n"
            "  common-beta\n"
            "\\end{tfsource}\n",
            encoding="utf-8",
        )
        return tex

    def test_returns_two_proofs(self, tmp_path):
        tex = self._write_multiproof(tmp_path)
        proofs = parse_tex_proofs(tex)
        assert len(proofs) == 2

    def test_proof_source_names(self, tmp_path):
        tex = self._write_multiproof(tmp_path)
        proofs = parse_tex_proofs(tex)
        names = {p.source_name for p in proofs}
        assert names == {"alpha", "beta"}

    def test_games_are_independent(self, tmp_path):
        tex = self._write_multiproof(tmp_path)
        proofs = parse_tex_proofs(tex)
        by_name = {p.source_name: p for p in proofs}
        alpha = by_name["alpha"]
        beta = by_name["beta"]
        assert [g.label for g in alpha.games] == ["A0", "A1"]
        assert [g.label for g in beta.games] == ["B0", "B1", "RedB"]

    def test_reductions_are_per_proof(self, tmp_path):
        tex = self._write_multiproof(tmp_path)
        proofs = parse_tex_proofs(tex)
        by_name = {p.source_name: p for p in proofs}
        # alpha has no reductions
        assert all(not g.reduction for g in by_name["alpha"].games)
        # beta has RedB as a reduction
        red = [g for g in by_name["beta"].games if g.reduction]
        assert len(red) == 1
        assert red[0].label == "RedB"
        assert red[0].related_games == ["B0", "B1"]

    def test_source_text_is_independent(self, tmp_path):
        tex = self._write_multiproof(tmp_path)
        proofs = parse_tex_proofs(tex)
        by_name = {p.source_name: p for p in proofs}
        assert "common-alpha" in by_name["alpha"].source_text
        assert "common-beta" not in by_name["alpha"].source_text
        assert "common-beta" in by_name["beta"].source_text
        assert "common-alpha" not in by_name["beta"].source_text

    def test_macros_shared_across_proofs(self, tmp_path):
        tex = self._write_multiproof(tmp_path)
        proofs = parse_tex_proofs(tex)
        for proof in proofs:
            assert "macros.tex" in proof.macros

    def test_descriptions_are_per_proof(self, tmp_path):
        tex = self._write_multiproof(tmp_path)
        proofs = parse_tex_proofs(tex)
        by_name = {p.source_name: p for p in proofs}
        alpha_g0 = by_name["alpha"].games[0]
        assert alpha_g0.description == "First game of alpha."
        beta_g0 = by_name["beta"].games[0]
        assert beta_g0.description == "First game of beta."

    def test_latex_names_are_per_proof(self, tmp_path):
        tex = self._write_multiproof(tmp_path)
        proofs = parse_tex_proofs(tex)
        by_name = {p.source_name: p for p in proofs}
        assert by_name["alpha"].games[0].latex_name == "A_0"
        assert by_name["beta"].games[0].latex_name == "B_0"

    def test_parse_tex_proof_rejects_multi(self, tmp_path):
        tex = self._write_multiproof(tmp_path)
        with pytest.raises(ValueError, match="Expected exactly one proof"):
            parse_tex_proof(tex)

    def test_example_multiproof(self):
        """The example-multiproof example should parse into two proofs."""
        example = Path(__file__).resolve().parent.parent / "examples" / "example-multiproof" / "main.tex"
        if not example.exists():
            pytest.skip("examples/example-multiproof not found")
        proofs = parse_tex_proofs(example)
        assert len(proofs) == 2
        names = {p.source_name for p in proofs}
        assert names == {"indcpa", "intctxt"}

    def test_tfsource_without_matching_tfgames_raises(self, tmp_path):
        """A tfsource block with no corresponding \\tfgames should error."""
        tex = tmp_path / "bad.tex"
        tex.write_text(
            "\\tfgames{alpha}{A0}\n"
            "\\begin{tfsource}{alpha}body\\end{tfsource}\n"
            "\\begin{tfsource}{orphan}body2\\end{tfsource}\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="orphan"):
            parse_tex_proofs(tex)

    def test_figures_are_per_proof(self, tmp_path):
        tex = tmp_path / "figs.tex"
        tex.write_text(
            "\\tfgames{p1}{X0, X1}\n"
            "\\tfgames{p2}{Y0, Y1}\n"
            "\\tffigure{p1}{fig1}{X0,X1}\n"
            "\\tffigure{p2}[My Title]{fig2}{Y0,Y1}\n"
            "\\begin{tfsource}{p1}body1\\end{tfsource}\n"
            "\\begin{tfsource}{p2}body2\\end{tfsource}\n",
            encoding="utf-8",
        )
        proofs = parse_tex_proofs(tex)
        by_name = {p.source_name: p for p in proofs}
        assert len(by_name["p1"].figures) == 1
        assert by_name["p1"].figures[0].label == "fig1"
        assert by_name["p1"].figures[0].procedure_name is None
        assert len(by_name["p2"].figures) == 1
        assert by_name["p2"].figures[0].label == "fig2"
        assert by_name["p2"].figures[0].procedure_name == "My Title"

    def test_crop_default_off_by_default(self, tmp_path):
        tex = tmp_path / "proof.tex"
        tex.write_text(
            r"\tfgames{s}{G0, G1}" + "\n"
            r"\tfgamename{s}{G0}{G_0}" + "\n"
            r"\tfgamename{s}{G1}{G_1}" + "\n"
            r"\begin{tfsource}{s}" + "\n"
            r"\State x" + "\n"
            r"\end{tfsource}" + "\n",
            encoding="utf-8",
        )
        proof = parse_tex_proofs(tex)[0]
        assert proof.crop_default is False

    def test_crop_default_on(self, tmp_path):
        tex = tmp_path / "proof.tex"
        tex.write_text(
            r"\tfcropdefault{on}" + "\n"
            r"\tfgames{s}{G0, G1}" + "\n"
            r"\tfgamename{s}{G0}{G_0}" + "\n"
            r"\tfgamename{s}{G1}{G_1}" + "\n"
            r"\begin{tfsource}{s}" + "\n"
            r"\State x" + "\n"
            r"\end{tfsource}" + "\n",
            encoding="utf-8",
        )
        proof = parse_tex_proofs(tex)[0]
        assert proof.crop_default is True
