"""INF-11: a dependency update must not change what the tool reads from a document.

Every binary fixture in the repository (PDF, DOCX, XLSX, PPTX, XLS, DOC, scanned PDF, PNG) is extracted and
compared with `fixtures/extraction_manifest.json`: the word count may move by 2% (a parser may join or split a
token differently) and every pinned phrase must still be there. pypdf, python-docx, openpyxl, python-pptx,
xlrd, olefile, pypdfium2, pytesseract and Pillow are all exercised, so a Dependabot bump of any of them is
tested on real files before it can merge.

Refresh after an intended change:  uv run python tests/test_extraction_regression.py --write   (review the diff)

Formats behind an optional extra skip when the extra (or the tesseract binary) is missing, except when
`READINESS_REQUIRE_EXTRAS=1` (the CI `extras` job): there a skip would hide exactly what the job is for."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from readiness.ingestion.extract import extract_document

TESTS = Path(__file__).parent
MANIFEST = TESTS / "fixtures" / "extraction_manifest.json"
BINARY = {".pdf", ".docx", ".xlsx", ".pptx", ".xls", ".doc", ".png", ".jpg", ".jpeg", ".tif", ".tiff"}
OFFICE = {".pptx", ".xls", ".doc"}
WORD_TOLERANCE = 0.02
PHRASES_PER_FILE = 4
PHRASE_WORDS = 4


def binary_fixtures() -> list[Path]:
    roots = [TESTS / "fixtures", TESTS / "evals" / "packs"]
    return sorted(p for root in roots for p in root.rglob("*") if p.is_file() and p.suffix.lower() in BINARY)


def _words(text: str) -> list[str]:
    return text.split()


def _pin(path: Path) -> dict:
    result = extract_document(path.name, path.read_bytes())
    words = _words(result.text)
    # evenly spaced runs of words: start, middle and end of the document must all still be read
    starts = [round(i * max(len(words) - PHRASE_WORDS, 0) / (PHRASES_PER_FILE - 1)) for i in range(PHRASES_PER_FILE)]
    phrases = sorted({" ".join(words[s : s + PHRASE_WORDS]) for s in starts if words})
    return {"words": len(words), "ocr_pages": result.ocr_pages, "error": result.error, "phrases": phrases}


def _missing_requirement(path: Path, pinned: dict) -> str | None:
    if path.suffix.lower() in OFFICE:
        try:
            import olefile  # noqa: F401
            import pptx  # noqa: F401
            import xlrd  # noqa: F401
        except ImportError:
            return "office extra not installed"
    if pinned.get("ocr_pages"):
        try:
            import pypdfium2  # noqa: F401
            import pytesseract  # noqa: F401
        except ImportError:
            return "ocr extra not installed"
        if shutil.which("tesseract") is None:
            return "tesseract binary not installed"
    return None


def _manifest() -> dict[str, dict]:
    return json.loads(MANIFEST.read_text())


FIXTURES = binary_fixtures()


def test_manifest_lists_every_binary_fixture():
    assert sorted(_manifest()) == [p.relative_to(TESTS).as_posix() for p in FIXTURES], (
        "run `uv run python tests/test_extraction_regression.py --write` after adding or removing a fixture"
    )
    assert {p.suffix.lower() for p in FIXTURES} >= {".pdf", ".docx", ".xlsx", ".pptx", ".xls", ".doc", ".png"}


@pytest.mark.parametrize("path", FIXTURES, ids=[p.name for p in FIXTURES])
def test_extraction_matches_the_manifest(path: Path):
    pinned = _manifest()[path.relative_to(TESTS).as_posix()]
    missing = _missing_requirement(path, pinned)
    if missing:
        if os.environ.get("READINESS_REQUIRE_EXTRAS") == "1":
            pytest.fail(f"{missing}, and READINESS_REQUIRE_EXTRAS=1 forbids skipping")
        pytest.skip(missing)
    result = extract_document(path.name, path.read_bytes())
    assert result.error == pinned["error"]
    text = " ".join(_words(result.text))
    words = len(_words(result.text))
    allowed = max(2, round(pinned["words"] * WORD_TOLERANCE))
    assert abs(words - pinned["words"]) <= allowed, f"{path.name}: {words} words, pinned {pinned['words']}"
    assert result.ocr_pages == pinned["ocr_pages"]
    if pinned["ocr_pages"]:
        return  # OCR output may differ by a character between tesseract builds; the word count is the check
    lost = [phrase for phrase in pinned["phrases"] if phrase not in text]
    assert not lost, f"{path.name}: no longer extracted: {lost}"


if __name__ == "__main__":
    if "--write" not in sys.argv:
        sys.exit("usage: uv run python tests/test_extraction_regression.py --write")
    data = {p.relative_to(TESTS).as_posix(): _pin(p) for p in binary_fixtures()}
    MANIFEST.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    for name, pinned in data.items():
        print(f"{pinned['words']:>6} words  ocr_pages={pinned['ocr_pages']}  {name}")
