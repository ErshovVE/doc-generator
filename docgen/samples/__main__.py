"""CLI entry point: generate synthetic .docx documents from a built-in
sample template (letter, bank statement, receipt, delivery note, contract,
service act, rental agreement) via docgen.fill, with no PDF/YAML needed.

    python -m docgen.samples --kind letter --out out/ --n-documents 3 --seed 1
    python -m docgen.samples --kind rental_agreement --out out/ --preview

Existed originally as one-off scripts run ad hoc through the Bash tool to
demo/QA docgen.fill during development -- promoted to a real CLI so the
same sample documents are reproducible without re-writing that script.
"""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import List, Optional

from ..builder import build_docx
from ..extract.schema import TemplateDocument, TemplatePage
from ..fill.pipeline import fill_template
from ..style import StyleSampler, fill_style_config
from .templates import DEFAULT_LOGO_DIR, SAMPLE_KINDS, build_sample_blocks


def _generate_one(
    kind: str, index: int, doc_seed: Optional[int], locale: str, local_image_dirs: List[str], out_dir: Path
) -> str:
    doc = TemplateDocument(
        source_pdf=f"<built-in sample: {kind}>",
        extracted_at="1970-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=build_sample_blocks(kind),
    )
    blocks = fill_template(doc, seed=doc_seed, locale=locale, local_image_dirs=local_image_dirs)
    # fill_style_config(), not RandomStyleConfig() -- these sample documents
    # should render as one coherent document, not a per-block random
    # patchwork of fonts/colors/orientation (see fill_style_config's
    # docstring in docgen/style.py for what that looked like before this fix).
    sampler = StyleSampler(fill_style_config(), seed=doc_seed)
    docx = build_docx(blocks, sampler)
    out_path = out_dir / f"{index:04d}_{kind}_seed{doc_seed}.docx"
    docx.save(str(out_path))
    return f"{out_path.name}: {len(blocks)} blocks"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kind", required=True, choices=sorted(SAMPLE_KINDS), help="which built-in sample template to fill")
    parser.add_argument("--out", type=Path, default=Path("out"))
    parser.add_argument("--n-documents", type=int, default=1)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--locale", type=str, default="ru_RU")
    parser.add_argument(
        "--local-image-dir",
        action="append",
        default=None,
        help=(
            "repeatable; local image folder(s) to fill image blocks (e.g. 'letter''s letterhead "
            f"logo) from. Defaults to the bundled placeholder logo ({DEFAULT_LOGO_DIR}); pass "
            "your own to see a real image instead, or --local-image-dir '' to insert no image at all."
        ),
    )
    parser.add_argument(
        "--preview", action="store_true",
        help="also render a .png preview of the first generated document (requires mammoth+playwright; see docgen/samples/preview.py)",
    )
    args = parser.parse_args()

    local_image_dirs = args.local_image_dir if args.local_image_dir is not None else [DEFAULT_LOGO_DIR]
    local_image_dirs = [d for d in local_image_dirs if d]  # '' opts out of any image source

    args.out.mkdir(parents=True, exist_ok=True)
    print(f"generating {args.n_documents} '{args.kind}' document(s) into {args.out}/")

    first_docx_path: Optional[Path] = None
    for i in range(args.n_documents):
        doc_seed = None if args.seed is None else args.seed + i
        report = _generate_one(args.kind, i, doc_seed, args.locale, local_image_dirs, args.out)
        print(f"[{i + 1}/{args.n_documents}] {report}")
        if i == 0:
            first_docx_path = args.out / report.split(":")[0]

    if args.preview and first_docx_path is not None:
        from .preview import render_preview_png

        png_path = first_docx_path.with_suffix(".png")
        render_preview_png(first_docx_path, png_path)
        print(f"preview written to {png_path}")


if __name__ == "__main__":
    main()
