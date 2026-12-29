from types import SimpleNamespace

from app.services.work_location import (
    effective_location_id,
    effective_location_label,
    has_effective_place,
    location_label,
)


def _loc(**kwargs):
    fields = dict(kind="area", name=None, code=None, elevation_label=None, axes=None,
                  system_label=None, point_from=None, point_to=None, location=None,
                  location_id=None, section_id=None, zone_id=None, inherits_place=None)
    fields.update(kwargs)
    return SimpleNamespace(**fields)


def test_location_label_kinds_without_none_or_dangling_arrows():
    assert location_label(None) == ""
    room = _loc(kind="room", name="Помещение 12 А", code="12А", elevation_label="-3.750")
    assert location_label(room) == "Пом. 12А · -3.750"
    room_by_name = _loc(kind="room", name="Коридор", code=None)
    assert location_label(room_by_name) == "Пом. Коридор"

    level = _loc(kind="level", name="Отметка -3.750", elevation_label="-3.750")
    assert location_label(level) == "Отметка -3.750"
    level_short = _loc(kind="level", name=None, elevation_label="+0.000")
    assert location_label(level_short) == "Отм. +0.000"

    network = _loc(kind="network_segment", name="Участок", system_label="К1",
                   point_from="КОЛ-12", point_to="КОЛ-13")
    assert location_label(network) == "К1: КОЛ-12 → КОЛ-13"
    network_from = _loc(kind="network_segment", name="Участок", system_label="К1",
                        point_from="КОЛ-12", point_to=None)
    assert location_label(network_from) == "К1: КОЛ-12"
    network_to_only = _loc(kind="network_segment", name="Участок", system_label=None,
                           point_from=None, point_to="КОЛ-13")
    assert location_label(network_to_only) == "КОЛ-13"
    network_system_only = _loc(kind="network_segment", name="Участок", system_label="В1",
                               point_from=None, point_to=None)
    assert location_label(network_system_only) == "В1"
    network_empty = _loc(kind="network_segment", name="Сеть К2", system_label=None,
                         point_from=None, point_to=None)
    assert location_label(network_empty) == "Сеть К2"

    area = _loc(kind="area", name="Захватка 1", elevation_label="+0.000", axes="А–Ж / 1–5")
    assert location_label(area) == "Захватка 1 · +0.000 · А–Ж / 1–5"

    for loc in (room, room_by_name, level, level_short, network, network_from,
                network_to_only, network_system_only, network_empty, area):
        text = location_label(loc)
        assert "None" not in text
        assert not text.strip().endswith("→")
        assert "→ ·" not in text and ": →" not in text


def test_effective_place_fallbacks_for_legacy_rows():
    room_loc = SimpleNamespace(id=5, kind="room", name="Помещение", code="1", elevation_label=None)
    loc = SimpleNamespace(id=5, kind="room", name="Помещение", code="1", elevation_label=None,
                          location=room_loc, location_id=5, section_id=None, zone_id=None,
                          inherits_place=False)
    report = SimpleNamespace(location_id=7, location=SimpleNamespace(
        id=7, kind="level", name="Отметка", code=None, elevation_label="+0.000"),
        section_id=None, zone_id=None, inherits_place=None,
        location_label=None)
    inherited = SimpleNamespace(location=None, location_id=None, section_id=None, zone_id=None,
                                inherits_place=True)
    assert effective_location_id(inherited, report) == 7
    assert effective_location_id(loc, report) == 5
    assert not has_effective_place(inherited, report) is False
    assert has_effective_place(inherited, report) is True
    legacy = SimpleNamespace(location=None, location_id=None, section_id=3, zone_id=None,
                             inherits_place=False)
    assert has_effective_place(legacy, report) is True
    no_place = SimpleNamespace(location=None, location_id=None, section_id=None, zone_id=None,
                               inherits_place=True)
    empty_report = SimpleNamespace(location_id=None, location=None, section_id=None,
                                   zone_id=None)
    assert has_effective_place(no_place, empty_report) is False
    assert "Пом." in effective_location_label(loc, report)
    assert effective_location_label(inherited, report) == "Отметка · +0.000"
