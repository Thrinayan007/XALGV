"""Office automation endpoints for the sandbox tool server.

Create Word, Excel and PowerPoint files, convert between formats with headless LibreOffice,
render pages to PNG so a vision model can check the result, and inspect what was produced.

* .docx / .xlsx / .pptx are written with python-docx / openpyxl / python-pptx.
* LibreOffice does everything that needs a real office engine: PDF export, format conversion,
  spreadsheet recalculation (so formula cells carry computed values) and page rendering.
* ``markdown`` can be supplied instead of structured JSON. Small local models write Markdown
  far more reliably than deeply nested JSON.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

if __package__:
    from . import libreoffice as lo
else:
    import libreoffice as lo

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/tools/office", tags=["office"])

WORKSPACE = Path("/workspace")
ACCENT = "1F497D"


def _resolve_workspace_path(rel_or_abs: str) -> Path:
    p = Path(rel_or_abs)
    if not p.is_absolute():
        p = WORKSPACE / p
    resolved = p.resolve()
    if not resolved.is_relative_to(WORKSPACE.resolve()):
        raise ValueError(f"Path must remain inside /workspace: {rel_or_abs}")
    if any(part.casefold() == ".xbrowser" for part in resolved.parts):
        raise ValueError("Browser profiles are not accessible to office tools")
    return resolved


# ── Request / Response models ────────────────────────────────────────────

class OfficeResponse(BaseModel):
    success: bool
    output: str = ""
    error: str | None = None
    artifacts: list[str] = []
    metadata: dict[str, Any] = {}


class TableData(BaseModel):
    headers: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)


class ImageSpec(BaseModel):
    path: str
    width_in: float = Field(default=5.5, gt=0, le=12)
    caption: str | None = None


class DocumentSection(BaseModel):
    heading: str | None = None
    level: int = 1  # 1, 2, or 3
    content: str | None = None
    bullets: list[str] = Field(default_factory=list)
    numbered: list[str] = Field(default_factory=list)
    table: TableData | None = None
    image: ImageSpec | None = None
    page_break_before: bool = False


class CreateDocumentRequest(BaseModel):
    path: str
    title: str
    subtitle: str | None = None
    author: str | None = None
    sections: list[DocumentSection] = Field(default_factory=list)
    markdown: str | None = None  # Alternative to sections: headings, paragraphs, lists and tables.
    include_page_numbers: bool = True


class SpreadsheetFormula(BaseModel):
    cell: str  # e.g. "B10"
    formula: str  # e.g. "=SUM(B2:B9)"
    label: str | None = None  # optional label e.g. "Total" in adjacent cell


class SpreadsheetSheet(BaseModel):
    name: str = "Sheet1"
    headers: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    formulas: list[SpreadsheetFormula] = Field(default_factory=list)


class CreateSpreadsheetRequest(BaseModel):
    path: str
    sheets: list[SpreadsheetSheet] = Field(default_factory=list)
    recalculate: bool = True  # Round-trip through LibreOffice so formula cells hold computed values.


class SlideSpec(BaseModel):
    title: str = ""
    bullets: list[str] = Field(default_factory=list)  # Prefix with two spaces per indent level.
    content: str | None = None
    table: TableData | None = None
    image: ImageSpec | None = None
    notes: str | None = None
    section: bool = False  # Big divider slide: title (+ content as subtitle).


class CreatePresentationRequest(BaseModel):
    path: str
    title: str
    subtitle: str | None = None
    author: str | None = None
    slides: list[SlideSpec] = Field(default_factory=list)
    markdown: str | None = None  # "# Title" = divider, "## Slide title" + bullets/table/paragraph.
    accent_color: str = Field(default=ACCENT, pattern=r"^[0-9A-Fa-f]{6}$")


class ConvertRequest(BaseModel):
    source_path: str
    target_format: str = "pdf"
    output_dir: str | None = None  # Default: next to the source file.


class ConvertToPdfRequest(BaseModel):
    source_path: str
    output_dir: str = "/workspace"


class PreviewRequest(BaseModel):
    path: str
    pages: int = Field(default=3, ge=1, le=20)
    dpi: int = Field(default=80, ge=40, le=200)


class InspectRequest(BaseModel):
    path: str
    include_text: bool = False


# ── Markdown → structure ─────────────────────────────────────────────────

def _inline_text(token) -> str:
    """Plain text of an inline token: markup is dropped, line breaks become spaces."""
    parts = []
    for child in token.children or []:
        if child.type in {"text", "code_inline"}:
            parts.append(child.content)
        elif child.type in {"softbreak", "hardbreak"}:
            parts.append(" ")
    return "".join(parts).strip() or token.content.strip()


def parse_markdown(markdown: str) -> list[dict[str, Any]]:
    """Return ordered blocks: heading(level,text), paragraph(text), bullets(items), numbered(items), table(headers,rows)."""
    from markdown_it import MarkdownIt

    tokens = MarkdownIt("commonmark").enable("table").parse(markdown)
    blocks: list[dict[str, Any]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.type == "heading_open":
            blocks.append({"type": "heading", "level": int(token.tag[1]), "text": _inline_text(tokens[index + 1])})
            index += 3
        elif token.type == "paragraph_open":
            blocks.append({"type": "paragraph", "text": _inline_text(tokens[index + 1])})
            index += 3
        elif token.type in {"bullet_list_open", "ordered_list_open"}:
            kind = "bullets" if token.type == "bullet_list_open" else "numbered"
            items: list[str] = []
            depth = 0
            index += 1
            while index < len(tokens):
                inner = tokens[index]
                if inner.type in {"bullet_list_open", "ordered_list_open"}:
                    depth += 1
                elif inner.type in {"bullet_list_close", "ordered_list_close"}:
                    if depth == 0:
                        break
                    depth -= 1
                elif inner.type == "inline":
                    items.append("  " * depth + _inline_text(inner))
                index += 1
            blocks.append({"type": kind, "items": items})
            index += 1
        elif token.type == "table_open":
            headers: list[str] = []
            rows: list[list[str]] = []
            row: list[str] = []
            in_head = False
            index += 1
            while index < len(tokens) and tokens[index].type != "table_close":
                inner = tokens[index]
                if inner.type == "thead_open":
                    in_head = True
                elif inner.type == "thead_close":
                    in_head = False
                elif inner.type == "tr_open":
                    row = []
                elif inner.type == "inline":
                    row.append(_inline_text(inner))
                elif inner.type == "tr_close":
                    if in_head:
                        headers = row
                    else:
                        rows.append(row)
                index += 1
            blocks.append({"type": "table", "headers": headers, "rows": rows})
            index += 1
        elif token.type in {"fence", "code_block"}:
            blocks.append({"type": "paragraph", "text": token.content.rstrip()})
            index += 1
        else:
            index += 1
    return blocks


def sections_from_markdown(markdown: str) -> tuple[str | None, list[DocumentSection]]:
    title: str | None = None
    sections: list[DocumentSection] = []
    current: DocumentSection | None = None
    for block in parse_markdown(markdown):
        if block["type"] == "heading":
            if block["level"] == 1 and title is None and not sections and current is None:
                title = block["text"]
                continue
            current = DocumentSection(heading=block["text"], level=min(max(block["level"] - (1 if title else 0), 1), 3))
            sections.append(current)
            continue
        if current is None:
            current = DocumentSection()
            sections.append(current)
        if block["type"] == "paragraph":
            current.content = f"{current.content}\n{block['text']}" if current.content else block["text"]
        elif block["type"] == "bullets":
            current.bullets.extend(block["items"])  # Leading spaces carry the nesting level.
        elif block["type"] == "numbered":
            current.numbered.extend(item.strip() for item in block["items"])
        elif block["type"] == "table" and current.table is None:
            current.table = TableData(headers=block["headers"], rows=block["rows"])
    return title, sections


def slides_from_markdown(markdown: str) -> tuple[str | None, list[SlideSpec]]:
    title: str | None = None
    slides: list[SlideSpec] = []
    current: SlideSpec | None = None
    for block in parse_markdown(markdown):
        if block["type"] == "heading":
            if block["level"] == 1:
                if title is None and not slides:
                    title = block["text"]
                    current = None
                else:
                    current = SlideSpec(title=block["text"], section=True)
                    slides.append(current)
            else:
                current = SlideSpec(title=block["text"])
                slides.append(current)
            continue
        if current is None:
            current = SlideSpec(title=title or "")
            slides.append(current)
        if block["type"] == "paragraph":
            current.content = f"{current.content}\n{block['text']}" if current.content else block["text"]
        elif block["type"] in {"bullets", "numbered"}:
            current.bullets.extend(block["items"])
        elif block["type"] == "table" and current.table is None:
            current.table = TableData(headers=block["headers"], rows=block["rows"])
    return title, slides


# ── Word ─────────────────────────────────────────────────────────────────

def _shade(cell, color: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    props = cell._tc.get_or_add_tcPr()
    shading = OxmlElement("w:shd")
    shading.set(qn("w:val"), "clear")
    shading.set(qn("w:color"), "auto")
    shading.set(qn("w:fill"), color)
    props.append(shading)


def _field(paragraph, instruction: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    element = OxmlElement("w:fldSimple")
    element.set(qn("w:instr"), instruction)
    run = OxmlElement("w:r")
    props = OxmlElement("w:rPr")
    size = OxmlElement("w:sz")
    size.set(qn("w:val"), "18")  # 9 pt, matching the surrounding footer text
    props.append(size)
    run.append(props)
    text = OxmlElement("w:t")
    text.text = "1"
    run.append(text)
    element.append(run)
    paragraph._p.append(element)


@router.post("/create_document", response_model=OfficeResponse)
async def create_document(req: CreateDocumentRequest) -> OfficeResponse:
    """Create a styled Word document (.docx)."""
    try:
        from docx import Document
        from docx.enum.table import WD_TABLE_ALIGNMENT
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Inches, Pt, RGBColor

        dest = _resolve_workspace_path(req.path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        title, sections = req.title, list(req.sections)
        if req.markdown:
            md_title, md_sections = sections_from_markdown(req.markdown)
            sections = sections + md_sections
            title = title or md_title or "Document"

        doc = Document()
        for section in doc.sections:
            section.top_margin = section.bottom_margin = Inches(1)
            section.left_margin = section.right_margin = Inches(1)

        title_para = doc.add_heading(title, level=0)
        title_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        if req.subtitle:
            sub_para = doc.add_paragraph()
            sub_run = sub_para.add_run(req.subtitle)
            sub_run.font.size = Pt(13)
            sub_run.font.italic = True
            sub_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        if req.author:
            auth_para = doc.add_paragraph()
            auth_run = auth_para.add_run(f"Author: {req.author}")
            auth_run.font.size = Pt(10)
            auth_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        doc.add_paragraph()

        tables = images = 0
        for sec in sections:
            if sec.page_break_before:
                doc.add_page_break()
            if sec.heading:
                doc.add_heading(sec.heading, level=min(max(sec.level, 1), 3))
            if sec.content:
                for chunk in sec.content.split("\n"):
                    p = doc.add_paragraph(chunk)
                    p.paragraph_format.space_after = Pt(6)
                    p.paragraph_format.line_spacing = 1.15
            for bullet in sec.bullets:
                level = (len(bullet) - len(bullet.lstrip(" "))) // 2
                style = "List Bullet" if level == 0 else f"List Bullet {min(level + 1, 3)}"
                doc.add_paragraph(bullet.strip(), style=style).paragraph_format.space_after = Pt(3)
            for item in sec.numbered:
                doc.add_paragraph(item.strip(), style="List Number").paragraph_format.space_after = Pt(3)
            if sec.image:
                picture = _resolve_workspace_path(sec.image.path)
                if not picture.is_file():
                    raise FileNotFoundError(f"Image not found: {sec.image.path}")
                doc.add_picture(str(picture), width=Inches(sec.image.width_in))
                doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
                if sec.image.caption:
                    caption = doc.add_paragraph(sec.image.caption)
                    caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    for run in caption.runs:
                        run.font.italic = True
                        run.font.size = Pt(9)
                images += 1
            if sec.table and sec.table.headers:
                data = sec.table
                t = doc.add_table(rows=len(data.rows) + 1, cols=len(data.headers))
                t.alignment = WD_TABLE_ALIGNMENT.CENTER
                t.style = "Table Grid"
                for i, text in enumerate(data.headers):
                    cell = t.rows[0].cells[i]
                    cell.text = str(text)
                    _shade(cell, ACCENT)
                    for r in cell.paragraphs[0].runs:
                        r.font.bold = True
                        r.font.size = Pt(10)
                        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
                for r_idx, row in enumerate(data.rows):
                    for c_idx, value in enumerate(row[: len(data.headers)]):
                        cell = t.rows[r_idx + 1].cells[c_idx]
                        cell.text = str(value)
                        if r_idx % 2 == 1:
                            _shade(cell, "F2F5F9")
                        for r in cell.paragraphs[0].runs:
                            r.font.size = Pt(9.5)
                doc.add_paragraph()
                tables += 1

        if req.include_page_numbers:
            for s in doc.sections:
                p = s.footer.paragraphs[0]
                p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                p.add_run("Page ").font.size = Pt(9)
                _field(p, "PAGE")
                p.add_run(" of ").font.size = Pt(9)
                _field(p, "NUMPAGES")

        doc.core_properties.title = title
        if req.author:
            doc.core_properties.author = req.author
        doc.save(str(dest))
        size = dest.stat().st_size
        return OfficeResponse(
            success=True,
            output=f"Successfully created Word document at {dest.name} ({size:,} bytes, {len(sections)} sections, "
                   f"{tables} table(s), {images} image(s)).",
            artifacts=[str(dest)],
            metadata={"path": str(dest), "file_size": size, "sections_count": len(sections), "tables_count": tables,
                      "images_count": images},
        )
    except Exception as exc:
        logger.exception("Failed to create document")
        return OfficeResponse(success=False, error=f"Document creation error: {exc}")


# ── Excel ────────────────────────────────────────────────────────────────

def _formula_report(path: Path, limit: int = 40) -> tuple[dict[str, Any], list[str]]:
    """Read cached values of every formula cell (needs a LibreOffice-saved file) and list error cells."""
    import openpyxl

    formulas = openpyxl.load_workbook(str(path), data_only=False)
    values = openpyxl.load_workbook(str(path), data_only=True)
    results: dict[str, Any] = {}
    errors: list[str] = []
    for ws in formulas.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    computed = values[ws.title][cell.coordinate].value
                    key = f"{ws.title}!{cell.coordinate}"
                    if len(results) < limit:
                        results[key] = computed
                    if computed is None or (isinstance(computed, str) and computed.startswith("#")):
                        errors.append(f"{key} {cell.value} -> {computed}")
    return results, errors


@router.post("/create_spreadsheet", response_model=OfficeResponse)
async def create_spreadsheet(req: CreateSpreadsheetRequest) -> OfficeResponse:
    """Create a structured Excel workbook (.xlsx)."""
    try:
        import openpyxl
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import column_index_from_string, get_column_letter

        dest = _resolve_workspace_path(req.path)
        dest.parent.mkdir(parents=True, exist_ok=True)

        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        sheets = list(req.sheets) or [SpreadsheetSheet(name="Sheet1")]

        hdr_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
        hdr_fill = PatternFill(start_color=ACCENT, end_color=ACCENT, fill_type="solid")
        side = Side(style="thin", color="D9D9D9")
        thin_border = Border(left=side, right=side, top=side, bottom=side)

        for cfg in sheets:
            ws = wb.create_sheet(title=cfg.name[:31])
            if cfg.headers:
                ws.append(cfg.headers)
                for col in range(1, len(cfg.headers) + 1):
                    cell = ws.cell(row=1, column=col)
                    cell.font, cell.fill = hdr_font, hdr_fill
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                ws.freeze_panes = "A2"
            for row in cfg.rows:
                ws.append(row)
            for row_idx, row in enumerate(ws.iter_rows(min_row=2, max_row=ws.max_row, min_col=1, max_col=ws.max_column), start=2):
                fill = PatternFill(start_color="F2F5F9", end_color="F2F5F9", fill_type="solid") if row_idx % 2 == 0 else None
                for cell in row:
                    cell.border = thin_border
                    if fill:
                        cell.fill = fill
                    if isinstance(cell.value, (int, float)):
                        cell.alignment = Alignment(horizontal="right")
            for f in cfg.formulas:
                cell = ws[f.cell]
                cell.value = f.formula if f.formula.startswith("=") else "=" + f.formula
                cell.font = Font(name="Calibri", size=11, bold=True)
                if f.label:
                    col_idx = column_index_from_string("".join(ch for ch in f.cell if ch.isalpha()))
                    row_num = int("".join(ch for ch in f.cell if ch.isdigit()))
                    if col_idx > 1:
                        label = ws.cell(row=row_num, column=col_idx - 1)
                        label.value = f.label
                        label.font = Font(name="Calibri", size=11, bold=True)
            for col in ws.columns:
                longest = max((len(str(c.value)) for c in col if c.value is not None and not str(c.value).startswith("=")), default=0)
                ws.column_dimensions[get_column_letter(col[0].column)].width = min(max(longest + 4, 12), 60)

        wb.save(str(dest))
        notes: list[str] = []
        metadata: dict[str, Any] = {"path": str(dest), "sheets_count": len(sheets)}
        has_formulas = any(cfg.formulas for cfg in sheets)
        if req.recalculate and has_formulas:
            if not lo.available():
                notes.append("LibreOffice unavailable: formulas were saved but not recalculated.")
            else:
                try:
                    results, errors = await asyncio.to_thread(_recalculate, dest)
                    metadata["formula_results"] = results
                    metadata["formula_errors"] = errors
                    notes.append(f"Recalculated with LibreOffice: {len(results)} formula cell(s) computed"
                                 + (f", {len(errors)} with errors" if errors else ", no errors") + ".")
                except Exception as exc:  # The workbook itself is still valid and returned.
                    notes.append(f"Recalculation skipped: {exc}")
        size = dest.stat().st_size
        metadata["file_size"] = size
        return OfficeResponse(
            success=not metadata.get("formula_errors"),
            error=("Formula errors: " + "; ".join(metadata["formula_errors"][:5])) if metadata.get("formula_errors") else None,
            output=f"Created Excel spreadsheet at {dest.name} ({size:,} bytes, {len(sheets)} sheet(s)). " + " ".join(notes),
            artifacts=[str(dest)],
            metadata=metadata,
        )
    except Exception as exc:
        logger.exception("Failed to create spreadsheet")
        return OfficeResponse(success=False, error=f"Spreadsheet creation error: {exc}")


def _recalculate(path: Path) -> tuple[dict[str, Any], list[str]]:
    """Round-trip through LibreOffice so every formula cell stores its computed value."""
    import openpyxl

    original_sheets = openpyxl.load_workbook(str(path), read_only=True).sheetnames
    with tempfile.TemporaryDirectory(prefix="recalc-") as tmp:
        staged = Path(tmp) / "in" / path.name
        staged.parent.mkdir()
        shutil.copy2(path, staged)
        converted = lo.convert(staged, "xlsx", Path(tmp) / "out")
        results, errors = _formula_report(converted)
        if openpyxl.load_workbook(str(converted), read_only=True).sheetnames != original_sheets:
            raise RuntimeError("LibreOffice changed the sheet names; kept the original file")
        shutil.copy2(converted, path)
    return results, errors


# ── PowerPoint ───────────────────────────────────────────────────────────

def _rgb(hex_color: str):
    from pptx.dml.color import RGBColor

    return RGBColor.from_string(hex_color.upper())


@router.post("/create_presentation", response_model=OfficeResponse)
async def create_presentation(req: CreatePresentationRequest) -> OfficeResponse:
    """Create a 16:9 PowerPoint presentation (.pptx) with real title/body placeholders."""
    try:
        from pptx import Presentation
        from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
        from pptx.util import Emu, Inches, Pt

        dest = _resolve_workspace_path(req.path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        title, slides = req.title, list(req.slides)
        if req.markdown:
            md_title, md_slides = slides_from_markdown(req.markdown)
            slides += md_slides
            title = title or md_title or "Presentation"

        prs = Presentation()
        prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
        W, H = prs.slide_width, prs.slide_height
        accent = _rgb(req.accent_color)
        dark = _rgb("222222")
        margin = Inches(0.7)

        def band(slide, height=Inches(0.28)):
            shape = slide.shapes.add_shape(1, 0, 0, W, height)  # 1 = rectangle
            shape.fill.solid()
            shape.fill.fore_color.rgb = accent
            shape.line.fill.background()
            return shape

        def number(slide, index):
            box = slide.shapes.add_textbox(W - Inches(1.4), H - Inches(0.5), Inches(1.0), Inches(0.35))
            box.text_frame.text = str(index)
            para = box.text_frame.paragraphs[0]
            para.alignment = PP_ALIGN.RIGHT
            para.runs[0].font.size = Pt(12)
            para.runs[0].font.color.rgb = _rgb("7F7F7F")

        def set_title(slide, text, top=Inches(0.55), size=34):
            shape = slide.shapes.title
            shape.left, shape.top, shape.width, shape.height = margin, top, W - 2 * margin, Inches(1.1)
            shape.text_frame.text = text
            shape.text_frame.word_wrap = True
            shape.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
            para = shape.text_frame.paragraphs[0]
            para.alignment = PP_ALIGN.LEFT
            for run in para.runs:
                run.font.size = Pt(size if len(text) < 60 else size - 8)
                run.font.bold = True
                run.font.color.rgb = accent
            return shape

        def fill_bullets(frame, items, size):
            frame.word_wrap = True
            frame.clear()
            for i, raw in enumerate(items):
                level = min((len(raw) - len(raw.lstrip(" "))) // 2, 3)
                para = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
                para.text = raw.strip()
                para.level = level
                para.space_after = Pt(6)
                for run in para.runs:
                    run.font.size = Pt(max(size - 3 * level, 12))
                    run.font.color.rgb = dark

        def body_size(items, width_chars=70):
            lines = sum(max(1, -(-len(item.strip()) // width_chars)) for item in items)
            return 28 if lines <= 5 else 24 if lines <= 7 else 20 if lines <= 10 else 16

        # Title slide.
        cover = prs.slides.add_slide(prs.slide_layouts[0])
        band(cover, Inches(2.2))
        cover.shapes.title.text_frame.text = title
        shape = cover.shapes.title
        shape.left, shape.top, shape.width, shape.height = margin, Inches(0.4), W - 2 * margin, Inches(1.6)
        shape.text_frame.word_wrap = True
        shape.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        cover.shapes._spTree.remove(shape._element)  # Keep the band behind the title.
        cover.shapes._spTree.append(shape._element)
        for para in shape.text_frame.paragraphs:
            para.alignment = PP_ALIGN.LEFT
            for run in para.runs:
                run.font.size = Pt(44 if len(title) < 50 else 34)
                run.font.bold = True
                run.font.color.rgb = _rgb("FFFFFF")
        sub = cover.placeholders[1]
        sub.left, sub.top, sub.width, sub.height = margin, Inches(2.8), W - 2 * margin, Inches(2.0)
        lines = [line for line in (req.subtitle, f"Author: {req.author}" if req.author else None) if line]
        sub.text_frame.text = "\n".join(lines)
        for para in sub.text_frame.paragraphs:
            para.alignment = PP_ALIGN.LEFT
            for run in para.runs:
                run.font.size = Pt(24)
                run.font.color.rgb = dark

        tables = images = 0
        for position, spec in enumerate(slides, start=2):
            if spec.section:
                slide = prs.slides.add_slide(prs.slide_layouts[5])
                band(slide, H)
                shape = slide.shapes.title
                shape.left, shape.top, shape.width, shape.height = margin, Inches(2.6), W - 2 * margin, Inches(1.6)
                shape.text_frame.text = spec.title
                shape.text_frame.word_wrap = True
                for run in shape.text_frame.paragraphs[0].runs:
                    run.font.size, run.font.bold = Pt(44), True
                    run.font.color.rgb = _rgb("FFFFFF")
                shape.text_frame.paragraphs[0].alignment = PP_ALIGN.LEFT
                slide.shapes._spTree.remove(shape._element)
                slide.shapes._spTree.append(shape._element)
            elif spec.table and spec.table.headers:
                slide = prs.slides.add_slide(prs.slide_layouts[5])
                band(slide)
                set_title(slide, spec.title)
                data = spec.table
                rows, cols = len(data.rows) + 1, len(data.headers)
                height = min(Inches(0.5) * rows, Inches(5.0))
                table = slide.shapes.add_table(rows, cols, margin, Inches(1.9), W - 2 * margin, height).table
                for c, text in enumerate(data.headers):
                    cell = table.cell(0, c)
                    cell.text = str(text)
                    cell.fill.solid()
                    cell.fill.fore_color.rgb = accent
                    for run in cell.text_frame.paragraphs[0].runs:
                        run.font.bold, run.font.size = True, Pt(16)
                        run.font.color.rgb = _rgb("FFFFFF")
                for r, row in enumerate(data.rows, start=1):
                    for c, value in enumerate(row[:cols]):
                        cell = table.cell(r, c)
                        cell.text = str(value)
                        for run in cell.text_frame.paragraphs[0].runs:
                            run.font.size = Pt(14 if rows < 9 else 11)
                tables += 1
                if spec.content:
                    note = slide.shapes.add_textbox(margin, Inches(1.9) + height + Inches(0.2), W - 2 * margin, Inches(0.8))
                    note.text_frame.text, note.text_frame.word_wrap = spec.content, True
            else:
                slide = prs.slides.add_slide(prs.slide_layouts[1])
                band(slide)
                set_title(slide, spec.title)
                body = slide.placeholders[1]
                items = list(spec.bullets) or ([spec.content] if spec.content else [])
                has_image = spec.image is not None
                text_width = (W - 2 * margin) * (0.52 if has_image else 1)
                body.left, body.top, body.width, body.height = margin, Inches(1.9), int(text_width), Inches(4.9)
                if items:
                    fill_bullets(body.text_frame, items, body_size(items, 40 if has_image else 70))
                    if spec.bullets and spec.content:
                        extra = body.text_frame.add_paragraph()
                        extra.text = spec.content
                        extra.level = 0
                else:
                    body._element.getparent().remove(body._element)
                if has_image:
                    picture = _resolve_workspace_path(spec.image.path)
                    if not picture.is_file():
                        raise FileNotFoundError(f"Image not found: {spec.image.path}")
                    left = margin + int(text_width) + Inches(0.3)
                    max_w, max_h = W - margin - left, Inches(4.8)
                    pic = slide.shapes.add_picture(str(picture), left, Inches(1.9))
                    ratio = min(max_w / pic.width, max_h / pic.height)
                    pic.width, pic.height = int(pic.width * ratio), int(pic.height * ratio)
                    images += 1
            if spec.notes:
                slide.notes_slide.notes_text_frame.text = spec.notes
            number(slide, position)

        prs.core_properties.title = title
        if req.author:
            prs.core_properties.author = req.author
        prs.save(str(dest))
        size = dest.stat().st_size
        return OfficeResponse(
            success=True,
            output=f"Successfully created PowerPoint at {dest.name} ({size:,} bytes, {len(slides) + 1} slides, "
                   f"{tables} table(s), {images} image(s)).",
            artifacts=[str(dest)],
            metadata={"path": str(dest), "file_size": size, "slides_count": len(slides) + 1,
                      "tables_count": tables, "images_count": images},
        )
    except Exception as exc:
        logger.exception("Failed to create presentation")
        return OfficeResponse(success=False, error=f"Presentation creation error: {exc}")


# ── LibreOffice: convert, preview, status ───────────────────────────────

@router.post("/convert", response_model=OfficeResponse)
async def convert(req: ConvertRequest) -> OfficeResponse:
    """Convert between office formats with headless LibreOffice (pdf, docx, xlsx, pptx, odt, ods, odp, csv, txt, html, png)."""
    try:
        src = _resolve_workspace_path(req.source_path)
        if not src.exists():
            return OfficeResponse(success=False, error=f"Source file not found: {src}")
        out_dir = _resolve_workspace_path(req.output_dir) if req.output_dir else src.parent
        result = await asyncio.to_thread(lo.convert, src, req.target_format, out_dir)
        size = result.stat().st_size
        return OfficeResponse(
            success=True, output=f"Converted {src.name} to {result.name} ({size:,} bytes).",
            artifacts=[str(result)], metadata={"path": str(result), "file_size": size, "format": req.target_format.lower()},
        )
    except (lo.LibreOfficeError, ValueError) as exc:
        return OfficeResponse(success=False, error=str(exc))
    except Exception as exc:
        logger.exception("Conversion failed")
        return OfficeResponse(success=False, error=f"Conversion error: {exc}")


@router.post("/convert_to_pdf", response_model=OfficeResponse)
async def convert_to_pdf(req: ConvertToPdfRequest) -> OfficeResponse:
    """Convert an office document to PDF using headless LibreOffice."""
    return await convert(ConvertRequest(source_path=req.source_path, target_format="pdf", output_dir=req.output_dir))


@router.post("/preview", response_model=OfficeResponse)
async def preview(req: PreviewRequest) -> OfficeResponse:
    """Render the first pages/slides to PNG so a vision model (or person) can check the layout."""
    try:
        src = _resolve_workspace_path(req.path)
        if not src.exists():
            return OfficeResponse(success=False, error=f"File not found: {src}")
        out_dir = WORKSPACE.resolve() / "previews"
        out_dir.mkdir(parents=True, exist_ok=True)
        pngs = await asyncio.to_thread(_render_pages, src, out_dir, req.pages, req.dpi)
        return OfficeResponse(
            success=True, output=f"Rendered {len(pngs)} page(s) of {src.name}: " + ", ".join(p.name for p in pngs),
            artifacts=[str(p) for p in pngs], metadata={"pages_rendered": len(pngs), "dpi": req.dpi},
        )
    except (lo.LibreOfficeError, ValueError) as exc:
        return OfficeResponse(success=False, error=str(exc))
    except Exception as exc:
        logger.exception("Preview failed")
        return OfficeResponse(success=False, error=f"Preview error: {exc}")


def _render_pages(src: Path, out_dir: Path, pages: int, dpi: int) -> list[Path]:
    with tempfile.TemporaryDirectory(prefix="preview-") as tmp:
        pdf = src
        if src.suffix.lower() != ".pdf":
            pdf = lo.convert(src, "pdf", Path(tmp))
        stem = src.stem
        for old in out_dir.glob(f"{stem}-p*.png"):
            old.unlink(missing_ok=True)
        if shutil.which("pdftoppm"):
            subprocess.run(["pdftoppm", "-png", "-r", str(dpi), "-f", "1", "-l", str(pages), str(pdf), str(Path(tmp) / "pg")],
                           check=True, capture_output=True, timeout=120)
            produced = sorted(Path(tmp).glob("pg-*.png"))
        else:  # LibreOffice can only render the first page/slide itself.
            produced = [lo.convert(src, "png", Path(tmp))]
        if not produced:
            raise lo.LibreOfficeError("No pages were rendered")
        results = []
        for index, png in enumerate(produced, start=1):
            target = out_dir / f"{stem}-p{index}.png"
            shutil.move(str(png), target)
            results.append(target)
        return results


@router.get("/status", response_model=OfficeResponse)
async def status(smoke: bool = False) -> OfficeResponse:
    """Report LibreOffice availability; with smoke=true also run a real conversion."""
    info: dict[str, Any] = {
        "soffice": lo.SOFFICE, "version": await asyncio.to_thread(lo.version),
        "pdftoppm": bool(shutil.which("pdftoppm")), "profile": str(lo.PROFILE),
    }
    if not lo.available():
        return OfficeResponse(success=False, error="LibreOffice (soffice) is not installed", metadata=info)
    if smoke:
        try:
            with tempfile.TemporaryDirectory(prefix="smoke-") as tmp:
                sample = Path(tmp) / "smoke.txt"
                sample.write_text("LibreOffice smoke test\n", encoding="utf-8")
                pdf = await asyncio.to_thread(lo.convert, sample, "pdf", Path(tmp) / "out")
                info["smoke_pdf_bytes"] = pdf.stat().st_size
        except Exception as exc:
            return OfficeResponse(success=False, error=f"LibreOffice smoke conversion failed: {exc}", metadata=info)
    return OfficeResponse(success=True, output=f"LibreOffice ready: {info['version']}", metadata=info)


# ── Inspect ──────────────────────────────────────────────────────────────

@router.post("/inspect", response_model=OfficeResponse)
async def inspect_document(req: InspectRequest) -> OfficeResponse:
    """Inspect structure and contents of a .docx, .xlsx, .pptx or .pdf file."""
    try:
        target = _resolve_workspace_path(req.path)
        if not target.exists():
            return OfficeResponse(success=False, error=f"File not found: {target}")

        ext = target.suffix.lower()
        file_size = target.stat().st_size
        details: dict[str, Any] = {"path": str(target), "file_size": file_size, "extension": ext}

        if ext == ".docx":
            from docx import Document
            doc = Document(str(target))
            paragraphs = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
            headings = [p.text.strip() for p in doc.paragraphs if p.style.name.startswith(("Heading", "Title"))]
            tables_info = []
            for idx, tbl in enumerate(doc.tables):
                headers = [cell.text.strip() for cell in tbl.rows[0].cells] if tbl.rows else []
                tables_info.append({"index": idx, "rows": len(tbl.rows), "cols": len(tbl.columns), "headers": headers})
            word_count = sum(len(p.split()) for p in paragraphs)
            details.update({
                "paragraphs_count": len(paragraphs), "headings": headings[:15], "tables_count": len(doc.tables),
                "tables": tables_info, "word_count": word_count, "images_count": len(doc.inline_shapes),
            })
            if req.include_text:
                details["text"] = "\n".join(paragraphs)[:20000]
            summary = (f"Word Document: {target.name}\n- Size: {file_size:,} bytes\n- Paragraphs: {len(paragraphs)}, Words: {word_count}\n"
                       f"- Headings: {', '.join(headings[:5]) or '(none)'}\n- Tables: {len(doc.tables)}, Images: {len(doc.inline_shapes)}")

        elif ext == ".xlsx":
            import openpyxl
            wb = openpyxl.load_workbook(str(target), data_only=False)
            sheets_info = [{"name": name, "max_row": wb[name].max_row, "max_column": wb[name].max_column} for name in wb.sheetnames]
            results, errors = _formula_report(target)
            details.update({"sheets_count": len(wb.sheetnames), "sheets": sheets_info,
                            "formula_results": results, "formula_errors": errors})
            summary = (f"Excel Spreadsheet: {target.name}\n- Size: {file_size:,} bytes\n- Sheets ({len(wb.sheetnames)}): {', '.join(wb.sheetnames)}\n"
                       f"- Formula cells with computed values: {len(results)}, errors: {len(errors)}")

        elif ext == ".pptx":
            from pptx import Presentation
            prs = Presentation(str(target))
            slides = []
            for number, slide in enumerate(prs.slides, start=1):
                title = slide.shapes.title.text_frame.text if slide.shapes.title is not None else ""
                text = " ".join(shape.text_frame.text for shape in slide.shapes
                                if shape.has_text_frame and shape != slide.shapes.title)[:200]
                notes = slide.notes_slide.notes_text_frame.text if slide.has_notes_slide else ""
                slides.append({"number": number, "title": title, "text": text, "has_notes": bool(notes),
                               "tables": sum(1 for s in slide.shapes if s.has_table),
                               "images": sum(1 for s in slide.shapes if s.shape_type == 13)})
            details.update({"slides_count": len(slides), "slides": slides[:40]})
            summary = (f"PowerPoint: {target.name}\n- Size: {file_size:,} bytes\n- Slides: {len(slides)}\n- Titles: "
                       + "; ".join(s["title"] for s in slides[:8]))

        elif ext == ".pdf":
            import PyPDF2
            with open(target, "rb") as fh:
                reader = PyPDF2.PdfReader(fh)
                num_pages = len(reader.pages)
                sample_text = (reader.pages[0].extract_text() or "")[:300] if num_pages > 0 else ""
                if req.include_text:
                    details["text"] = "\n".join((page.extract_text() or "") for page in reader.pages[:30])[:20000]
            details.update({"num_pages": num_pages, "sample_text": sample_text})
            summary = f"PDF Document: {target.name}\n- Size: {file_size:,} bytes\n- Pages: {num_pages}"
        else:
            return OfficeResponse(success=False, error=f"Unsupported office format: {ext}")

        return OfficeResponse(success=True, output=summary, artifacts=[str(target)], metadata=details)
    except Exception as exc:
        logger.exception("Failed to inspect file")
        return OfficeResponse(success=False, error=f"File inspection error: {exc}")
