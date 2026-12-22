"""PDF-экспорт с поддержкой кириллицы.

Шрифт ищется в следующем порядке:
  1. backend/app/static/fonts/DejaVuSans*.ttf (положить скриптом scripts/fetch_fonts.sh);
  2. общесистемные каталоги шрифтов (DejaVu / Liberation / Noto);
  3. если TTF с кириллицей не найден — встроенный Helvetica и предупреждение
     в шапке документа (кириллица будет заменена).
"""
from __future__ import annotations

import io
from datetime import datetime
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

BRAND = "ВЕЛЕССТРОЙМОНТАЖ"
BRAND_SUB = "Система учёта строительных работ · Аэровокзальный комплекс «Аэропорт Горно-Алтайск»"
BASE = Path(__file__).resolve().parent.parent / "static" / "fonts"

_CANDIDATES = [
    (BASE / "DejaVuSans.ttf", BASE / "DejaVuSans-Bold.ttf"),
    (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
     Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")),
    (Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
     Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf")),
    (Path("/usr/share/fonts/dejavu/DejaVuSans.ttf"), Path("/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf")),
    (Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
     Path("/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf")),
]

FONT = "Helvetica"
FONT_BOLD = "Helvetica-Bold"
FONT_READY = False


def _register_fonts() -> None:
    global FONT, FONT_BOLD, FONT_READY
    if FONT_READY:
        return
    for regular, bold in _CANDIDATES:
        if regular.exists():
            try:
                pdfmetrics.registerFont(TTFont("VelesSans", str(regular)))
                if bold.exists():
                    pdfmetrics.registerFont(TTFont("VelesSans-Bold", str(bold)))
                    pdfmetrics.registerFontFamily("VelesSans", normal="VelesSans", bold="VelesSans-Bold",
                                                  italic="VelesSans", boldItalic="VelesSans-Bold")
                    FONT, FONT_BOLD = "VelesSans", "VelesSans-Bold"
                else:
                    FONT = FONT_BOLD = "VelesSans"
                FONT_READY = True
                return
            except Exception:
                continue
    FONT_READY = True  # остаёмся на Helvetica


_register_fonts()


def _styles():
    ss = getSampleStyleSheet()
    return {
        "brand": ParagraphStyle("brand", parent=ss["Title"], fontName=FONT_BOLD, fontSize=13,
                                alignment=TA_CENTER, spaceAfter=2),
        "sub": ParagraphStyle("sub", parent=ss["Normal"], fontName=FONT, fontSize=7.5,
                              textColor=colors.HexColor("#555555"), alignment=TA_CENTER, spaceAfter=8),
        "h2": ParagraphStyle("h2", parent=ss["Heading2"], fontName=FONT_BOLD, fontSize=10.5,
                             spaceBefore=8, spaceAfter=4),
        "body": ParagraphStyle("body", parent=ss["Normal"], fontName=FONT, fontSize=8.5, leading=11),
        "cell": ParagraphStyle("cell", parent=ss["Normal"], fontName=FONT, fontSize=7.5, leading=9),
        "cellb": ParagraphStyle("cellb", parent=ss["Normal"], fontName=FONT_BOLD, fontSize=7.5, leading=9),
        "cellr": ParagraphStyle("cellr", parent=ss["Normal"], fontName=FONT, fontSize=7.5, leading=9,
                                alignment=TA_RIGHT),
        "cellc": ParagraphStyle("cellc", parent=ss["Normal"], fontName=FONT, fontSize=7.5, leading=9,
                                alignment=TA_CENTER),
        "small": ParagraphStyle("small", parent=ss["Normal"], fontName=FONT, fontSize=7,
                                textColor=colors.HexColor("#666666")),
    }


def esc(v) -> str:
    if v is None:
        return ""
    return (str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace("\n", "<br/>"))


def build_pdf(title: str, blocks: list, *, landscape_: bool = True, subtitle: str | None = None,
              table_header_text_color=None) -> bytes:
    """blocks: список («h2», текст) | («table», headers, rows, col_widths) | («note», текст)."""
    _register_fonts()
    st = _styles()
    buf = io.BytesIO()
    page = landscape(A4) if landscape_ else A4
    doc = SimpleDocTemplate(buf, pagesize=page, title=title, author=BRAND,
                            leftMargin=10 * mm, rightMargin=10 * mm,
                            topMargin=10 * mm, bottomMargin=10 * mm)
    story = [Paragraph(f"{BRAND} · {esc(title)}", st["brand"]),
             Paragraph(esc(subtitle or BRAND_SUB), st["sub"]),
             Paragraph(f"Сформировано: {datetime.now().strftime('%d.%m.%Y %H:%M')}", st["small"]),
             Spacer(1, 4)]
    if not (FONT_READY and FONT.startswith("Veles")):
        story.append(Paragraph(
            "Внимание: TTF-шрифт с кириллицей не найден — установите шрифты "
            "(scripts/fetch_fonts.sh), иначе кириллица в PDF отображается неверно.", st["small"]))
        story.append(Spacer(1, 4))

    for blk in blocks:
        kind = blk[0]
        if kind == "h2":
            story.append(Paragraph(esc(blk[1]), st["h2"]))
        elif kind == "note":
            story.append(Paragraph(esc(blk[1]), st["small"]))
            story.append(Spacer(1, 3))
        elif kind == "kv":
            data = [[Paragraph(f"<b>{esc(k)}</b>", st["cell"]), Paragraph(esc(v), st["cell"])]
                    for k, v in blk[1]]
            t = Table(data, colWidths=[45 * mm, 120 * mm], hAlign="LEFT")
            t.setStyle(TableStyle([
                ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#9AA7B4")),
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#DCE6F1")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            ]))
            story.append(t)
            story.append(Spacer(1, 6))
        elif kind == "table":
            _, headers, rows, widths = blk[0], blk[1], blk[2], blk[3] if len(blk) > 3 else None
            header_style = (ParagraphStyle("table_header", parent=st["cellb"], textColor=table_header_text_color)
                            if table_header_text_color is not None else st["cellb"])
            data = [[Paragraph(f"<b>{esc(h)}</b>", header_style) for h in headers]]
            for row in rows:
                cells = []
                for v in row:
                    style = st["cellr"] if isinstance(v, (int, float)) else st["cell"]
                    cells.append(Paragraph(esc(v if not isinstance(v, float) else f"{v:,.1f}".replace(",", " ")), style))
                data.append(cells)
            t = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
            t.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F3B57")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#9AA7B4")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F5F8FB")]),
                ("TOPPADDING", (0, 0), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            ]))
            story.append(t)
            story.append(Spacer(1, 6))
    doc.build(story)
    return buf.getvalue()
