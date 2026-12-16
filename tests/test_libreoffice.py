"""Real LibreOffice round trips: creation, conversion, recalculation, concurrency, previews."""

import asyncio
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from sandbox import libreoffice as lo
from sandbox import office_server as office

pytestmark = pytest.mark.skipif(not lo.available(), reason="LibreOffice (soffice) is not installed")

MARKDOWN_DECK = """# Demo deck

# Part one

## Bullets
- one
  - nested
- two

## Table
| A | B |
|---|---|
| 1 | 2 |
"""


@pytest.fixture
def workspace(tmp_path):
    with patch.object(office, "WORKSPACE", tmp_path):
        yield tmp_path


def test_markdown_parser_blocks():
    blocks = office.parse_markdown("# T\n\npara **bold**\n\n- a\n  - b\n\n1. x\n\n| h |\n|---|\n| v |\n")
    kinds = [b["type"] for b in blocks]
    assert kinds == ["heading", "paragraph", "bullets", "numbered", "table"]
    assert blocks[1]["text"] == "para bold"
    assert blocks[2]["items"] == ["a", "  b"]
    assert blocks[4]["headers"] == ["h"] and blocks[4]["rows"] == [["v"]]


def test_slides_from_markdown_dividers_and_tables():
    title, slides = office.slides_from_markdown(MARKDOWN_DECK)
    assert title == "Demo deck"
    assert [s.section for s in slides] == [True, False, False]
    assert slides[1].bullets == ["one", "  nested", "two"] and slides[2].table.rows == [["1", "2"]]


async def test_docx_from_markdown_converts_to_pdf_and_previews(workspace):
    created = await office.create_document(office.CreateDocumentRequest(
        path="r.docx", title="Report", markdown="## Intro\nHello\n\n- a\n  - b\n\n| x | y |\n|---|---|\n| 1 | 2 |\n"))
    assert created.success, created.error
    pdf = await office.convert_to_pdf(office.ConvertToPdfRequest(source_path="r.docx", output_dir=str(workspace)))
    assert pdf.success, pdf.error
    inspected = await office.inspect_document(office.InspectRequest(path="r.pdf", include_text=True))
    assert inspected.metadata["num_pages"] == 1 and "Hello" in inspected.metadata["text"]
    shot = await office.preview(office.PreviewRequest(path="r.docx", pages=1))
    assert shot.success and Path(shot.artifacts[0]).stat().st_size > 1000


async def test_pptx_has_cover_dividers_tables_notes_and_renders(workspace):
    created = await office.create_presentation(office.CreatePresentationRequest(
        path="d.pptx", title="Deck", subtitle="Sub", author="Me", markdown=MARKDOWN_DECK,
        slides=[office.SlideSpec(title="Extra", bullets=["x"], notes="say this")]))
    assert created.success, created.error
    assert created.metadata["slides_count"] == 5 and created.metadata["tables_count"] == 1
    info = await office.inspect_document(office.InspectRequest(path="d.pptx"))
    assert [s["title"] for s in info.metadata["slides"]][0] == "Deck"
    assert info.metadata["slides"][1]["title"] == "Extra" and info.metadata["slides"][1]["has_notes"]
    pdf = await office.convert(office.ConvertRequest(source_path="d.pptx", target_format="pdf"))
    assert pdf.success, pdf.error
    assert (await office.inspect_document(office.InspectRequest(path="d.pdf"))).metadata["num_pages"] == 5


async def test_spreadsheet_formulas_are_recalculated_with_cached_values(workspace):
    result = await office.create_spreadsheet(office.CreateSpreadsheetRequest(path="b.xlsx", sheets=[
        office.SpreadsheetSheet(name="Q", headers=["k", "v"], rows=[["a", 10], ["b", 32]], formulas=[
            office.SpreadsheetFormula(cell="B4", formula="=SUM(B2:B3)", label="Total")])]))
    assert result.success, result.error
    assert result.metadata["formula_results"] == {"Q!B4": 42}
    import openpyxl
    assert openpyxl.load_workbook(workspace / "b.xlsx", data_only=True)["Q"]["B4"].value == 42
    assert openpyxl.load_workbook(workspace / "b.xlsx")["Q"]["B4"].value == "=SUM(B2:B3)"  # formula preserved


async def test_formula_errors_are_reported_not_hidden(workspace):
    result = await office.create_spreadsheet(office.CreateSpreadsheetRequest(path="e.xlsx", sheets=[
        office.SpreadsheetSheet(name="S", rows=[[1, 0]], formulas=[office.SpreadsheetFormula(cell="C1", formula="=A1/B1")])]))
    assert not result.success and "C1" in result.error and result.metadata["formula_errors"]


async def test_parallel_conversions_all_succeed(workspace):
    await office.create_document(office.CreateDocumentRequest(path="p.docx", title="P", markdown="## A\ntext"))
    results = await asyncio.gather(*[
        office.convert(office.ConvertRequest(source_path="p.docx", target_format="pdf", output_dir=str(workspace / f"o{i}")))
        for i in range(5)])
    assert all(r.success for r in results), [r.error for r in results]


async def test_conversion_errors_are_specific(workspace):
    (workspace / "a.txt").write_text("hi")
    assert "Unsupported target" in (await office.convert(office.ConvertRequest(source_path="a.txt", target_format="exe"))).error
    assert "not found" in (await office.convert(office.ConvertRequest(source_path="nope.docx"))).error
    same = await office.convert(office.ConvertRequest(source_path="a.txt", target_format="txt"))
    assert not same.success and "overwrite" in same.error


async def test_paths_cannot_escape_workspace_or_read_browser_profiles(workspace):
    (workspace / ".xbrowser").mkdir()
    (workspace / ".xbrowser" / "x.docx").write_bytes(b"x")
    assert not (await office.inspect_document(office.InspectRequest(path="../etc/passwd"))).success
    assert not (await office.inspect_document(office.InspectRequest(path=".xbrowser/x.docx"))).success


async def test_status_smoke_runs_a_real_conversion():
    status = await office.status(smoke=True)
    assert status.success and status.metadata["smoke_pdf_bytes"] > 500


def test_timeout_kills_the_process_group_and_reports(tmp_path, monkeypatch):
    sleeper = tmp_path / "fake-soffice"
    sleeper.write_text("#!/bin/sh\nsleep 30\n")
    sleeper.chmod(0o755)
    monkeypatch.setattr(lo, "SOFFICE", str(sleeper))
    source = tmp_path / "a.txt"
    source.write_text("x")
    with pytest.raises(lo.LibreOfficeError, match="timed out"):
        lo.convert(source, "pdf", tmp_path / "out", timeout=1)
    shutil.rmtree(tmp_path / "out", ignore_errors=True)
