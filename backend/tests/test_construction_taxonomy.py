import json
from pathlib import Path

import pytest

from app.services.construction_taxonomy import (
    classify_construction,
    family_key_of,
    normalize_mark,
)

FIXTURE = Path(__file__).parent / "fixtures" / "construction_marks.json"


def _marks():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_classifier_covers_all_real_marks():
    rows = _marks()
    assert len(rows) == 121
    for row in rows:
        mark = row["mark"]
        assert classify_construction(mark, None) == row["type"], mark
        assert family_key_of(mark) == row["family"], mark


@pytest.mark.parametrize("mark,expected", [
    ("Км1.1", "Км1"),
    ("Бм2.10", "Бм2"),
    ("БНм1", "БНм1"),
    ("КП1", "КП1"),
    ("Бм1", "Бм1"),
    ("бм2.1", "Бм2"),
    ("ЛМ1.2", "ЛМ1"),
])
def test_family_key_normalization(mark, expected):
    assert family_key_of(mark) == expected


def test_named_fallbacks_and_precedence():
    assert classify_construction("—", "Бетонная подготовка В15") == "preparation"
    assert classify_construction("—", "Фундаментная плита ФПм1") == "slab_base"
    assert classify_construction("—", "Фундамент под колонну") == "foundation"
    assert classify_construction("—", "Колонна Км2") == "column"
    assert classify_construction("—", "Балка покрытия") == "beam"
    assert classify_construction("—", "Стена диафрагма") == "wall"
    assert classify_construction("—", "Лестничный марш") == "stair"
    assert classify_construction("—", None) == "other"
    assert classify_construction("КП1", None) == "support_frame"
    assert classify_construction("БНм1", None) == "banquette"
    assert normalize_mark(" бм 2.1 ") == "Бм2.1"
