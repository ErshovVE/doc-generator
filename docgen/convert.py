"""
DOCX -> PDF conversion, as its own script/module -- generation and
conversion are separate concerns: a generated .docx has no page/position
information until it's rendered, and rendering is a separate, swappable step.

    python -m docgen.convert --input out --output out_pdf
    python -m docgen.convert --input out/demo/0000_fake_seed42.docx --output out_pdf

Uses headless LibreOffice by default (auto-detected, or point SOFFICE_PATH
at soffice.exe). This is the same find_soffice()/convert_docx_to_pdf() the
contract tests in tests/_pdf_contract_utils.py exercise -- that test suite
is exactly how you'd validate a *different* converter (docx2pdf, Gotenberg,
...) before swapping it in here.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

_SOFFICE_CANDIDATES = [
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    "/usr/bin/soffice",
    "/usr/lib/libreoffice/program/soffice",
    "/opt/libreoffice/program/soffice",
    "/Applications/LibreOffice.app/Contents/MacOS/soffice",
]


def find_soffice() -> str | None:
    env_path = os.environ.get("SOFFICE_PATH")
    if env_path and Path(env_path).exists():
        return env_path
    for name in ("soffice", "soffice.exe"):
        found = shutil.which(name)
        if found:
            return found
    for candidate in _SOFFICE_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    return None


def convert_docx_to_pdf(docx_path: Path, out_dir: Path, soffice_path: str, timeout: int = 90) -> Path:
    """Convert one docx to PDF via headless LibreOffice.

    Each call gets its own -env:UserInstallation profile dir so batch/
    parallel conversions don't collide on LibreOffice's single-profile
    lock (see the research doc's LibreOffice section for why that matters).
    The profile lives in a temp dir that's removed afterwards -- it used to
    be created inside `out_dir` and never cleaned up, leaving a multi-MB
    `_profile_<uuid>` folder next to every converted PDF.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    # Мусор от предыдущего упавшего soffice (.~lock.<name>.pdf#) блокирует повторную
    # конверсию в тот же outdir (Io Abort 0x11b). Чистим только локи ЭТОГО документа:
    # параллельные конверсии делят один outdir, и снос чужого живого лока роняет
    # соседний поток. На Windows unlink открытого файла даёт OSError -- не падаем.
    for junk in out_dir.glob(f".~lock.{docx_path.stem}*"):
        try:
            junk.unlink(missing_ok=True)
        except OSError:
            pass
    profile_dir = Path(tempfile.mkdtemp(prefix="docgen_soffice_profile_"))
    try:
        return _run_soffice_convert(docx_path, out_dir, soffice_path, profile_dir, timeout)
    finally:
        # ignore_errors: on Windows a just-exited soffice can briefly keep a
        # profile file locked -- a leftover temp dir must not fail the call.
        shutil.rmtree(profile_dir, ignore_errors=True)


def _run_soffice_convert(docx_path: Path, out_dir: Path, soffice_path: str, profile_dir: Path, timeout: int) -> Path:
    cmd = [
        soffice_path,
        "--headless",
        "--norestore",
        "--nolockcheck",
        "--nodefault",
        f"-env:UserInstallation={profile_dir.as_uri()}",
        "--convert-to",
        "pdf",
        "--outdir",
        str(out_dir),
        str(docx_path),
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"LibreOffice conversion timed out after {timeout}s.\ncommand: {' '.join(cmd)}"
        ) from exc
    pdf_path = out_dir / (docx_path.stem + ".pdf")

    # LibreOffice can exit 0 and still not produce a usable PDF -- never
    # trust the exit code alone.
    if not pdf_path.exists() or pdf_path.stat().st_size < 200:
        raise RuntimeError(
            "LibreOffice conversion did not produce a usable PDF.\n"
            f"command: {' '.join(cmd)}\n"
            f"returncode: {result.returncode}\n"
            f"stdout: {result.stdout.decode(errors='replace')}\n"
            f"stderr: {result.stderr.decode(errors='replace')}"
        )
    return pdf_path


def convert_batch(input_path: Path, output_dir: Path, soffice_path: str) -> list[Path]:
    docx_paths = [input_path] if input_path.is_file() else sorted(input_path.glob("*.docx"))
    results = []
    for docx_path in docx_paths:
        pdf_path = convert_docx_to_pdf(docx_path, output_dir, soffice_path)
        results.append(pdf_path)
        print(f"{docx_path.name} -> {pdf_path}")
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", type=Path, default=Path("out"), help="a .docx file or a directory of .docx files")
    parser.add_argument("--output", type=Path, default=Path("out_pdf"))
    args = parser.parse_args()

    soffice_path = find_soffice()
    if not soffice_path:
        raise SystemExit(
            "LibreOffice (soffice) not found. Install it, or set SOFFICE_PATH "
            "to soffice(.exe), then rerun."
        )

    if not args.input.exists():
        raise SystemExit(f"input path does not exist: {args.input}")

    pdf_paths = convert_batch(args.input, args.output, soffice_path)
    print(f"converted {len(pdf_paths)} file(s) into {args.output}/")


if __name__ == "__main__":
    main()
