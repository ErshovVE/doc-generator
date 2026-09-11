"""Extract a structural template from a real PDF (+ optional screenshots).

    python -m docgen.extract --input contract.pdf --output templates/contract_v1.yaml
    python -m docgen.extract --input scan.pdf --vision-backend dots_ocr --output templates/scan.yaml
"""
from __future__ import annotations

import argparse
from pathlib import Path

from .pipeline import extract_template, write_template


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", type=Path, required=True, help="source PDF")
    parser.add_argument("--screenshot", type=Path, action="append", default=[], help="extra page image(s), repeatable")
    parser.add_argument("--vision-backend", choices=["none", "dots_ocr", "paddleocr_vl"], default="none")
    parser.add_argument("--output", type=Path, required=True, help="template YAML path")
    parser.add_argument("--dpi", type=int, default=200)
    parser.add_argument("--save-renders", action="store_true", help="keep the per-page PNGs next to --output")
    args = parser.parse_args()

    if not args.input.exists():
        raise SystemExit(f"input PDF does not exist: {args.input}")

    try:
        doc = extract_template(
            args.input,
            screenshots=args.screenshot,
            vision_backend_name=args.vision_backend,
            dpi=args.dpi,
            save_renders=args.save_renders,
            render_dir=args.output.parent / f"{args.output.stem}_renders",
        )
    except NotImplementedError as exc:
        raise SystemExit(str(exc)) from exc

    write_template(doc, args.output)
    print(f"template written to {args.output}")


if __name__ == "__main__":
    main()
