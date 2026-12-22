from decimal import Decimal

import pymupdf
import pytest

from app.rd.normalize import amendment_revision, canon_cipher
from app.rd.pipeline import parse_document
from app.rd.schemas import Source
from app.rd.stamp_ocr import tesseract_command

REFERENCE = "АГА02-03226-123-КЖ-99-РД"


def make_sample(path, codes, *, raster=False, volume_text="7.25 м³"):
    """Write a ruled table and a drawn stamp without relying on a filename."""
    font = pymupdf.Font(fontname="helv")
    with pymupdf.open() as pdf, pymupdf.open() as output:
        for i, code in enumerate(codes, 1):
            page = pdf.new_page(width=1191, height=842)
            page.insert_font(fontname="sample", fontbuffer=font.buffer)

            def write(x, y, text, size=12):
                page.insert_text((x, y), text, fontsize=size, fontname="sample")

            if i == 1:
                write(120, 100, "РАБОЧАЯ ДОКУМЕНТАЦИЯ")
                if code == "":
                    continue
            write(180, 150, f"См. {REFERENCE}")
            write(600, 182, "Спецификация к схеме расположения", size=14)
            columns = (595, 635, 775, 949, 987, 1050, 1165)
            for x in columns:
                page.draw_line((x, 198), (x, 263))
            for y in (198, 230, 263):
                page.draw_line((columns[0], y), (columns[-1], y))
            for x, header in zip(columns, ("Марка", "Обозначение", "Наименование", "Кол.", "Масса ед.", "Примечание")):
                write(x + 3, 218, header, size=10)
            for x, item in zip(columns, ("Ф1", "ГОСТ 26633-2015", "Бетон В25", "2", "", volume_text)):
                write(x + 3, 250, item)
            if code:
                write(1010 - font.text_length(code, fontsize=12) / 2, 686, code)
            write(1042, 753, "Стадия")
            write(1091, 753, "Лист")
            write(1138, 753, "Листов")
            write(1057, 773, "Р")
            write(1103, 773, str(i))
            write(1151, 773, str(len(codes)))
        if raster:
            for page in pdf:
                pix = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), colorspace=pymupdf.csGRAY)
                new = output.new_page(width=page.rect.width, height=page.rect.height)
                new.insert_image(new.rect, pixmap=pix)
        else:
            output.insert_pdf(pdf)
        output.save(path, deflate=True)


@pytest.mark.parametrize(("printed", "cipher"), [
    ("АГА02-03226-123-ОВ-08-РД", "АГА02-03226-123-ОВ-08-РД"),
    ("N26/14-HVAC-A", "N26/14-HVAC-A"),
    ("Шифр: РУБИН", "РУБИН"),
    ("Шифр: 2026-41", "2026-41"),
    ("Обозначение: 2019 (Б) + 3", "2019 (Б) + 3"),
])
def test_any_stamp_code_takes_priority_over_reference_and_filename(tmp_path, printed, cipher):
    path = tmp_path / f"{REFERENCE}.pdf"
    make_sample(path, ("", printed))
    result = parse_document(path)
    assert result.cipher_norm == canon_cipher(cipher)
    cover, drawing = result.sheets
    assert cover.stamp.title == "Титул"
    assert drawing.refs == [REFERENCE]
    assert (drawing.sheet_no, drawing.tables[0].rows[0].volume_m3) == (2, Decimal("7.25"))


def test_reference_without_stamp_does_not_assign_an_album(tmp_path):
    path = tmp_path / "drawing.pdf"
    make_sample(path, (None,))
    with pytest.raises(ValueError, match="штамп"):
        parse_document(path)


def test_different_stamp_code_keeps_foreign_rows_out_of_the_plan(tmp_path):
    path = tmp_path / "mixed.pdf"
    make_sample(path, ("N26/14-HVAC-A", "PRJ-26/L07"))
    result = parse_document(path)
    own, foreign = result.sheets
    assert result.cipher_norm == canon_cipher("N26/14-HVAC-A")
    assert not own.tables[0].rows[0].uncertain
    assert foreign.tables[0].rows[0].uncertain
    assert any(i.code == "E114" and i.sheet_no == 2 and "Шифр" in i.message for i in result.issues)


@pytest.mark.skipif(not tesseract_command(), reason="Tesseract OCR with rus and eng required")
def test_ocr_reads_custom_code_without_legacy_filename(tmp_path):
    path = tmp_path / "image-only.pdf"
    make_sample(path, ("N26/14-HVAC-A",), raster=True)
    result = parse_document(path, ocr_tables=True)
    sheet, = result.sheets
    assert result.cipher_norm == canon_cipher("N26/14-HVAC-A")
    assert sheet.sheet_no == 1 and sheet.stamp.prov.source == Source.ocr
    row, = [row for table in sheet.tables for row in table.rows]
    assert row.volume_m3 == Decimal("7.25")
    assert row.prov.source == Source.ocr and not row.verified


@pytest.mark.skipif(not tesseract_command(), reason="Tesseract OCR with rus and eng required")
def test_read_raster_table_with_native_stamp(tmp_path):
    source = tmp_path / "vector.pdf"
    mixed = tmp_path / "mixed.pdf"
    make_sample(source, ("Шифр: N26/14-HVAC-A",))
    with pymupdf.open(source) as pdf, pymupdf.open() as output:
        page = pdf[0]
        raster_area = pymupdf.Rect(0, 0, page.rect.width, page.rect.height - 171)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), clip=raster_area, colorspace=pymupdf.csGRAY)
        target = output.new_page(width=page.rect.width, height=page.rect.height)
        target.insert_image(raster_area, pixmap=pix)
        stamp_area = pymupdf.Rect(0, raster_area.y1, page.rect.width, page.rect.height)
        target.show_pdf_page(stamp_area, pdf, 0, clip=stamp_area)
        output.save(mixed, deflate=True)

    result = parse_document(mixed, ocr_tables=True)
    sheet, = result.sheets
    row, = [row for table in sheet.tables for row in table.rows]
    assert result.cipher_norm == canon_cipher("N26/14-HVAC-A")
    assert sheet.sheet_no == 1 and sheet.stamp.prov.source == Source.rule
    assert row.prov.source == Source.ocr and row.volume_m3 == Decimal("7.25")


@pytest.mark.skipif(not tesseract_command(), reason="Tesseract OCR with rus and eng required")
def test_ocr_does_not_conflate_square_and_cubic_units(tmp_path):
    path = tmp_path / "square-metres.pdf"
    make_sample(path, ("N26/14-HVAC-A",), raster=True, volume_text="7.25 м2")
    sheet, = parse_document(path, ocr_tables=True).sheets
    row, = [row for table in sheet.tables for row in table.rows]
    assert row.volume_m3 is None and row.uncertain


@pytest.mark.parametrize("marker", ["ИЗМ1", "Изм.1", "Изменение №1"])
def test_reads_amendment_number_from_filename(tmp_path, marker):
    path = tmp_path / f"2026.12.21 АГА02-03226-123-ОВ-08-РД-{marker}.pdf"
    make_sample(path, ("АГА02-03226-123-ОВ-08-РД",))
    result = parse_document(path)
    assert result.revision == "01"
    assert result.sheets[0].stamp.revision == "01"


@pytest.mark.parametrize(("filename", "saved", "expected"), [
    ("2026.12.21 КЖ-33-РД.pdf", "00", "00"),
    ("КЖ-33-РД-ИЗМ1.2.pdf", "00", "00"),
    ("КЖ-33-РД-ИЗМ1-ИЗМ2.pdf", "00", "00"),
    ("КЖ-33-РД-ИЗМ9.pdf", "02", "02"),
])
def test_amendment_fallback_only_for_unambiguous_initial_revision(filename, saved, expected):
    assert amendment_revision(filename, saved) == expected
