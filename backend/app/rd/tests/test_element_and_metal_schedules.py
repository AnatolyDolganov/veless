from decimal import Decimal as D

from app.rd.extract import (
    Grid, Text, extract_material_summary, extract_metal_matrix, extract_spec, title_kind,
)
from app.rd.schemas import Group, Provenance, SpecRow, Table, TableKind
from app.rd.validate import row_issues


def _grid_and_words(rows):
    grid = Grid([0, 60, 180, 420, 500, 590, 700], list(range(0, (len(rows) + 1) * 30, 30)))
    words = [Text((x + 3, y + 3, x + 30, y + 10), raw)
             for y, row in zip(grid.ys, rows) for x, raw in zip(grid.xs, row) if raw]
    return grid, words


def _prov():
    return Provenance(page=0, bbox=(0, 0, 10, 10), raw="")


def test_title_kind_new_variants_without_breaking_flights():
    assert title_kind("Спецификация металлопроката ЛО-1 - ЛО-11") == TableKind.spec_metal
    assert title_kind("Ведомость материалов ЛК1 копия 1") == TableKind.spec_aux
    assert title_kind("Спецификация элементов ЛК2") == TableKind.spec_aux
    assert title_kind("Спецификация элементов крепления площадок лестницы ЛК-2") == TableKind.spec_rebar
    assert title_kind("Спецификация элементов лестниц ЛО-1") == TableKind.spec_rebar
    assert title_kind("Спецификация элементов лестницы ЛО-12") == TableKind.spec_rebar
    assert title_kind("Спецификация элементов лестничного маршка ЛМ1.1") == TableKind.spec_rebar
    assert title_kind("Спецификация элементов лестничной площадки ЛП1.1") == TableKind.spec_rebar


def test_vertical_spec_group_headers_keep_positions_and_element_marks():
    rows = [
        ("Поз.", "Обозначение", "Наименование", "Кол.", "Масса ед.,кг", "Примечание"),
        ("", "", "Стены Ст1", "", "", ""),
        ("1*", "ГОСТ 34028-2016", "Ø 16 А500СЕ L = 1790", "10", "2.82", "28.2"),
        ("Ш2*", "ГОСТ 34028-2016", "Ø 8 А240 L = 285", "14", "0.11", "1.5"),
        ("", "", "Пилон монолитный Пм1", "", "", ""),
        ("Х1*", "ГОСТ 34028-2016", "Ø 16 А500СЕ L = 1530", "24", "2.41", "57.8"),
    ]
    grid, words = _grid_and_words(rows)
    table = Table(kind=TableKind.spec_rebar, title_raw="Спецификация к схеме армирования вертикальных конструкций",
                  prov=_prov())
    unread = []
    assert extract_spec(table, grid, words, [], unread)
    assert [r.pos for r in table.rows] == ["1*", "Ш2*", "Х1*"]
    assert [r.element_mark for r in table.rows] == ["Ст1", "Ст1", "Пм1"]
    assert table.rows[0].mass_total_kg == D("28.2")


def test_ladder_assembly_and_range_headers_do_not_reset_spec():
    rows = [
        ("Поз.", "Обозначение", "Наименование", "Кол.", "Масса ед.,кг", "Примечание"),
        ("", "", "Лестница ЛО-1", "1", "1146,54", "1146,54"),
        ("1*", "ГОСТ 34028-2016", "Ø 12 А500СЕ L=1990", "16", "1,77", "28,32"),
        ("", "", "Лестница ЛО-4 ... ЛО-9", "6", "927,34", "5564,04"),
        ("1*", "ГОСТ 34028-2016", "Ø 12 А500СЕ L=1800", "20", "1,60", "32,00"),
    ]
    grid, words = _grid_and_words(rows)
    table = Table(kind=TableKind.spec_rebar, title_raw="Спецификация элементов лестниц ЛО-1",
                  prov=_prov())
    assert extract_spec(table, grid, words, [], [])
    roots = [r for r in table.rows if r.group == Group.assembly]
    assert [(r.element_mark, r.mass_total_kg) for r in roots] == [("ЛО-1", D("1146.54")), ("ЛО-4 ... ЛО-9", D("5564.04"))]
    assert len(table.rows) == 4


def test_material_summary_reads_mark_in_position_and_dashes():
    assert title_kind("Спецификация элементов ЛК2") == TableKind.spec_aux
    rows = [
        ("Поз.", "Обозначение", "Наименоваание", "Кол.", "Масса ед.,кг", "Примечание"),
        ("ЛК2", "Лестница ЛК2", "Бетон В35 F150 W4", "-", "-", "27,10м3"),
    ]
    grid, words = _grid_and_words(rows)
    table = Table(kind=TableKind.spec_aux, title_raw="Спецификация элементов ЛК2", prov=_prov())
    assert extract_material_summary(table, grid, words)
    assert table.kind == TableKind.spec_concrete
    row, = table.rows
    assert (row.pos, row.element_mark, row.unit) == ("ЛК2", "ЛК2", "м³")
    assert (row.volume_m3, row.qty) == (D("27.10"), None)

    copy_rows = [
        ("Поз.", "Обозначение", "Наименование", "Кол.", "Масса ед., кг", "Примечание"),
        ("ЛК4", "Лестница ЛК4", "Бетон В30 W8 F150", "", "", "39.35 м³"),
    ]
    grid, words = _grid_and_words(copy_rows)
    copy_table = Table(kind=TableKind.spec_aux, title_raw="Ведомость материалов ЛК1 копия 1", prov=_prov())
    assert extract_material_summary(copy_table, grid, words)
    assert copy_table.rows[0].element_mark == "ЛК4"


def test_mesh_component_mass_computed_and_item_mass_footer_skipped():
    rows = [
        ("Поз.", "Наименование", "Кол.", "Масса ед. кг."),
        ("1", "Ø8 А240 L=1710", "4", "0,68"),
        ("2", "Ø8 А240 L=600", "9", "0,24"),
        ("", "Масса изделия:", "", "4,9"),
    ]
    grid = Grid([0, 60, 420, 500, 590], [0, 30, 60, 90, 120])
    words = [Text((x + 3, y + 3, x + 30, y + 10), raw)
             for y, row in zip(grid.ys, rows) for x, raw in zip(grid.xs, row) if raw]
    table = Table(kind=TableKind.spec_assembly, title_raw="Спецификация сетки С1", prov=_prov())
    assert extract_spec(table, grid, words, [], [])
    assert [(r.mass_total_kg, r.qty) for r in table.rows] == [(D("2.72"), D("4")), (D("2.16"), D("9"))]
    assert not any(i.code == "E102" for r in table.rows for i in row_issues(r))


def test_metal_matrix_reads_profiles_and_tonnes_breakdown():
    grid = Grid([0, 90, 170, 250, 280, 530, 600], [0, 85, 220])
    def w(xc, yc, text):
        return Text((xc - 10, yc - 5, xc + 10, yc + 5), text)
    words = [
        w(45, 20, "Наименование профиля"), w(265, 20, "Поз."), w(565, 20, "Общая масса, т"),
        w(330, 60, "ЛО-1"), w(390, 60, "ЛО-2"),
        w(265, 95, "4"), w(330, 95, "5"), w(390, 95, "6"), w(565, 95, "11"),
        w(30, 115, "Прокат"), w(60, 115, "листовой"), w(130, 115, "С345"),
        w(190, 130, "t"), w(205, 130, "14"), w(265, 130, "1"),
        w(330, 130, "1,512"), w(390, 130, "2,000"), w(565, 130, "15,344"),
        w(190, 160, "t"), w(205, 160, "18"), w(265, 160, "2"),
        w(330, 160, "0,5"), w(390, 160, "0,3"), w(565, 160, "1,179"),
        w(130, 190, "Итого:"), w(565, 190, "16,523"),
    ]
    table = Table(kind=TableKind.spec_metal, title_raw="Спецификация металлопроката ЛО-1 - ЛО-11", prov=_prov())
    assert extract_metal_matrix(table, grid, words)
    assert [r.mass_total_kg for r in table.rows] == [D("15344"), D("1179")]
    assert table.rows[0].designation == "С345"
    assert "ЛО-1 — 1,512 т" in table.rows[0].note


def test_e102_allows_rounding_of_unit_mass_but_flags_real_mismatch():
    rounded = SpecRow(pos="3*", name="Ø 16 А500СЕ L=2500", qty=D("47.29"), unit="м",
                      mass_unit_kg=D("1.578"), mass_total_kg=D("74.55"), prov=_prov())
    assert not any(i.code == "E102" for i in row_issues(rounded))
    wrong = SpecRow(pos="Ск1", name="Ø 8 А240", qty=D("10"), unit="шт",
                    mass_unit_kg=D("2.717"), mass_total_kg=D("41.99"), prov=_prov())
    assert any(i.code == "E102" for i in row_issues(wrong))
