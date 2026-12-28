"""Stands in for LibreOffice in document preview tests (tests/test_document_preview.py).

Called like soffice: ``fake_soffice.py -env:UserInstallation=... --headless ... --convert-to pdf --outdir OUT IN``.
FAKE_SOFFICE_MODE: ok (default) writes OUT/<input stem>.pdf with FAKE_SOFFICE_PAGES pages; sleep hangs; fail exits
1 without output; garbage writes a file that is not a PDF. FAKE_SOFFICE_LOG, when set, receives the arguments.
"""

import json
import os
import sys
import time
from pathlib import Path


def main() -> int:
    args = sys.argv[1:]
    log = os.environ.get("FAKE_SOFFICE_LOG")
    if log:
        Path(log).write_text(json.dumps({"args": args, "cwd": os.getcwd(), "home": os.environ.get("HOME")}), encoding="utf-8")
    mode = os.environ.get("FAKE_SOFFICE_MODE", "ok")
    if mode == "sleep":
        time.sleep(60)
        return 0
    if mode == "fail":
        sys.stderr.write("fake converter failure\n")
        return 1
    out_dir = Path(args[args.index("--outdir") + 1])
    source = Path(args[-1])
    target = out_dir / f"{source.stem}.pdf"
    if mode == "garbage":
        target.write_bytes(b"this is not a pdf")
        return 0
    import pymupdf as fitz

    document = fitz.open()
    for number in range(int(os.environ.get("FAKE_SOFFICE_PAGES", "3"))):
        page = document.new_page()
        page.insert_text((72, 72), f"Converted {source.name} page {number + 1}")
    target.write_bytes(document.tobytes())
    return 0


if __name__ == "__main__":
    sys.exit(main())
