"""HTML output generator for TeXFrog.

Compiles each game's LaTeX to a PDF via pdflatex, converts to SVG via
pdf2svg (or pdftocairo), and assembles a self-contained interactive HTML
site.

System requirements (not installed via pip):
    pdflatex   — part of a TeX distribution (e.g. TeX Live, MacTeX)
    pdf2svg    — https://github.com/dawbarton/pdf2svg  OR
    pdftocairo — part of poppler-utils (usually available via your package manager)
"""

from __future__ import annotations

import click
import concurrent.futures
import contextlib
import html as html_module
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Optional

from jinja2 import Environment, PackageLoader

from .._resources import read_package_resource
from ..filter import (
    SEGMENT_RE,
    compute_active_segments,
    compute_changed_lines,
    compute_removed_lines,
    crop_to_active_segments,
    wrap_changed_line,
)
from ..model import Game, Proof, default_prev_labels
from ..packages import get_profile
from ..tex_parser import filter_for_game_from_text

# Macro used to highlight changed lines.
_CHANGED_MACRO = r"\tfchanged"

# ---------------------------------------------------------------------------
# Per-game LaTeX file writers
# ---------------------------------------------------------------------------


def _crop_with_active(
    curr_lines: list[str],
    active: set[int],
    changed: set[int],
    line_counter: str | None = None,
) -> tuple[list[str], set[int]]:
    """Crop ``curr_lines`` to an explicit active-segment set and remap indices.

    Args:
        curr_lines: Filtered lines for the current game (with markers).
        active: Segment indices to keep (segment 0 and the final segment are
            always kept regardless).
        changed: 0-based changed indices into ``curr_lines``.
        line_counter: LaTeX line-number counter for absolute numbering, or
            ``None``. Passed through to :func:`crop_to_active_segments`.

    Returns:
        ``(cropped_lines, remapped_changed)``.
    """
    cropped, idx_map = crop_to_active_segments(
        curr_lines, active, line_counter=line_counter,
    )
    remapped = {k for k, orig in enumerate(idx_map) if orig in changed}
    return cropped, remapped


def _apply_crop(
    curr_lines: list[str],
    prev_lines: list[str],
    changed: set[int],
    line_counter: str | None = None,
) -> tuple[list[str], set[int]]:
    """Crop ``curr_lines`` to changed segments and remap ``changed`` indices.

    Args:
        curr_lines: Filtered lines for the current game (with markers).
        prev_lines: Filtered lines for the diff-target game (with markers).
        changed: 0-based changed indices into ``curr_lines``.
        line_counter: LaTeX line-number counter for absolute numbering, or
            ``None``. Passed through to :func:`crop_to_active_segments`.

    Returns:
        ``(cropped_lines, remapped_changed)``.
    """
    active = compute_active_segments(prev_lines, curr_lines)
    return _crop_with_active(curr_lines, active, changed, line_counter)


def _reduction_active_segments(
    reduction_label: str,
    related_labels: list[str],
    prev_label: str | None,
    filter_fn: Callable[[str], list[str]],
) -> set[int]:
    """Union of segment indices that differ across a reduction's panels.

    A reduction is shown as a row of panels: each related game plus the
    reduction itself. To keep the panels aligned, all of them are cropped to
    the *same* segment set — the union of every segment where any two of those
    panels (and the reduction's diff target) differ. This is generally wider
    than the reduction's own diff-vs-target set: two related games can differ
    in a segment the reduction leaves untouched, and that segment is exactly
    the hop the reduction justifies, so it must stay visible in every panel.

    Args:
        reduction_label: The reduction's game label.
        related_labels: The reduction's ``related_games`` labels.
        prev_label: The reduction's HTML diff target (its predecessor entry),
            or ``None``.
        filter_fn: Maps a game label to its filtered lines (with markers).

    Returns:
        Set of 0-based active segment indices (excluding segments 0/final,
        which are always kept by the cropper anyway).
    """
    panels = list(related_labels) + [reduction_label]
    ref = panels[0]
    ref_lines = filter_fn(ref)
    active: set[int] = set()
    for other in panels[1:]:
        active |= compute_active_segments(ref_lines, filter_fn(other))
    # Also keep every segment the reduction changes relative to its diff
    # target, so its highlighted lines are never cropped away even if the
    # diff target is not among the related games.
    if prev_label is not None:
        active |= compute_active_segments(filter_fn(prev_label), filter_fn(reduction_label))
    return active


def _write_game_file(
    game_label: str,
    current_lines: list[str],
    changed_indices: set[int],
    out_path: Path,
    macro: str = _CHANGED_MACRO,
    procedure_header_cmd: str | None = None,
) -> None:
    """Write per-game LaTeX file with changed lines highlighted.

    Args:
        game_label: The game/reduction label (used only in a leading comment).
        current_lines: Filtered content lines for this game.
        changed_indices: 0-based indices of lines to wrap with a highlighting macro.
        out_path: Destination file path.
        macro: LaTeX macro name to use for wrapping (default ``\\tfchanged``).
        procedure_header_cmd: Package-specific command name (without backslash)
            for procedure headers that should never be wrapped.
    """
    parts: list[str] = [f"% TeXFrog output for game: {game_label}\n"]
    for i, line in enumerate(current_lines):
        # Skip blank lines — they arise from excluded tagged content and can
        # cause LaTeX dimension errors inside pseudocode environments
        # (e.g. varwidth used internally by cryptocode's pcvstack).
        if not line.strip():
            continue
        # Skip \tfsegment{...} marker lines. These are only meaningful to
        # crop_to_active_segments(); when the caller doesn't crop, the marker
        # would otherwise reach the per-game .tex file verbatim. The HTML
        # wrapper doesn't define \tfsegment, so pdflatex would hit "Undefined
        # control sequence" and the caption would render as a stray line in
        # the SVG.
        # Skipping via `continue` (without renumbering `i`) preserves the
        # `changed_indices` alignment exactly like the blank-line skip above:
        # `i` still walks the original 0-based index space of `current_lines`,
        # so `i in changed_indices` checks below remain correct for every
        # subsequent (non-skipped) line.
        if SEGMENT_RE.match(line):
            continue
        if i in changed_indices:
            parts.append(
                wrap_changed_line(line, macro, procedure_header_cmd) + "\n"
            )
        else:
            parts.append(line + "\n")
    out_path.write_text("".join(parts), encoding="utf-8")


def _write_commentary_file(game_label: str, text: str, out_path: Path) -> None:
    """Write a per-game commentary LaTeX file.

    Args:
        game_label: The game/reduction label (used only in a leading comment).
        text: Raw LaTeX commentary text.
        out_path: Destination file path.
    """
    content = f"% TeXFrog commentary for game: {game_label}\n{text}"
    out_path.write_text(content, encoding="utf-8")


# ---------------------------------------------------------------------------
# LaTeX wrapper template used to compile individual game files to PDF
# ---------------------------------------------------------------------------

def _build_wrapper_template(
    package_name: str,
    user_preamble_content: str = "",
    commentary: bool = False,
) -> str:
    r"""Build a LaTeX wrapper template string for HTML compilation.

    The wrapper is tailored to the pseudocode package in use.  For game
    wrappers (``commentary=False``) it includes highlighting macros
    (``\tfchanged``, ``\tfremoved``, ``\tfgamelabel``).  For commentary
    wrappers it omits them (commentary text uses none of those macros).

    Args:
        package_name: Package profile name (e.g. ``"cryptocode"``).
        user_preamble_content: Extra LaTeX lines from the user's preamble
            ``.tex`` file (inserted after common packages).
        commentary: If ``True``, build the commentary wrapper variant.

    Returns:
        A wrapper template string with ``{macro_inputs}``,
        ``{gamename_defs}``, and ``{game_file}`` placeholders.
    """
    profile = get_profile(package_name)
    parts: list[str] = [
        r"\documentclass{{article}}",
        # Fixed width (matches letterpaper minus 1in margins), but a very
        # tall page so long games never overflow onto a 2nd page: pdftocairo
        # emits a non-standard multi-page <pageSet>/<page> SVG for multi-page
        # input, which browsers (and rsvg-convert) silently fail to render,
        # producing seemingly-empty SVG files (see CHANGELOG).
        r"\usepackage[paperwidth=8.5in,paperheight=200in,margin=1in]{{geometry}}",
        r"\usepackage{{amsfonts,amsmath,amsthm}}",
        r"\usepackage{{adjustbox}}",
        r"\usepackage[dvipsnames,table]{{xcolor}}",
    ]
    for pkg_line in profile.preamble_lines:
        # Double braces for .format() escaping
        parts.append(pkg_line.replace("{", "{{").replace("}", "}}"))
    if user_preamble_content:
        # Insert user preamble lines (already escaped for .format())
        parts.append(user_preamble_content.replace("{", "{{").replace("}", "}}"))
    if not commentary:
        parts += [
            r"\newcommand{{\solidbox}}[1]{{\adjustbox{{fbox}}{{\strut #1}}}}",
            r"\newcommand{{\graybox}}[1]{{\adjustbox{{cframe=black!15, bgcolor=black!15}}{{\strut #1}}}}",
            r"\newcommand{{\highlightbox}}[2][RoyalBlue!20]{{\adjustbox{{cframe=#1, bgcolor=#1}}{{\strut #2}}}}",
            profile.html_tfchanged().replace("{", "{{").replace("}", "}}"),
            profile.html_tfremoved().replace("{", "{{").replace("}", "}}"),
            profile.html_tfgamelabel().replace("{", "{{").replace("}", "}}"),
            profile.html_tfsegmentstub().replace("{", "{{").replace("}", "}}"),
            # Defense-in-depth no-op: \tfsegment marker lines are stripped in
            # _write_game_file(), but define it anyway in case a marker ever
            # reaches the wrapper (e.g. a future writer that forgets to
            # filter, or -commentary/-clean paths added later).
            r"\newcommand{{\tfsegment}}[1]{{}}",
        ]
        proc_hdr_def = profile.procedure_header_def()
        if proc_hdr_def:
            parts.append(proc_hdr_def.replace("{", "{{").replace("}", "}}"))
    parts += [
        "{macro_inputs}",
        "{gamename_defs}",
        r"\pagestyle{{empty}}",
        r"\begin{{document}}",
    ]
    if commentary:
        parts.append(r"\raggedright")
    parts += [
        r"\input{{{game_file}}}",
        r"\end{{document}}",
    ]
    return "\n".join(parts) + "\n"


def _find_svg_converter() -> Optional[str]:
    """Return 'pdf2svg' or 'pdftocairo' if either is on PATH, else None."""
    for tool in ("pdf2svg", "pdftocairo"):
        if shutil.which(tool):
            return tool
    return None


def _pdfcrop(pdf_path: Path) -> Path:
    """Run pdfcrop on ``pdf_path`` and return the path to the cropped PDF.

    ``pdfcrop`` strips whitespace margins from a PDF page.  If ``pdfcrop`` is
    not available, the original ``pdf_path`` is returned unchanged.

    Args:
        pdf_path: Input PDF (modified in-place to ``<stem>-crop.pdf``).

    Returns:
        Path to the cropped PDF (or the original if pdfcrop is unavailable).
    """
    if not shutil.which("pdfcrop"):
        return pdf_path
    cropped = pdf_path.with_name(pdf_path.stem + "-crop.pdf")
    result = subprocess.run(
        ["pdfcrop", str(pdf_path), str(cropped)],
        cwd=pdf_path.parent,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode == 0 and cropped.exists():
        return cropped
    click.echo(
        f"Warning: pdfcrop failed (exit code {result.returncode}) for {pdf_path.name}; "
        "using uncropped PDF (SVG may have extra margins).",
        err=True,
    )
    return pdf_path


def _pdf_to_svg(pdf_path: Path, svg_path: Path, converter: str) -> None:
    """Convert a single-page PDF to SVG.

    Args:
        pdf_path: Input PDF file.
        svg_path: Output SVG file.
        converter: Either 'pdf2svg' or 'pdftocairo'.

    Raises:
        RuntimeError: If conversion fails.
    """
    if converter == "pdf2svg":
        cmd = ["pdf2svg", str(pdf_path), str(svg_path)]
    else:  # pdftocairo
        # pdftocairo -svg writes to the exact output path specified (no suffix added).
        cmd = ["pdftocairo", "-svg", str(pdf_path), str(svg_path)]

    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        raise RuntimeError(
            f"{converter} failed for {pdf_path}:\n{result.stderr}"
        )


def _compile_game_to_svg(
    game_label: str,
    game_tex_path: Path,
    macro_paths: list[str],
    proof_dir: Path,
    svg_out_path: Path,
    game_names: dict[str, str] | None = None,
    wrapper_template: str = "",
    converter: str | None = None,
    tmp_parent: Path | None = None,
) -> None:
    """Compile one game's LaTeX file to an SVG image.

    Args:
        game_label: Used for error messages.
        game_tex_path: Absolute path to the game's ``.tex`` file.
        macro_paths: Macro file paths (relative to proof_dir).
        proof_dir: Directory containing macro files.
        svg_out_path: Where to write the resulting SVG.
        game_names: Optional mapping from game label to ``latex_name``.
            When provided, ``\\tfgamename`` definitions are added to the
            wrapper preamble so that commentary can reference game names.
        wrapper_template: LaTeX wrapper template string built by
            ``_build_wrapper_template()``.
        converter: SVG converter tool name ('pdf2svg' or 'pdftocairo').
            If ``None``, auto-detected via ``_find_svg_converter()``.
        tmp_parent: If provided, create a named subdirectory here for
            compilation files and keep it after compilation.  When
            ``None``, a system temp directory is used and cleaned up.

    Raises:
        RuntimeError: If pdflatex or SVG conversion fails.
        EnvironmentError: If required tools are not found.
    """
    if converter is None:
        converter = _find_svg_converter()
    if converter is None:
        from ..deps import MissingDependencyError
        raise MissingDependencyError(
            "Neither pdftocairo nor pdf2svg found on PATH. "
            "Install Poppler (includes pdftocairo) or pdf2svg."
        )

    with contextlib.ExitStack() as stack:
        if tmp_parent is not None:
            tmp_path = tmp_parent / game_label
            tmp_path.mkdir(parents=True, exist_ok=True)
        else:
            tmp_path = Path(stack.enter_context(tempfile.TemporaryDirectory()))

        # Copy the game .tex file into the temp dir so pdflatex runs from a
        # path that contains no spaces (LaTeX's \input{} can't handle spaces).
        game_local = tmp_path / "game.tex"
        shutil.copy2(game_tex_path, game_local)

        # Copy each macro file into the temp dir.
        # .sty/.cls files are copied with their original name (so \usepackage
        # can find them) and do NOT get \input{} lines.
        # .tex files are copied under a flat prefixed name and \input{}'d.
        macro_input_lines: list[str] = []
        for i, rel_path in enumerate(macro_paths):
            src = (proof_dir / rel_path).resolve()
            suffix = src.suffix.lower()
            if suffix in (".sty", ".cls"):
                shutil.copy2(src, tmp_path / src.name)
            else:
                local_name = f"macros_{i:02d}_{src.name}"
                shutil.copy2(src, tmp_path / local_name)
                macro_input_lines.append(f"\\input{{{local_name}}}")
        macro_inputs = "\n".join(macro_input_lines)

        # Build \tfgamename definitions if game_names were provided.
        if game_names:
            gn_lines = [
                r"\makeatletter",
                r"\providecommand{\tfgamename}[1]{\ensuremath{\@nameuse{tfgn@#1}}}",
            ]
            for label, latex_name in game_names.items():
                gn_lines.append(f"\\@namedef{{tfgn@{label}}}{{{latex_name}}}")
            gn_lines.append(r"\makeatother")
            gamename_defs = "\n".join(gn_lines)
        else:
            gamename_defs = ""

        wrapper_src = wrapper_template.format(
            macro_inputs=macro_inputs,
            gamename_defs=gamename_defs,
            game_file="game.tex",
        )

        wrapper_tex = tmp_path / "wrapper.tex"
        wrapper_tex.write_text(wrapper_src, encoding="utf-8")

        result = subprocess.run(
            ["pdflatex", "-interaction=nonstopmode", "-no-shell-escape",
             "wrapper.tex"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=120,
        )
        pdf_path = tmp_path / "wrapper.pdf"
        if not pdf_path.exists():
            raise RuntimeError(
                f"pdflatex failed for game {game_label}:\n{result.stdout[-3000:]}"
            )

        _check_single_page(pdf_path, game_label)

        cropped_pdf = _pdfcrop(pdf_path)
        _pdf_to_svg(cropped_pdf, svg_out_path, converter)


def _check_single_page(pdf_path: Path, game_label: str) -> None:
    """Raise if ``pdf_path`` has more than one page.

    A multi-page input makes ``pdftocairo -svg`` emit a non-standard
    multi-page ``<pageSet>``/``<page>`` wrapper that browsers (and
    rsvg-convert) silently fail to render, producing a blank SVG.

    No-op if ``pdfinfo`` is unavailable.

    Raises:
        RuntimeError: If pdfinfo reports more than 1 page.
    """
    if not shutil.which("pdfinfo"):
        return
    result = subprocess.run(
        ["pdfinfo", str(pdf_path)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    match = re.search(r"^Pages:\s*(\d+)", result.stdout, re.MULTILINE)
    if match and int(match.group(1)) > 1:
        raise RuntimeError(
            f"Game {game_label} overflowed onto {match.group(1)} pages "
            "(200in page height exceeded); its rendered SVG would be blank. "
            "Shorten the game or widen the wrapper page height in "
            "_build_wrapper_template()."
        )


# ---------------------------------------------------------------------------
# HTML site assembly
# ---------------------------------------------------------------------------


# \ensuremath is valid in real LaTeX (used e.g. by the LaTeX-side
# \tfgamename definition in _pdf_to_svg's wrapper), but MathJax's TeX input
# processor has no built-in \ensuremath. Without this, a \tfdescription or
# game name containing \ensuremath{...} renders as an "undefined control
# sequence" error in the browser. Since MathJax content is always inside
# math delimiters already, \ensuremath can just emit its argument as-is.
_BUILTIN_MATHJAX_MACROS = r"\providecommand{\ensuremath}[1]{#1}"


def _extract_mathjax_macros(macro_paths: list[str], proof_dir: Path) -> str:
    """Build the MathJax macro block: built-ins plus harvested user macros.

    Collects lines that start with ``\\newcommand``, ``\\renewcommand``,
    ``\\providecommand``, ``\\DeclareMathOperator``, or ``\\def`` so that
    MathJax can render the same custom commands used in the LaTeX source.

    .. note::

       Only *single-line* definitions with balanced braces are collected.
       Multi-line ``\\newcommand`` definitions are skipped because they
       often contain LaTeX-only constructs that MathJax cannot handle, and
       collecting just the opening line would produce invalid TeX.  If a
       macro does not appear in the HTML viewer, check whether its
       definition spans multiple lines in the macro file.
    """
    MACRO_PREFIXES = (
        "\\newcommand", "\\renewcommand", "\\providecommand",
        "\\DeclareMathOperator", "\\def",
    )
    collected: list[str] = [_BUILTIN_MATHJAX_MACROS]
    for rel_path in macro_paths:
        src = (proof_dir / rel_path).resolve()
        try:
            text = src.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            stripped = line.strip()
            if any(stripped.startswith(p) for p in MACRO_PREFIXES):
                # Only collect complete single-line definitions (balanced
                # braces).  Multi-line definitions typically contain
                # LaTeX-only commands that MathJax cannot handle, and
                # collecting just the opening line would produce invalid
                # TeX that breaks the entire MathJax macro block.
                if stripped.count("{") == stripped.count("}"):
                    collected.append(stripped)
    return "\n".join(collected)


_jinja_env = Environment(
    loader=PackageLoader("texfrog.output", "templates"),
    autoescape=True,
)


def _load_template_resource(filename: str) -> str:
    """Read a static file from the templates package."""
    return read_package_resource("texfrog.output.templates", filename)


def _expand_tfgamename(text: str, game_names: dict[str, str]) -> str:
    r"""Replace ``\tfgamename{LABEL}`` with the game's ``latex_name``.

    MathJax does not support ``\csname``/``\@nameuse``, so we pre-expand
    game-name references before the text reaches the HTML viewer.
    When a ``\tfgamename`` appears outside math mode the replacement is
    wrapped in ``$…$``; inside an existing math context (``$…$``,
    ``\(…\)``, or ``\[…\]``) the bare ``latex_name`` is emitted to
    avoid creating invalid nested delimiters.

    LaTeX comments (``%`` to end-of-line) are passed through without
    affecting math-mode tracking.

    Args:
        text: Raw LaTeX/commentary string.
        game_names: Mapping from game label to ``latex_name``.

    Returns:
        The text with all recognised ``\tfgamename{…}`` occurrences replaced.
    """
    _TOKEN = re.compile(
        r"(?<!\\)%[^\n]*"              # LaTeX comment: % to end-of-line
        r"|(?<!\\)\$"                   # unescaped $
        r"|\\[(\[]"                     # \( or \[
        r"|\\[)\]]"                     # \) or \]
        r"|\\tfgamename\{([^}]+)\}\{([^}]+)\}"  # 2-arg: \tfgamename{source}{label}
        r"|\\tfgamename\{([^}]+)\}"              # 1-arg: \tfgamename{label}
    )
    parts: list[str] = []
    last_end = 0
    in_math = False
    for m in _TOKEN.finditer(text):
        tok = m.group(0)
        parts.append(text[last_end:m.start()])
        if tok.startswith("%"):
            parts.append(tok)           # pass comment through unchanged
        elif tok == "$":
            in_math = not in_math
            parts.append(tok)
        elif tok in (r"\(", r"\["):
            in_math = True
            parts.append(tok)
        elif tok in (r"\)", r"\]"):
            in_math = False
            parts.append(tok)
        else:
            # \tfgamename match — extract label from whichever form matched
            if m.group(2) is not None:
                label = m.group(2)     # 2-arg form: group(1)=source, group(2)=label
            else:
                label = m.group(3)     # 1-arg form: group(3)=label
            name = game_names.get(label)
            if name is None:
                parts.append(tok)       # leave unrecognised labels unchanged
            else:
                parts.append(name if in_math else f"${name}$")
        last_end = m.end()
    parts.append(text[last_end:])
    return "".join(parts)


def resolve_prev_labels(games: list[Game]) -> dict[str, Optional[str]]:
    r"""Map each game label to the label it is displayed against.

    An explicit ``\tfrendergame[diff=X]`` override wins, so that branching
    game families (case splits) don't show spurious rollback diffs against a
    list-order neighbour on a different branch -- see issue #17. Otherwise the
    default applies (see :func:`~texfrog.model.default_prev_labels`). This
    mirrors the PDF renderer.

    An override is honored only when its target appears *earlier* in the list.
    The viewer walks the games forwards and shows the baseline as the
    left-hand panel, so a target that is the game itself, a later game, or
    anything at all for the first game cannot be displayed that way; those
    fall back to the default. ``validate_proof()`` warns when this happens, so
    the divergence from the PDF is reported rather than silent. A target not
    in the list at all is dropped by the parser, but is tolerated here since
    a ``Proof`` can also be built directly through the API.

    Returns:
        ``{label: baseline_label_or_None}``, one entry per game.
    """
    position = {game.label: i for i, game in enumerate(games)}
    resolved = default_prev_labels([(g.label, g.reduction) for g in games])
    for i, game in enumerate(games):
        target = game.diff_target
        if target is not None and position.get(target, i) < i:
            resolved[game.label] = target
    return resolved


# Written to games/ by each build: the SVG names it generated.
_SVG_RECORD = ".texfrog-svgs.json"


def _update_generated_svgs(games_dir: Path, current: set[str]) -> None:
    """Delete SVGs that only an earlier build generated, and record *current*.

    Renaming or removing a game leaves SVGs that nothing references but that
    still ship with a copied or published site. The output directory is
    user-chosen, so games/ may also hold the user's own SVGs: only files that
    an earlier build recorded as its own are deleted.
    """
    record = games_dir / _SVG_RECORD
    try:
        previous = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = []  # no earlier build, or a damaged record
    if not isinstance(previous, list):
        previous = []
    for name in previous:
        if (
            isinstance(name, str)
            and name.endswith(".svg")
            and Path(name).name == name
            and name not in current
        ):
            (games_dir / name).unlink(missing_ok=True)
    record.write_text(json.dumps(sorted(current), indent=2), encoding="utf-8")


def generate_html(
    proof: Proof,
    proof_dir: Path,
    output_dir: Path,
    keep_tmp: bool = False,
) -> None:
    """Build the interactive HTML proof viewer.

    Steps:
    1. Generate LaTeX output (per-game ``.tex`` files) in a temp dir.
    2. Compile each game's ``.tex`` to SVG via pdflatex + pdf2svg/pdftocairo.
    3. Write ``index.html``, ``style.css``, ``app.js``, and game SVGs.

    Args:
        proof: The parsed proof.
        proof_dir: Directory containing the proof's macro files.
        output_dir: Destination directory for the HTML site.
        keep_tmp: If True, preserve the intermediate LaTeX/PDF files
            instead of cleaning them up.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    games_dir = output_dir / "games"
    games_dir.mkdir(exist_ok=True)

    # Check required tools upfront (once) before spawning worker threads.
    from ..deps import check_html_deps
    converter = check_html_deps()

    # Build wrapper templates from the proof's package profile.
    profile = get_profile(proof.package)
    proc_hdr_cmd = profile.procedure_header_cmd
    user_preamble = ""
    if proof.preamble:
        preamble_path = (proof_dir / proof.preamble).resolve()
        if preamble_path.exists():
            user_preamble = preamble_path.read_text(encoding="utf-8")
    wrapper_template = _build_wrapper_template(
        proof.package, user_preamble, commentary=False,
    )
    commentary_wrapper_template = _build_wrapper_template(
        proof.package, user_preamble, commentary=True,
    )

    # Line-number counter for absolute numbering across crops (algpseudocodex
    # only; None for packages that don't number lines).
    line_counter = profile.line_counter_name

    # Step 1: generate per-game LaTeX files in a temp directory.
    with contextlib.ExitStack() as stack:
        if keep_tmp:
            latex_dir = Path(tempfile.mkdtemp(prefix="texfrog_"))
            print(f"  Keeping intermediate files in {latex_dir}", file=sys.stderr)
        else:
            latex_dir = Path(stack.enter_context(tempfile.TemporaryDirectory()))

        ordered_labels = [g.label for g in proof.games]

        # Both filters are pure functions of (label, proof.source_text,
        # ordered_labels), and each game's lines are needed several times over
        # -- once for its own panel, again for the removed-highlight panel of
        # every game that diffs against it. A branch point shared by n
        # successors would otherwise be re-filtered n times.
        #
        # Callers get the cached list itself, so they must treat it as
        # read-only: the croppers and diff helpers all build new lists rather
        # than mutating their arguments, and this cache relies on that.
        _filter_cache: dict[tuple[str, bool], list[str]] = {}

        def _filter(label: str, strip_star: bool) -> list[str]:
            key = (label, strip_star)
            if key not in _filter_cache:
                _filter_cache[key] = filter_for_game_from_text(
                    proof.source_text, label, ordered_labels,
                    strip_star=strip_star,
                )
            return _filter_cache[key]

        def _filter_game(label: str) -> list[str]:
            return _filter(label, False)

        def _filter_game_for_diff(label: str) -> list[str]:
            """Like _filter_game but strips \\tfonly* content for diff."""
            return _filter(label, True)

        # For each reduction shown with related games, remember the segment
        # set all of its panels (related games + the reduction) are cropped
        # to, so the flanking related-game panels align with the reduction
        # (and are not left as full, uncropped listings).
        reduction_active: dict[str, set[int]] = {}

        # Baseline actually used per game (after resolving \tfrendergame
        # diff= overrides), so the removed-panel step below can reuse it
        # instead of re-deriving list-order predecessors.
        prev_label_by_game = resolve_prev_labels(proof.games)

        # Build filtered lines per game, compute diffs, and write .tex files.
        for i, game in enumerate(proof.games):
            label = game.label
            game_lines = _filter_game(label)

            # Compute changed lines relative to the baseline.
            # Use diff lines (with \tfonly* stripped) so that per-game headers
            # (which change between every game) are not highlighted.
            prev_label = prev_label_by_game[label]
            if prev_label is None:
                changed: set[int] = set()
            else:
                changed = compute_changed_lines(
                    _filter_game_for_diff(prev_label),
                    _filter_game_for_diff(label),
                )

            if proof.crop_default and prev_label is not None:
                if game.reduction and game.related_games:
                    # Crop the reduction to the union set shared by all its
                    # panels, so the middle (reduction) panel shows the same
                    # segments as the flanking related-game panels.
                    active = _reduction_active_segments(
                        label, game.related_games, prev_label, _filter_game,
                    )
                    reduction_active[label] = active
                    game_lines, changed = _crop_with_active(
                        game_lines, active, changed, line_counter
                    )
                else:
                    game_lines, changed = _apply_crop(
                        game_lines, _filter_game(prev_label), changed,
                        line_counter,
                    )

            _write_game_file(
                label, game_lines, changed, latex_dir / f"{label}.tex",
                procedure_header_cmd=proc_hdr_cmd,
            )

            # Write commentary file if commentary exists.
            commentary = proof.commentary.get(label, "")
            if commentary.strip():
                _write_commentary_file(
                    label, commentary, latex_dir / f"{label}_commentary.tex"
                )

        # Generate removed-highlight .tex files for the side-by-side view.
        # Each non-reduction game with a diff target (its \tfrendergame
        # diff= override, or by default the previous non-reduction game) gets
        # a "prev" panel showing that target's code with red strikethrough on
        # lines removed/changed in this game. Reductions are skipped since
        # they use the related_games display instead.
        #
        # Keyed by the *following* game (the one being displayed), not the
        # target: a branch point can be the diff target of several
        # successors, each needing its own removed-set/crop, so a single
        # {target}-removed file would collide (issue #17).
        non_red_games = [g for g in proof.games if not g.reduction]
        for game in non_red_games:
            prev_label = prev_label_by_game.get(game.label)
            if prev_label is None:
                continue
            prev_lines = _filter_game(prev_label)
            next_lines = _filter_game(game.label)
            # Use diff lines (with \tfonly* stripped) for change detection
            prev_diff = _filter_game_for_diff(prev_label)
            next_diff = _filter_game_for_diff(game.label)
            removed_indices = compute_removed_lines(prev_diff, next_diff)
            out_prev_lines = prev_lines
            if proof.crop_default:
                active = compute_active_segments(next_lines, prev_lines)
                out_prev_lines, idx_map = crop_to_active_segments(
                    prev_lines, active, line_counter=line_counter,
                )
                removed_indices = {
                    k for k, orig in enumerate(idx_map) if orig in removed_indices
                }
            _write_game_file(
                prev_label, out_prev_lines, removed_indices,
                latex_dir / f"{game.label}-prev-removed.tex",
                macro=r"\tfremoved",
                procedure_header_cmd=proc_hdr_cmd,
            )

        # Generate clean (no-highlight) .tex files for related_games panels,
        # one per (reduction, related-game) pair so each can be cropped to
        # that reduction's shared segment set. A game related to two
        # reductions therefore gets two distinct clean files (different
        # crops). When cropping is off, the file holds the full listing.
        # The naming ({reduction}-{related}-clean) matches app.js.
        clean_pairs: list[tuple[str, str]] = []
        for game in proof.games:
            if not game.related_games:
                continue
            active = reduction_active.get(game.label)
            for rg_label in game.related_games:
                rg_lines = _filter_game(rg_label)
                if active is not None:
                    rg_lines, _ = _crop_with_active(
                        rg_lines, active, set(), line_counter,
                    )
                _write_game_file(
                    rg_label, rg_lines, set(),
                    latex_dir / f"{game.label}-{rg_label}-clean.tex",
                    procedure_header_cmd=proc_hdr_cmd,
                )
                clean_pairs.append((game.label, rg_label))

        # Step 2: compile all games to SVG in parallel.
        _placeholder_svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="60">'
            '<text x="10" y="40" font-family="monospace" font-size="14">'
            '[SVG render failed for {label}]</text></svg>'
        )
        game_names = {g.label: g.latex_name for g in proof.games}

        # Collect all compilation tasks as (task_label, tex_path, svg_path,
        # game_names_arg, wrapper_template) tuples.
        tasks: list[tuple[str, Path, Path, dict[str, str] | None, str]] = []
        for i, game in enumerate(proof.games):
            label = game.label
            # Highlighted version
            tasks.append((
                label,
                (latex_dir / f"{label}.tex").resolve(),
                games_dir / f"{label}.svg",
                game_names,
                wrapper_template,
            ))
            # Removed (red strikethrough) version — needed for non-reduction
            # games that have a diff target (see prev_label_by_game above).
            if not game.reduction and prev_label_by_game.get(label) is not None:
                tasks.append((
                    f"{label}-prev-removed",
                    (latex_dir / f"{label}-prev-removed.tex").resolve(),
                    games_dir / f"{label}-prev-removed.svg",
                    game_names,
                    wrapper_template,
                ))
            # Commentary
            commentary = proof.commentary.get(label, "")
            if commentary.strip():
                tasks.append((
                    f"{label}_commentary",
                    (latex_dir / f"{label}_commentary.tex").resolve(),
                    games_dir / f"{label}_commentary.svg",
                    game_names,
                    commentary_wrapper_template,
                ))

        # Clean (no-highlight) panels — one per (reduction, related-game) pair.
        for red_label, rg_label in clean_pairs:
            tasks.append((
                f"{red_label}-{rg_label}-clean",
                (latex_dir / f"{red_label}-{rg_label}-clean.tex").resolve(),
                games_dir / f"{red_label}-{rg_label}-clean.svg",
                game_names,
                wrapper_template,
            ))

        def _compile_task(
            task: tuple[str, Path, Path, dict[str, str] | None, str],
        ) -> None:
            task_label, tex_path, svg_path, gn, tmpl = task
            print(f"  Compiling {task_label} …", file=sys.stderr)
            try:
                _compile_game_to_svg(
                    task_label, tex_path, proof.macros, proof_dir,
                    svg_path, game_names=gn, wrapper_template=tmpl,
                    converter=converter,
                    tmp_parent=latex_dir if keep_tmp else None,
                )
            except (
                RuntimeError, EnvironmentError, subprocess.TimeoutExpired,
            ) as exc:
                print(
                    f"    Warning: could not render {task_label}: {exc}",
                    file=sys.stderr,
                )
                svg_path.write_text(
                    _placeholder_svg.format(label=task_label), encoding="utf-8",
                )

        max_workers = min(len(tasks), os.cpu_count() or 4)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            list(pool.map(_compile_task, tasks))

    # Step 3: assemble the site.
    game_names = {g.label: g.latex_name for g in proof.games}
    games_data = []
    for game in proof.games:
        games_data.append({
            "label": game.label,
            "latex_name": game.latex_name,
            "description": _expand_tfgamename(game.description, game_names),
            "has_commentary": bool(proof.commentary.get(game.label, "").strip()),
            "reduction": game.reduction,
            # The resolved baseline, not Game.diff_target: most games have one
            # without carrying an explicit \tfrendergame diff= override.
            "prev_label": prev_label_by_game.get(game.label),
            "related_games": game.related_games,
        })

    template = _jinja_env.get_template("index.html.j2")
    html = template.render(
        games_json=json.dumps(games_data, ensure_ascii=False, indent=2),
        mathjax_macros=_extract_mathjax_macros(proof.macros, proof_dir),
    )

    (output_dir / "index.html").write_text(html, encoding="utf-8")
    (output_dir / "style.css").write_text(
        _load_template_resource("style.css"), encoding="utf-8"
    )
    (output_dir / "app.js").write_text(
        _load_template_resource("app.js"), encoding="utf-8"
    )

    # Last, so that an interrupted build deletes nothing the old page shows.
    _update_generated_svgs(games_dir, {svg.name for _, _, svg, _, _ in tasks})


def generate_index_page(proofs: list[Proof], output_dir: Path) -> None:
    """Generate a top-level index page linking to each proof's HTML viewer.

    Args:
        proofs: List of Proof objects (one per source).
        output_dir: Root output directory containing per-proof subdirectories.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    links = []
    for proof in proofs:
        n_games = sum(1 for g in proof.games if not g.reduction)
        n_reductions = sum(1 for g in proof.games if g.reduction)
        escaped_name = html_module.escape(proof.source_name)
        links.append(
            f'<li><a href="{escaped_name}/index.html">'
            f"<strong>{escaped_name}</strong></a> "
            f"— {n_games} game{'s' if n_games != 1 else ''}, "
            f"{n_reductions} reduction{'s' if n_reductions != 1 else ''}"
            f"</li>"
        )
    html = (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n'
        '<meta charset="utf-8">\n'
        "<title>TeXFrog Proofs</title>\n"
        "<style>\n"
        "  body { font-family: system-ui, sans-serif; max-width: 600px; "
        "margin: 2rem auto; padding: 0 1rem; }\n"
        "  ul { list-style: none; padding: 0; }\n"
        "  li { margin: 0.5rem 0; }\n"
        "  a { text-decoration: none; color: #0066cc; }\n"
        "  a:hover { text-decoration: underline; }\n"
        "</style>\n"
        "</head>\n<body>\n"
        "<h1>TeXFrog Proofs</h1>\n"
        f"<ul>\n{''.join(links)}\n</ul>\n"
        "</body>\n</html>\n"
    )
    (output_dir / "index.html").write_text(html, encoding="utf-8")


def build_all_proofs(
    proofs: list[Proof],
    proof_dir: Path,
    output_dir: Path,
    *,
    keep_tmp: bool = False,
    on_proof_start: Callable[[str], None] | None = None,
) -> None:
    """Build HTML output for one or more proofs.

    For a single proof, builds directly into *output_dir*.  For multiple
    proofs, builds each into a subdirectory and generates an index page.

    Args:
        proofs: Parsed proof objects.
        proof_dir: Directory containing the source .tex file.
        output_dir: Destination directory for the HTML site.
        keep_tmp: Whether to preserve intermediate files.
        on_proof_start: Optional callback invoked with each proof's source
            name before building it (useful for progress messages).
    """
    if len(proofs) == 1:
        generate_html(proofs[0], proof_dir, output_dir, keep_tmp=keep_tmp)
    else:
        for proof in proofs:
            if on_proof_start is not None:
                on_proof_start(proof.source_name)
            proof_out = output_dir / proof.source_name
            generate_html(proof, proof_dir, proof_out, keep_tmp=keep_tmp)
        generate_index_page(proofs, output_dir)


def serve_html(html_dir: Path, port: int = 8080, open_browser: bool = True) -> None:
    """Serve the HTML site on localhost and optionally open a browser.

    Args:
        html_dir: Directory containing the built HTML site.
        port: TCP port to listen on.
        open_browser: Whether to launch the default browser.
    """

    class _Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(html_dir), **kwargs)

        def do_GET(self):
            # Return a static version so cached live-reload scripts
            # get a valid response instead of 404.
            if self.path == "/_texfrog/version":
                body = b'{"version": 0}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            super().do_GET()

        def log_message(self, format, *args):
            if args and "/_texfrog/version" in str(args[0]):
                return
            super().log_message(format, *args)

    for attempt_port in range(port, port + 100):
        try:
            server = http.server.HTTPServer(("127.0.0.1", attempt_port), _Handler)
            break
        except OSError:
            continue
    else:
        raise RuntimeError(f"Could not find an available port in range {port}–{port + 99}")

    url = f"http://127.0.0.1:{attempt_port}/"
    print(f"Serving proof viewer at {url}  (Ctrl-C to stop)")

    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")


# ---------------------------------------------------------------------------
# Live-reload server
# ---------------------------------------------------------------------------

_LIVE_RELOAD_JS = """\
<style>
#texfrog-toast {
  position: fixed;
  bottom: 20px;
  right: 20px;
  background: rgba(30, 30, 30, 0.9);
  color: #fff;
  padding: 10px 16px;
  border-radius: 8px;
  font: 13px/1.4 system-ui, sans-serif;
  z-index: 10000;
  display: flex;
  align-items: center;
  gap: 10px;
  opacity: 1;
  transition: opacity 0.4s ease;
  box-shadow: 0 2px 8px rgba(0,0,0,0.3);
}
#texfrog-toast.fade-out { opacity: 0; }
#texfrog-toast button {
  background: none;
  border: none;
  color: #aaa;
  font-size: 16px;
  cursor: pointer;
  padding: 0 2px;
  line-height: 1;
}
#texfrog-toast button:hover { color: #fff; }
</style>
<script>
(function() {
  // Show toast if we just reloaded via live-reload.
  var reloadedAt = sessionStorage.getItem('texfrog_reloaded_at');
  if (reloadedAt) {
    sessionStorage.removeItem('texfrog_reloaded_at');
    var toast = document.createElement('div');
    toast.id = 'texfrog-toast';
    toast.innerHTML = 'Reloaded at ' + reloadedAt +
      ' <button onclick="this.parentNode.remove()" title="Dismiss">&times;</button>';
    document.body.appendChild(toast);
    setTimeout(function() {
      toast.classList.add('fade-out');
      setTimeout(function() { toast.remove(); }, 500);
    }, 10000);
  }

  // Poll for version changes.
  var currentVersion = null;
  function checkVersion() {
    fetch('/_texfrog/version')
      .then(function(r) { return r.json(); })
      .then(function(data) {
        if (currentVersion === null) {
          currentVersion = data.version;
        } else if (data.version !== currentVersion) {
          currentVersion = data.version;
          var now = new Date();
          var ts = now.getHours().toString().padStart(2,'0') + ':' +
                   now.getMinutes().toString().padStart(2,'0') + ':' +
                   now.getSeconds().toString().padStart(2,'0');
          sessionStorage.setItem('texfrog_reloaded_at', ts);
          window.location.reload();
        }
      })
      .catch(function() {})
      .finally(function() { setTimeout(checkVersion, 1000); });
  }
  checkVersion();
})();
</script>
"""


def serve_html_live(
    html_dir: Path,
    version: list[int],
    port: int = 8080,
    open_browser: bool = True,
) -> None:
    """Serve the HTML site with live-reload support.

    Adds a ``/_texfrog/version`` JSON endpoint and injects a polling
    script into ``index.html`` that reloads the page when the version
    changes.

    Args:
        html_dir: Directory containing the built HTML site.
        version: Mutable ``[int]`` list; ``version[0]`` is returned by
            the version endpoint and incremented by the watcher on
            successful rebuild.
        port: TCP port to listen on.
        open_browser: Whether to launch the default browser.
    """

    class LiveReloadHandler(http.server.SimpleHTTPRequestHandler):

        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(html_dir), **kwargs)

        def do_GET(self):
            if self.path == "/_texfrog/version":
                body = json.dumps({"version": version[0]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            super().do_GET()

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def do_HEAD(self):
            # Override so send_head isn't called twice for index.html.
            if self.path in ("/", "/index.html"):
                # For HEAD requests on index, delegate to parent directly.
                super().do_HEAD()
                return
            super().do_HEAD()

        def send_head(self):
            # Inject the live-reload script into index.html.
            if self.path in ("/", "/index.html"):
                index_path = Path(self.directory) / "index.html"
                try:
                    content = index_path.read_text(encoding="utf-8")
                except OSError:
                    return super().send_head()
                content = content.replace("</body>", _LIVE_RELOAD_JS + "</body>")
                encoded = content.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)
                return None
            return super().send_head()

        def log_message(self, format, *args):
            if args and "/_texfrog/version" in str(args[0]):
                return
            super().log_message(format, *args)

    for attempt_port in range(port, port + 100):
        try:
            server = http.server.HTTPServer(
                ("127.0.0.1", attempt_port), LiveReloadHandler,
            )
            break
        except OSError:
            continue
    else:
        raise RuntimeError(
            f"Could not find an available port in range {port}\u2013{port + 99}"
        )

    url = f"http://127.0.0.1:{attempt_port}/"
    print(f"Serving proof viewer at {url}  (live-reload enabled, Ctrl-C to stop)")

    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")
