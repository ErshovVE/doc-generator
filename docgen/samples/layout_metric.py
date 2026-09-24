"""
A number for "how close is the generated document's layout to its
source" -- what compare_to_source.py's side_by_side/diff PNGs otherwise
leave to eyeballing.

Both PDFs (the source, and filled.docx rendered to PDF by LibreOffice) go
through the SAME native extractor (docgen/extract/pdf_layout.py::
extract_page_blocks), and each source page's blocks are matched against
the same page's generated blocks. What is compared is where each block
STARTS (its left edge and top), not its width or text -- plus the right
edge of a right-anchored block (right-aligned, or a label with a
right-flush value) and the x of every tab-separated part of a row: docgen.fill
replaces every field with fake data on purpose, so a line's width and
characters are expected to differ even at perfect layout fidelity, while
its position shouldn't.

    from docgen.samples.layout_metric import measure_layout_fidelity
    report = measure_layout_fidelity(Path("form.pdf"), Path("out/filled.pdf"))
    report.score  # 0..1

    python -m docgen.samples.layout_metric --corpus data/ --out out/layout --baseline layout_baseline.json
    python -m docgen.samples.layout_metric --source form.pdf --generated out/compare/filled.pdf --details

Scoring, per source page:
  - blocks are grouped by kind (text / blank line / table / image) and
    matched greedily, closest first, within _MATCH_RADIUS_PT;
  - a matched pair scores 1 - distance / _MATCH_RADIUS_PT, where distance
    is the Euclidean offset between the two blocks' top-left corners
    (for a right-anchored source block, the larger of its left/right edge
    offsets stands in for the horizontal part);
  - page score = sum of pair scores / max(source blocks, generated blocks)
    -- a missing block and an extra one (e.g. a line that wrapped in the
    .docx but not in the source) both cost the same.
Document score = mean page score over source pages, times
source pages / max(source pages, generated pages) -- spilling onto an
extra page is penalized, and a missing page scores 0.

A source page whose text layer is unusable (a scan with none, or a junk
OCR layer -- pdf_layout.text_layer_is_garbled) has no real blocks to
match, so it is scored from the two page IMAGES instead
(image_layout.py: where the ink is, on a coarse grid, with a sideways
scan turned upright first); its PageReport says method="image" and the
rotation used. Before this such a page's junk blocks were matched and
even a faithful reproduction of it scored 0.

The --corpus mode runs compare_to_source's full extract -> fill -> build
-> render pipeline on every PDF in a folder (e.g. the gitignored data/ of
real forms) and prints a score table; with --baseline, it compares against
a previous run's scores and exits non-zero if any document dropped by more
than --tolerance -- a regression check for extraction/builder changes on
the real documents they were tuned on.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pdfplumber

from PIL import Image

from ..extract.pdf_layout import extract_page_blocks, has_text_layer, text_layer_is_garbled
from ..extract.schema import TemplateBlock
from .image_layout import image_layout_score

# Beyond this top-left offset (points) two blocks aren't the same block.
_MATCH_RADIUS_PT = 36.0
# Render resolution for pages scored from images -- the image metric works
# on ~12pt cells, so this is plenty.
_IMAGE_METRIC_DPI = 100


@dataclass
class PageReport:
    page_index: int
    source_blocks: int
    generated_blocks: int
    matched: int
    score: float
    mean_dx_pt: Optional[float]  # signed: generated minus source, over matched pairs
    mean_dy_pt: Optional[float]
    # "blocks" (text blocks matched) or "image" (unusable source text
    # layer: scored from page images, see image_layout.py).
    method: str = "blocks"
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
                f"{page.source_blocks} source / {page.generated_blocks} generated blocks{offsets}"
            )
        return line


def _kind(block: TemplateBlock) -> str:
    if block.type in ("paragraph", "heading", "list"):
        # A fill-in line is a vector rule in a source PDF but a run of "_"
        # in the .docx docgen builds -- both are the same "blank" line.
        return "text" if (block.text or "").replace("_", "").strip() else "blank"
    return block.type


def _extract_pages(pdf_path: Path) -> List[List[TemplateBlock]]:
    with pdfplumber.open(str(pdf_path)) as pdf:
        return [
            [b for b in extract_page_blocks(page, index) if b.bbox is not None]
            for index, page in enumerate(pdf.pages)
        ]


def _right_anchored(block: TemplateBlock) -> bool:
    """A block whose right edge is part of the layout: right-aligned, or a
    label + right-flush value merged with a right tab stop."""
    return block.alignment == "right" or block.right_tab_stop_pt is not None


def _horizontal_offset(source: TemplateBlock, generated: TemplateBlock) -> float:
    """The largest horizontal misplacement of any part of the block: its
    left edge; for a right-anchored source block, its right edge (a
    right-flush value in the wrong place leaves the left edge untouched);
    and for a row joined with tab stops, each tab-separated part's own x
    -- a row whose second column is glued on with a space instead of
    sitting at its x gets no match at all."""
    offsets = [generated.bbox[0] - source.bbox[0]]
    if _right_anchored(source):
        offsets.append(generated.bbox[2] - source.bbox[2])
    source_stops = source.tab_stops_pt or []
    generated_stops = generated.tab_stops_pt or []
    if len(source_stops) != len(generated_stops):
        return _MATCH_RADIUS_PT
    offsets.extend(g - s for s, g in zip(source_stops, generated_stops))
    return max(offsets, key=abs)


def _match_page(source: List[TemplateBlock], generated: List[TemplateBlock]) -> Tuple[float, List[Tuple[float, float]]]:
    """Greedy closest-first matching of same-kind blocks by top-left
    corner. Returns (sum of pair scores, (dx, dy) per matched pair)."""
    candidates = []
    for i, s in enumerate(source):
        for j, g in enumerate(generated):
            if _kind(s) != _kind(g):
                continue
            dx = _horizontal_offset(s, g)
            dy = g.bbox[1] - s.bbox[1]
            distance = math.hypot(dx, dy)
            if distance < _MATCH_RADIUS_PT:
                candidates.append((distance, i, j, dx, dy))
    candidates.sort()
    used_source, used_generated = set(), set()
    total = 0.0
    offsets: List[Tuple[float, float]] = []
    for distance, i, j, dx, dy in candidates:
        if i in used_source or j in used_generated:
            continue
        used_source.add(i)
        used_generated.add(j)
        total += 1.0 - distance / _MATCH_RADIUS_PT
        offsets.append((dx, dy))
    return total, offsets


def compare_page_blocks(
    source_pages: List[List[TemplateBlock]], generated_pages: List[List[TemplateBlock]]
) -> LayoutReport:
    pages: List[PageReport] = []
    for index, source in enumerate(source_pages):
        generated = generated_pages[index] if index < len(generated_pages) else []
        total, offsets = _match_page(source, generated)
        denominator = max(len(source), len(generated))
        pages.append(
            PageReport(
                page_index=index,
                source_blocks=len(source),
                generated_blocks=len(generated),
                matched=len(offsets),
                score=round(total / denominator, 4) if denominator else 1.0,
                mean_dx_pt=round(sum(dx for dx, _ in offsets) / len(offsets), 1) if offsets else None,
                mean_dy_pt=round(sum(dy for _, dy in offsets) / len(offsets), 1) if offsets else None,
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


def block_table(source_pdf: Path, generated_pdf: Path) -> str:
    """Source and generated blocks side by side, page by page, in document
    order (kind, x0, top, x1, text) -- to see WHICH block drifted or went
    missing when a page's score is low."""
    def cell(block: Optional[TemplateBlock]) -> str:
        if block is None:
            return " " * 58
        x0, top, x1, _ = block.bbox
        return f"{_kind(block):5} {x0:6.1f} {top:6.1f} {x1:6.1f} {(block.text or '')[:22]!r:26}"

    rows: List[str] = []
    source_pages, generated_pages = _extract_pages(source_pdf), _extract_pages(generated_pdf)
    for index in range(max(len(source_pages), len(generated_pages))):
        source = source_pages[index] if index < len(source_pages) else []
        generated = generated_pages[index] if index < len(generated_pages) else []
        rows.append(f"--- page {index}: source | generated")
        for i in range(max(len(source), len(generated))):
            rows.append(
                f"{cell(source[i] if i < len(source) else None)} | {cell(generated[i] if i < len(generated) else None)}"
            )
    return "\n".join(rows)


def measure_layout_fidelity(source_pdf: Path, generated_pdf: Path) -> LayoutReport:
    report = compare_page_blocks(_extract_pages(source_pdf), _extract_pages(generated_pdf))
    image_pages = _source_pages_without_usable_text(source_pdf)
    if not image_pages:
        return report
    return apply_image_scores(report, _image_scores(source_pdf, generated_pdf, image_pages))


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
    parser.add_argument("--details", action="store_true", help="with --source/--generated: print both sides' blocks")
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
            print(block_table(args.source, args.generated))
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
