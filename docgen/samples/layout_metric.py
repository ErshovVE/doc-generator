"""
A number for "how close is the generated document's layout to its
source" -- what compare_to_source.py's side_by_side/diff PNGs otherwise
leave to eyeballing.

Compared directly, word by word: the text layer of both PDFs (the source,
and filled.docx rendered to PDF by LibreOffice) is read with pdfplumber's
plain extract_words -- no grouping of words into lines, blocks or tables.
The document is reproduced 1:1 (same text), so the two word sequences are
aligned by text in reading order, like a diff.

Horizontally each aligned word is judged by its ABSOLUTE x: every line of
a .docx starts from the margin again, so a wrong x never carries over and
a line placed wrong costs all its words. Vertically it is judged RELATIVE
TO THE WORD BEFORE IT: a line that wrapped differently, or one gap that is
too big, pushes everything below down -- only the words where that starts
pay for it, not every word below them.

    from docgen.samples.layout_metric import measure_layout_fidelity
    report = measure_layout_fidelity(Path("form.pdf"), Path("out/filled.pdf"))
    report.score  # 0..1

    python -m docgen.samples.layout_metric --corpus data/ --out out/layout --baseline layout_baseline.json
    python -m docgen.samples.layout_metric --source form.pdf --generated out/compare/filled.pdf --details

Scoring, per source page:
  - word error = hypot(dx, dy): dx = its x minus the source word's x;
    dy = its offset from the previous aligned word minus the same offset
    in the source (the page's first word: its absolute top);
  - a word scores 1 - error / _ERROR_SCALE_PT (0 at or beyond it);
  - page score = sum of word scores / max(source words, generated words)
    -- a missing word and an extra one both cost the same.
Document score = mean page score over source pages, times
source pages / max(source pages, generated pages) -- spilling onto an
extra page is penalized, and a missing page scores 0. The mean ABSOLUTE
dx/dy of the aligned words is reported too, for a page-wide shift.

A source page whose text layer is unusable (a scan with none, or a junk
OCR layer -- pdf_layout.text_layer_is_garbled) has no words to match, so
it is scored from the two page IMAGES instead (image_layout.py: where the
ink is, on a coarse grid, with a sideways scan turned upright first); its
PageReport says method="image" and the rotation used.

The --corpus mode runs compare_to_source's full extract -> build -> render
pipeline on every PDF in a folder (e.g. the gitignored data/ of real
forms) and prints a score table; with --baseline, it compares against a
previous run's scores and exits non-zero if any document dropped by more
than --tolerance.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import asdict, dataclass, field, replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pdfplumber

from PIL import Image

from ..extract.pdf_layout import has_text_layer, text_layer_is_garbled
from .image_layout import image_layout_score

# A word off by this much (pt) from where it should be relative to the word
# before it scores 0; half of it scores 0.5.
_ERROR_SCALE_PT = 36.0
# Render resolution for pages scored from images -- the image metric works
# on ~12pt cells, so this is plenty.
_IMAGE_METRIC_DPI = 100
# Words whose tops differ by less than this (pt) are on the same line.
_SAME_LINE_PT = 3.0
# --details lists layout breaks of at least this much (pt).
_MOVED_PT = 3.0
_DETAILS_MAX_ROWS = 40


@dataclass
class PageReport:
    page_index: int
    source_words: int
    generated_words: int
    matched: int
    score: float
    mean_dx_pt: Optional[float]  # signed: generated minus source, over matched pairs
    mean_dy_pt: Optional[float]
    # "words" (text-layer words matched) or "image" (unusable source text
    # layer: scored from page images, see image_layout.py).
    method: str = "words"
    # Counter-clockwise turn applied to a sideways source page image to
    # compare it upright (image method only).
    source_rotation_deg: int = 0


@dataclass
class LayoutReport:
    source_pages: int
    generated_pages: int
    score: float
    pages: List[PageReport] = field(default_factory=list)

    def to_dict(self) -> Dict:
        return asdict(self)

    def summary(self) -> str:
        line = f"layout score {self.score:.3f} (pages: source {self.source_pages}, generated {self.generated_pages})"
        for page in self.pages:
            if page.method == "image":
                turned = (
                    f", source turned {page.source_rotation_deg} deg to compare upright"
                    if page.source_rotation_deg else ""
                )
                line += (
                    f"\n  page {page.page_index}: {page.score:.3f} -- from page images "
                    f"(source text layer unusable){turned}"
                )
                continue
            offsets = (
                f", mean offset dx={page.mean_dx_pt:+.1f}pt dy={page.mean_dy_pt:+.1f}pt"
                if page.mean_dx_pt is not None else ""
            )
            line += (
                f"\n  page {page.page_index}: {page.score:.3f} -- {page.matched} matched of "
                f"{page.source_words} source / {page.generated_words} generated words{offsets}"
            )
        return line


Word = Dict  # pdfplumber word: text, x0, top, x1, bottom


def _is_rule(word: Word) -> bool:
    """A run of underscores: a fill-in line the .docx types as text, where
    the source usually DRAWS it (no word at all) -- left out on both sides,
    or every line would count as an extra word."""
    return not word["text"].replace("_", "")


def _extract_words(pdf_path: Path, keep_rules: bool = False) -> List[List[Word]]:
    with pdfplumber.open(str(pdf_path)) as pdf:
        return [[w for w in page.extract_words() if keep_rules or not _is_rule(w)] for page in pdf.pages]


def _drawn_rules(pdf_path: Path) -> List[List[Dict]]:
    """Thin horizontal lines/rects per page: the fill-in underlines a
    source form draws instead of typing."""
    with pdfplumber.open(str(pdf_path)) as pdf:
        return [
            [r for r in list(page.lines) + list(page.rects) if r["bottom"] - r["top"] <= 2 and r["x1"] - r["x0"] > 10]
            for page in pdf.pages
        ]


def _wrapped_blanks(
    index: int, source: List[Word], rules: List[Dict], generated_all: List[Word], pairs: List[Tuple[int, int]],
    generated: List[Word],
) -> List[LineBreakMismatch]:
    """A source line ending in a drawn underline on the same row, whose
    generated underline (a run of "_") landed on a later line instead."""
    found = []
    by_generated_word = {id(w): k for k, w in enumerate(generated_all)}
    for i, j in pairs:
        word = source[i]
        line = [w for w in source if abs(w["top"] - word["top"]) < _SAME_LINE_PT]
        if word is not max(line, key=lambda w: w["x1"]):
            continue  # only the last word of its source line
        has_blank = any(
            r["x0"] >= word["x1"] - 2 and word["top"] - 2 <= r["top"] <= word["bottom"] + 6 for r in rules
        )
        k = by_generated_word[id(generated[j])]
        following = generated_all[k + 1] if k + 1 < len(generated_all) else None
        if has_blank and following is not None and _is_rule(following) \
                and abs(following["top"] - generated[j]["top"]) >= _SAME_LINE_PT:
            found.append(LineBreakMismatch(index, "wrapped", _line_text(source, word) + " ____", "____"))
    return found


def _align_words(source: List[Word], generated: List[Word]) -> List[Tuple[int, int]]:
    """Source word i <-> generated word j, aligned by the sequence of word
    texts in reading order (like a diff): an extra or missing line only
    breaks the alignment where it is, not for every word after it."""
    matcher = SequenceMatcher(
        a=[w["text"] for w in source], b=[w["text"] for w in generated], autojunk=False
    )
    return [
        (block.a + k, block.b + k)
        for block in matcher.get_matching_blocks()
        for k in range(block.size)
    ]


def _relative_errors(
    source: List[Word], generated: List[Word], pairs: List[Tuple[int, int]]
) -> List[Tuple[int, int, float, float]]:
    """(i, j, dx, dy) per aligned pair. dx is ABSOLUTE: every line of a
    .docx starts from the margin again, so a horizontal error never carries
    over -- a line placed at the wrong x costs every word of it. dy is
    RELATIVE TO THE PREVIOUS aligned word: a vertical error does carry over
    to everything below, so only the word where it starts pays for it. The
    page's first pair is measured absolutely in both (it carries the top
    margin)."""
    errors = []
    previous: Optional[Tuple[int, int]] = None
    for i, j in pairs:
        dx = generated[j]["x0"] - source[i]["x0"]
        if previous is None:
            dy = generated[j]["top"] - source[i]["top"]
        else:
            pi, pj = previous
            dy = (generated[j]["top"] - generated[pj]["top"]) - (source[i]["top"] - source[pi]["top"])
        errors.append((i, j, dx, dy))
        previous = (i, j)
    return errors


def _pair_score(dx: float, dy: float) -> float:
    return max(0.0, 1.0 - math.hypot(dx, dy) / _ERROR_SCALE_PT)


def compare_page_words(source_pages: List[List[Word]], generated_pages: List[List[Word]]) -> LayoutReport:
    pages: List[PageReport] = []
    for index, source in enumerate(source_pages):
        generated = generated_pages[index] if index < len(generated_pages) else []
        pairs = _align_words(source, generated)
        errors = _relative_errors(source, generated, pairs)
        denominator = max(len(source), len(generated))
        # Absolute drift, for the DIAGNOSIS's "everything is shifted" hint.
        absolute = [(generated[j]["x0"] - source[i]["x0"], generated[j]["top"] - source[i]["top"]) for i, j in pairs]
        total = sum(_pair_score(dx, dy) for _, _, dx, dy in errors)
        pages.append(
            PageReport(
                page_index=index,
                source_words=len(source),
                generated_words=len(generated),
                matched=len(pairs),
                score=round(total / denominator, 4) if denominator else 1.0,
                mean_dx_pt=round(sum(a[0] for a in absolute) / len(absolute), 1) if absolute else None,
                mean_dy_pt=round(sum(a[1] for a in absolute) / len(absolute), 1) if absolute else None,
            )
        )
    n_source, n_generated = len(source_pages), len(generated_pages)
    return LayoutReport(
        source_pages=n_source, generated_pages=n_generated,
        score=_document_score(pages, n_source, n_generated), pages=pages,
    )


def _document_score(pages: List[PageReport], n_source: int, n_generated: int) -> float:
    mean_page = sum(p.score for p in pages) / len(pages) if pages else 0.0
    page_factor = n_source / max(n_source, n_generated) if max(n_source, n_generated) else 1.0
    return round(mean_page * page_factor, 4)


@dataclass(frozen=True)
class LineBreakMismatch:
    page_index: int
    kind: str  # "wrapped": one source line became two; "joined": two source lines became one
    line_text: str  # the source line (for "joined": the line the next one was pulled onto)
    word: str  # the word where the line breaks (or where the next line should have started)


def _line_text(words: List[Word], anchor: Word) -> str:
    same_line = sorted(
        (w for w in words if abs(w["top"] - anchor["top"]) < _SAME_LINE_PT), key=lambda w: w["x0"]
    )
    return " ".join(w["text"] for w in same_line)


def line_break_mismatches(source_pdf: Path, generated_pdf: Path) -> List[LineBreakMismatch]:
    """Where the generated document breaks lines differently from the
    source: two consecutive aligned words on ONE source line that ended up
    on different generated lines (the line wrapped -- too wide), or on two
    source lines that ended up on one (lines run together). Each is where a
    wrong layout starts, so it is worth naming the line itself."""
    found: List[LineBreakMismatch] = []
    source_pages, source_rules = _extract_words(source_pdf), _drawn_rules(source_pdf)
    # Generated words WITH their "____" runs: the words proper are filtered
    # out of this same list, so a word can be looked up among the runs.
    generated_all_pages = _extract_words(generated_pdf, keep_rules=True)
    for index, source in enumerate(source_pages):
        generated_all = generated_all_pages[index] if index < len(generated_all_pages) else []
        generated = [w for w in generated_all if not _is_rule(w)]
        pairs = _align_words(source, generated)
        found += _wrapped_blanks(index, source, source_rules[index], generated_all, pairs, generated)
        for (pi, pj), (i, j) in zip(pairs, pairs[1:]):
            source_same = abs(source[i]["top"] - source[pi]["top"]) < _SAME_LINE_PT
            generated_same = abs(generated[j]["top"] - generated[pj]["top"]) < _SAME_LINE_PT
            if source_same and not generated_same:
                found.append(LineBreakMismatch(index, "wrapped", _line_text(source, source[i]), source[i]["text"]))
            elif generated_same and not source_same:
                found.append(LineBreakMismatch(index, "joined", _line_text(source, source[pi]), source[i]["text"]))
    return found


def word_table(source_pdf: Path, generated_pdf: Path) -> str:
    """Per page: source words missing from the generated page, extra
    generated words, and the words where the layout BREAKS -- placed wrong
    relative to the word before them (a line that wrapped, a gap that is too
    big), worst first. Fix those and everything after them follows."""
    def fmt(word: Word) -> str:
        return f"{word['text']!r} at x={word['x0']:.1f} top={word['top']:.1f}"

    rows: List[str] = []
    source_pages, generated_pages = _extract_words(source_pdf), _extract_words(generated_pdf)
    for index in range(max(len(source_pages), len(generated_pages))):
        source = source_pages[index] if index < len(source_pages) else []
        generated = generated_pages[index] if index < len(generated_pages) else []
        pairs = _align_words(source, generated)
        matched_source = {i for i, _ in pairs}
        matched_generated = {j for _, j in pairs}
        missing = [source[i] for i in range(len(source)) if i not in matched_source]
        extra = [generated[j] for j in range(len(generated)) if j not in matched_generated]
        breaks = sorted(
            (e for e in _relative_errors(source, generated, pairs) if math.hypot(e[2], e[3]) >= _MOVED_PT),
            key=lambda e: -math.hypot(e[2], e[3]),
        )
        rows.append(f"--- page {index}: {len(pairs)} matched, {len(missing)} missing, {len(extra)} extra")
        rows += [f"  missing {fmt(w)}" for w in missing[:_DETAILS_MAX_ROWS]]
        rows += [f"  extra   {fmt(w)}" for w in extra[:_DETAILS_MAX_ROWS]]
        rows += [
            f"  break   {fmt(source[i])}: off by dx={dx:+.1f} dy={dy:+.1f} relative to the word before it"
            for i, _, dx, dy in breaks[:_DETAILS_MAX_ROWS]
        ]
    return "\n".join(rows)


def apply_image_scores(report: LayoutReport, image_scores: Dict[int, Tuple[float, int]]) -> LayoutReport:
    """A copy of `report` with the pages in `image_scores` ({page index:
    (score, source rotation)}) re-scored from images, and the document
    score recomputed."""
    pages = [
        replace(
            page, score=image_scores[page.page_index][0], method="image",
            source_rotation_deg=image_scores[page.page_index][1],
            matched=0, mean_dx_pt=None, mean_dy_pt=None,
        )
        if page.page_index in image_scores else page
        for page in report.pages
    ]
    return replace(report, pages=pages, score=_document_score(pages, report.source_pages, report.generated_pages))


def _source_pages_without_usable_text(pdf_path: Path) -> List[int]:
    with pdfplumber.open(str(pdf_path)) as pdf:
        return [
            index for index, page in enumerate(pdf.pages)
            if not has_text_layer(page) or text_layer_is_garbled(page)
        ]


def _page_image(pdf_path: Path, index: int) -> Optional[Image.Image]:
    with pdfplumber.open(str(pdf_path)) as pdf:
        if index >= len(pdf.pages):
            return None
        return pdf.pages[index].to_image(resolution=_IMAGE_METRIC_DPI).original.convert("RGB")


def _image_scores(source_pdf: Path, generated_pdf: Path, page_indexes: List[int]) -> Dict[int, Tuple[float, int]]:
    scores: Dict[int, Tuple[float, int]] = {}
    for index in page_indexes:
        generated = _page_image(generated_pdf, index)
        # A generated page that doesn't exist reproduces nothing.
        scores[index] = image_layout_score(_page_image(source_pdf, index), generated) if generated else (0.0, 0)
    return scores


def measure_layout_fidelity(source_pdf: Path, generated_pdf: Path) -> LayoutReport:
    report = compare_page_words(_extract_words(source_pdf), _extract_words(generated_pdf))
    image_pages = _source_pages_without_usable_text(source_pdf)
    if not image_pages:
        return report
    return apply_image_scores(report, _image_scores(source_pdf, generated_pdf, image_pages))


def measure_image_layout_fidelity(source_images: List[Image.Image], generated_pdf: Path) -> LayoutReport:
    """For a source that is only page images (a photo or scan file, no
    PDF): there are no source text layer to read, so every page is scored
    from images, the same way as a PDF page without a usable text layer."""
    with pdfplumber.open(str(generated_pdf)) as pdf:
        n_generated = len(pdf.pages)
    pages: List[PageReport] = []
    for index, source in enumerate(source_images):
        generated = _page_image(generated_pdf, index)
        score, rotation = image_layout_score(source, generated) if generated else (0.0, 0)
        pages.append(PageReport(
            page_index=index, source_words=0, generated_words=0, matched=0, score=score,
            mean_dx_pt=None, mean_dy_pt=None, method="image", source_rotation_deg=rotation,
        ))
    n_source = len(source_images)
    return LayoutReport(
        source_pages=n_source, generated_pages=n_generated,
        score=_document_score(pages, n_source, n_generated), pages=pages,
    )


def write_report(report: LayoutReport, path: Path) -> None:
    path.write_text(json.dumps(report.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")


def run_corpus(
    pdf_paths: List[Path], out_dir: Path, seed: int = 42, locale: str = "ru_RU"
) -> Dict[str, float]:
    """compare_to_source (LibreOffice renderer) on every PDF, one output
    folder each; returns {pdf file name: layout score}."""
    from .compare_to_source import compare_fill_to_source

    scores: Dict[str, float] = {}
    for pdf_path in pdf_paths:
        result = compare_fill_to_source(
            pdf_path, out_dir / pdf_path.stem, seed=seed, locale=locale, renderer="libreoffice"
        )
        report = json.loads(Path(result["layout_metrics"]).read_text(encoding="utf-8"))
        scores[pdf_path.name] = report["score"]
        print(f"{report['score']:.3f}  {pdf_path.name}")
    return scores


def compare_to_baseline(scores: Dict[str, float], baseline: Dict[str, float], tolerance: float) -> List[str]:
    """Documents whose score dropped by more than `tolerance` vs baseline."""
    return [
        f"{name}: {baseline[name]:.3f} -> {score:.3f}"
        for name, score in sorted(scores.items())
        if name in baseline and score < baseline[name] - tolerance
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, help="source PDF (with --generated: score one pair)")
    parser.add_argument("--generated", type=Path, help="generated PDF to compare against --source")
    parser.add_argument("--details", action="store_true", help="with --source/--generated: list missing, extra and moved words")
    parser.add_argument("--corpus", type=Path, help="folder of source PDFs to run the whole pipeline on")
    parser.add_argument("--out", type=Path, default=Path("out/layout"))
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--locale", type=str, default="ru_RU")
    parser.add_argument("--baseline", type=Path, help="JSON {pdf name: score} from an earlier --corpus run")
    parser.add_argument("--tolerance", type=float, default=0.02, help="allowed score drop vs --baseline")
    parser.add_argument("--update-baseline", action="store_true", help="write this run's scores to --baseline")
    args = parser.parse_args()

    if args.source and args.generated:
        report = measure_layout_fidelity(args.source, args.generated)
        print(report.summary())
        if args.details:
            print(word_table(args.source, args.generated))
        return
    if not args.corpus:
        parser.error("pass --source and --generated, or --corpus")

    pdf_paths = sorted(args.corpus.glob("*.pdf"))
    if not pdf_paths:
        raise SystemExit(f"no .pdf files in {args.corpus}")
    scores = run_corpus(pdf_paths, args.out, seed=args.seed, locale=args.locale)
    mean = sum(scores.values()) / len(scores)
    print(f"mean layout score: {mean:.3f} over {len(scores)} document(s)")
    (args.out / "scores.json").write_text(json.dumps(scores, indent=2, ensure_ascii=False), encoding="utf-8")

    if args.baseline:
        if args.update_baseline or not args.baseline.exists():
            args.baseline.write_text(json.dumps(scores, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"baseline written to {args.baseline}")
            return
        regressions = compare_to_baseline(
            scores, json.loads(args.baseline.read_text(encoding="utf-8")), args.tolerance
        )
        if regressions:
            print("REGRESSIONS (score dropped more than the tolerance):\n  " + "\n  ".join(regressions))
            sys.exit(1)
        print("no regressions vs baseline")


if __name__ == "__main__":
    main()
