from decimal import Decimal as D

from app.rd.extract import (
    Grid, Text, extract_material_summary, extract_spec, title_kind,
)
from app.rd.normalize import canon_class
from app.rd.schemas import Group, Provenance, Table, TableKind


def _grid_and_words(rows):
    grid = Grid([0, 60, 180, 420, 500, 590, 700], list(range(0, (len(rows) + 1) * 30, 30)))
    words = [Text((x + 3, y + 3, x + 30, y + 10), raw)
             for y, row in zip(grid.ys, rows) for x, raw in zip(grid.xs, row) if raw]
    return grid, words


def test_wall_schedule_sections_linear_and_materials():
    assert title_kind("Спецификация на подпорную стенку ТС-9") == TableKind.spec_rebar
    rows = [
        ("Поз.", "Обозначение", "Наименование", "Кол.", "Масса ед.,кг.", "Примечание"),
        ("", "", "ТС-9", "1", "100,00", "100,00"),
        ("", "", "Детали", "", "", ""),
        ("1", "ГОСТ 34028-2016", "Ø16 А500СЕ L= м.п.", "50", "1,58", "79,00"),
        ("2", "ГОСТ 34028-2016", "Ø12 А500СЕ L=1200", "10", "1,07", "10,70"),
        ("", "", "Материалы", "", "", ""),
        ("", "ГОСТ 26633-2015", "Бетон В30 W8 F150", "", "", "20,5 м³"),
    ]
    grid, words = _grid_and_words(rows)
    table = Table(kind=TableKind.spec_rebar, title_raw="Спецификация на подпорную стенку ТС-9",
                  prov=Provenance(page=0, bbox=grid.box))
    unread = []
    assert extract_spec(table, grid, words, [], unread)
    assert unread == []
    root, linear, rebar, concrete = table.rows[0], table.rows[1], table.rows[2], table.rows[3]
    assert root.group == Group.assembly and root.element_mark == "ТС-9"
    assert linear.group == Group.details and linear.unit == "м" and linear.qty == D("50")
    assert linear.length_is_total and linear.diameter_mm == 16
    assert rebar.group == Group.details and rebar.length_mm == 1200 and rebar.qty == 10
    assert concrete.group == Group.materials and concrete.volume_m3 == D("20.5")
    assert concrete.concrete_class == canon_class("В30") and concrete.unit == "м³"


def test_cage_schedule_assembly_rows_with_quantities():
    rows = [
        ("Поз.", "Обозначение", "Наименование", "Кол.", "Масса ед.,кг.", "Примечание"),
        ("", "", "КП1", "1", "39,58", "39,58"),
        ("", "", "Детали", "", "", ""),
        ("1", "ГОСТ 34028-2016", "Ø16 А500СЕ L=2600", "5", "4,10", "20,51"),
        ("", "", "КП2", "1", "12,51", "12,51"),
        ("", "", "Детали", "", "", ""),
        ("1", "ГОСТ 34028-2016", "Ø16 А500СЕ L=780", "5", "1,23", "6,15"),
    ]
    grid, words = _grid_and_words(rows)
    table = Table(kind=TableKind.spec_rebar, title_raw="Спецификация на поддерживающие каркасы КП1 и КП2",
                  prov=Provenance(page=0, bbox=grid.box))
    unread = []
    assert extract_spec(table, grid, words, [], unread)
    assert unread == []
    assert [(r.pos, r.group, r.element_mark) for r in table.rows] == [
        ("КП1", Group.assembly, "КП1"), ("1", Group.details, "КП1"),
        ("КП2", Group.assembly, "КП2"), ("1", Group.details, "КП2"),
    ]


def test_materials_summary_reads_volume_in_last_column():
    assert title_kind("Ведомость материалов ТС-9") == TableKind.spec_aux
    rows = [
        ("Поз.", "Обозначение", "Наименование", "Кол.", "Масса, ед.т", "Примечание"),
        ("", "ГОСТ 26633-2015", "Бетон В30 W8 F150", "", "", "201.78 м³"),
        ("", "ГОСТ 26633-2015", "Бетон В10", "", "", "13.3 м³"),
    ]
    grid, words = _grid_and_words(rows)
    table = Table(kind=TableKind.spec_aux, title_raw="Ведомость материалов ТС-9",
                  prov=Provenance(page=0, bbox=grid.box))
    assert extract_material_summary(table, grid, words)
    assert table.kind == TableKind.spec_concrete
    assert [(r.concrete_class, r.volume_m3, r.unit) for r in table.rows] == [
        (canon_class("В30"), D("201.78"), "м³"), (canon_class("В10"), D("13.3"), "м³"),
    ]
    # Concrete-only schedule is a work volume, not a reference «Материалы» group.
    assert all(r.group == Group.monolith and r.pos == "ТС-9" and r.element_mark == "ТС-9"
               and not r.volume_basis and r.volume_m3 is not None for r in table.rows)


def test_mixed_materials_summary_stays_auxiliary():
    rows = [
        ("Поз.", "Обозначение", "Наименование", "Кол.", "Масса, ед.т", "Примечание"),
        ("", "ГОСТ 26633-2015", "Бетон В30 W8 F150", "", "", "20 м³"),
        ("", "", "Песок", "12 м³", "", ""),
    ]
    grid, words = _grid_and_words(rows)
    table = Table(kind=TableKind.spec_aux, title_raw="Ведомость материалов ТС-9",
                  prov=Provenance(page=0, bbox=grid.box))
    assert extract_material_summary(table, grid, words)
    assert table.kind == TableKind.spec_aux
    assert all(r.group == Group.materials for r in table.rows)
