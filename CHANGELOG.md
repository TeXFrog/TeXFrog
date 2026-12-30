# Changelog

## Unreleased

### Performance

- **Faster diffed renders in the PDF.** A diffed, cropped `\tfrendergame`
  typesets the game source in two passes whose output is discarded (recording
  the diff target and scanning the current game) before the visible render.
  Those passes now skip the `algpseudocodex` indent guides and per-line
  `varwidth` boxes, each game is scanned once per LaTeX run and reused, the
  environment closer is peeled once per source, tag lists are memoized, and the
  segment split uses a delimited macro instead of `l3regex`. The output is
  unchanged (byte-identical PDF apart from dates and IDs); on an 83-page proof
  with 78 diffed renders one `pdflatex` pass drops from 79 s to 16.5 s.
  One exception: a global counter of your own that is stepped inside a `tfsource`
  now advances fewer times per render, so its printed values change.
- **Clear error for a nested `\tfsegment`.** A cropped render whose source has a
  marker inside `\tfonly{...}` or other braces now reports a texfrog error and shows
  the game uncropped, instead of failing with "Missing brace inserted".

### New features

- **`tfsource` in a file of its own.** The parser follows an `\input{file}`
  whose file contains a `\begin{tfsource}` block, so a long proof source can
  live outside the main `.tex` file. `texfrog check` and the HTML viewer see
  the same source as `pdflatex`. Other `\input` files are left alone, and
  `\input` commands inside an `\input` file are not followed. `texfrog html
  serve` now also reloads on changes to files loaded without the `.tex`
  extension.

- **Segment cropping of diffed renders.** `\tfsegment{Caption}` markers split a
  `tfsource` body into segments, and with `\tfcropdefault{on}` (or a per-call
  `crop=on`, PDF only) a diffed `\tfrendergame` shows only the segments that
  changed, collapsing each unchanged interior segment into a redefinable
  `\tfsegmentstub{caption}` line. The opener (segment 0) and the environment
  closer are always kept so the emitted listing stays balanced. `texfrog check`
  warns on misplaced markers (nonzero block depth, empty captions,
  braces-in-caption, `crop`-without-segments). Best used with the line-based
  `algpseudocodex`/`nicodemus` profiles; see the new
  [tutorial-crop/](examples/tutorial-crop/) worked example.

- **`algpseudocodex` package profile.** `\usepackage[package=algpseudocodex]{texfrog}`
  and `texfrog init --package algpseudocodex` scaffold proofs using the `algpseudocodex`
  package's `\State`/`\Statex`-based pseudocode, alongside the existing `cryptocode` and
  `nicodemus` profiles. `\tfchanged` keeps the `\State` prefix outside the highlight box
  (as it already did for `nicodemus`'s `\item`), and wraps highlighted text in a
  `varwidth` matching the remaining line width, so changed-line highlighting renders and
  wraps correctly inside algpseudocodex's per-line `varwidth` layout.

### Bug fixes

- **Tall games no longer render as blank SVGs in `texfrog html`.** Games taller
  than one page previously overflowed onto a 2nd page, making `pdftocairo -svg`
  emit a non-standard multi-page `<pageSet>`/`<page>` wrapper that browsers
  silently fail to render. The wrapper page height is now 200in (width
  unchanged) so games stay on a single page, with a `pdfinfo`-based guard that
  raises a clear error instead of producing a broken SVG if one still overflows.
- **Unknown `package=` values now warn instead of silently falling back.** An invalid
  `\usepackage[package=...]{texfrog}` value previously hit l3keys' generic "accepts only
  a fixed set of choices" error with no indication of what happened or what the valid
  choices are. It now emits a clear texfrog warning naming the valid choices and falls
  back to `cryptocode`.
- **`texfrog init` scaffolds are now self-contained.** Every profile's scaffold bundles
  `texfrog.sty`, and the nicodemus scaffold additionally bundles `nicodemus.sty` (which
  is not on CTAN) and registers it with `\tfmacrofile`. The generated proof now compiles
  with `pdflatex proof.tex` and renders with `texfrog html build` immediately, with no
  separate download and no system-wide install of either package.
- **Bundled `.sty` files were missing from wheel and sdist installs.** `nicodemus.sty`
  lived in a top-level `resources/` directory that setuptools never packaged, so
  `texfrog init --package nicodemus` raised `FileNotFoundError` on any non-editable
  install ([#20](https://github.com/TeXFrog/TeXFrog/issues/20)). Bundled resources now
  live in the `texfrog.resources` subpackage, are declared in `package-data`, and are
  read through `importlib.resources` rather than paths derived from `__file__`. CI now
  builds both a wheel and an sdist, installs each into a clean venv, and asserts the
  scaffolded files actually land.
- **`\tfrendergame[diff=...]` highlighting was broken.** Two bugs in `texfrog.sty` made diff rendering mark every `\tfonly` line as changed and (with `algpseudocodex`) render changed lines as empty highlight boxes:
  - The diff target game label was stored as the unexpanded `\l__tf_diff_tl` token, so the recording pass never matched any tags and the recorded-positions property list stayed empty.
  - The highlight wrapper emitted its prefix (`\State`) before reading its local content variable. In `algpseudocodex`, `\State` closes the `varwidth` group of the previous line, reverting the local assignments and emptying the content. The wrapper output is now assembled in a global token list and emitted in a single expansion.
- **The HTML viewer now honors `\tfrendergame[diff=...]`.** Previously the HTML export
  never parsed the `diff=` option and always diffed a game against its list-order
  predecessor in `\tfgames`, while the PDF render honored `diff=` correctly. For a
  branching game family (case splits), this made the HTML viewer show large spurious
  "rollback" diffs at every branch head — a later branch's diff target is not
  necessarily its list predecessor. `diff=` is now parsed into `Game.diff_target` and
  used as the HTML diff target when set (falling back to the previous behavior
  otherwise); the removed-highlight panel file is now keyed by the successor game
  rather than the diff target, since a branch point can be the diff target of several
  later games.

  The HTML viewer shows one rendering per game and walks the games forwards, so it can
  only use a `diff=` target that appears earlier in `\tfgames`. TeXFrog warns, rather
  than failing the build, when a target is the first game, a later game, the game
  itself, or not in `\tfgames`, and when one game is rendered several times with
  different targets (the viewer uses the preceding game if one of the calls names it,
  otherwise the last call's target). A `\tfrendergame` that LaTeX does not run (in a
  comment, verbatim text, `\iffalse`, or after `\end{document}`) does not contribute a
  target. `diff={G0}` brace-wrapped keyval syntax is accepted, and an empty `diff=`
  means no diff, as in the PDF.

- **`texfrog html build` and `html serve` now show validation warnings.** Previously
  only `texfrog check` and live-reload rebuilds did.
- **Rebuilding a site in place no longer leaves old SVGs behind.** SVGs of games that
  were renamed or removed are deleted from `games/` once the new site is written. Files
  that TeXFrog did not generate are kept, as are SVGs from earlier TeXFrog versions.
- **A game that hits the `pdflatex` timeout no longer aborts the HTML build.** It gets a
  placeholder, like any other game that fails to compile.

## v0.0.2

### Breaking changes

- **Pure LaTeX input format.** The `.tex` file is now the single source of truth. The YAML input pipeline and `texfrog latex` command have been removed. Proofs are authored using the `texfrog.sty` LaTeX package directly.
- **Package selection moved to `\usepackage` option.** Use `\usepackage[package=cryptocode]{texfrog}` instead of `\tfsetpackage{cryptocode}`.

### New features

- **`texfrog.sty` LaTeX package.** An expl3-based package (`latex/texfrog.sty`) that handles game rendering at compile time, eliminating the need for a separate LaTeX generation step.
- **Multiple proofs per document.** A single `.tex` file can now contain multiple independent proofs using source-scoped commands (e.g., `\tfgames{source}{...}`).
- **VS Code extension.** New extension (`vscode-texfrog`) provides game-based line dimming, with a game picker grouped by source for multi-proof documents.
- **HTML viewer improvements:**
  - Overview landing page with all game transitions at a glance.
  - Print-friendly view.
  - Responsive layout with collapsible sidebar for mobile and medium-width viewports.
  - Side-by-side game display on mobile when space permits.
  - Live-reload is now the default for `html serve`.
  - Browser back/forward navigation now updates the viewer correctly.
- **New LaTeX commands:**
  - `\tfonly*{tags}{content}` and `\tffigonly{content}` for figure headers with suppressed highlighting.
  - `\tfrendergame` now defaults to no highlighting; use `diff=` option for change highlighting.
- **Scaffold command.** `texfrog init` scaffolds a new proof directory with either `cryptocode` (default) or `nicodemus` package profiles.

## v0.0.1

Initial release.
