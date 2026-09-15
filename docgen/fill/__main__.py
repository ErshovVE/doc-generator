"""CLI entry point: refill an extracted template into N synthetic .docx files.

    python -m docgen.fill --template templates/contract_v1.yaml --out out/ --n-documents 5 --seed 1 --locale ru_RU
"""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import List, Optional

from ..builder import build_docx
from ..style import StyleSampler, fill_style_config
from .pipeline import dominant_font, fill_template, is_landscape_page, load_template

_LETTER_SIZE_PT = (612.0, 792.0)
_PAGE_SIZE_TOLERANCE_PT = 10.0


def _page_size_name(doc) -> str:
    if not doc.pages:
        return "A4"
    page = doc.pages[0]
    w, h = sorted((page.width_pt, page.height_pt))
    letter_w, letter_h = sorted(_LETTER_SIZE_PT)
    if abs(w - letter_w) < _PAGE_SIZE_TOLERANCE_PT and abs(h - letter_h) < _PAGE_SIZE_TOLERANCE_PT:
        return "Letter"
    return "A4"


def _fill_one_document(
    template_path: Path,
    index: int,
    doc_seed: Optional[int],
    locale: str,
    local_image_dirs: List[str],
    out_dir: Path,
) -> str:
    doc = load_template(template_path)
    blocks = fill_template(doc, seed=doc_seed, locale=locale, local_image_dirs=local_image_dirs)
    # fill_style_config(), not RandomStyleConfig() -- a real extracted
    # document should render as one coherent document, not a per-block
    # random patchwork of fonts/colors/orientation (see fill_style_config's
    # docstring for what that looked like before this fix). base_font/
    # landscape/page_size reflect this specific document's own extracted
    # style/geometry -- most blocks now carry their own extracted font/
    # size/color/weight directly (see ContentBlock.font_name et al.), so
    # base_font here is only the fallback for anything that didn't.
    config = fill_style_config(
        base_font=dominant_font(blocks), landscape=is_landscape_page(doc), page_size=_page_size_name(doc)
    )
    sampler = StyleSampler(config, seed=doc_seed)
    docx = build_docx(blocks, sampler)
    out_path = out_dir / f"{index:04d}_{template_path.stem}_seed{doc_seed}.docx"
    docx.save(str(out_path))
    return f"{out_path.name}: {len(blocks)} blocks"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--template", type=Path, required=True, help="TemplateDocument YAML from docgen.extract")
    parser.add_argument("--out", type=Path, default=Path("out"))
    parser.add_argument("--n-documents", type=int, default=1)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--locale", type=str, default="en_US")
    parser.add_argument(
        "--local-image-dir",
        action="append",
        default=[],
        help="repeatable; local image folder(s) to fill image blocks from",
    )
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    print(f"filling {args.n_documents} document(s) from {args.template} into {args.out}/")

    for i in range(args.n_documents):
        doc_seed = None if args.seed is None else args.seed + i
        report = _fill_one_document(args.template, i, doc_seed, args.locale, args.local_image_dir, args.out)
        print(f"[{i + 1}/{args.n_documents}] {report}")


if __name__ == "__main__":
    main()
