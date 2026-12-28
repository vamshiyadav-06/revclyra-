"""Private subprocess protocol; never import application/database/provider clients."""
import json
from pathlib import Path
import sys


def main():
    work = Path.cwd()
    request = json.loads((work / "request.json").read_text(encoding="utf-8"))
    root = Path(__file__).resolve().parents[3]
    sys.path.insert(0, str(root))
    output = work / "result.json"
    try:
        if request["require_sandbox"]:
            from backend.app.services.linux_parser_sandbox import apply_sandbox
            apply_sandbox(work, root, request["memory_mb"], request["cpu_seconds"])
        from backend.app.services import document_extractor as extractor
        operation = request["operation"]
        if operation == "document":
            result = extractor.extract_document(request["filename"], (work / "input.dat").read_bytes(),
                                                structured=bool(request.get("structured")))
        elif operation == "pdf_count":
            result = extractor.pdf_page_count(work / "input.dat")
        elif operation == "pdf_pages":
            cleaner = extractor.clean_knowledge_text if request.get("knowledge") else extractor.clean_extracted_text
            result = extractor.extract_pdf_pages(work / "input.dat", request["first"], request["last"], cleaner)
        elif operation == "vision_image":
            from backend.app.services.image_vision_service import _prepare_image
            result = _prepare_image((work / "input.dat").read_bytes())
        else:
            raise ValueError("Unknown parser operation")
        payload = {"ok": True, "result": result}
    except Exception as exc:
        # Neither file contents, filenames, exception messages nor credentials go
        # into worker diagnostics or a public response.
        payload = {"ok": False, "kind": type(exc).__name__}
    output.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
