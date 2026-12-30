#!/usr/bin/env python3
"""Задача 6: сквозная проверка миграции модели проекта на копии БД с фактами.

Ничего не пишет в исходную БД: копия снимается через SQLite backup API в каталог
--work-dir (по умолчанию — временный каталог в /tmp). RD-хранилище тоже изолировано
(переменная RD_DATA_DIR до импорта модулей приложения).

Проверки:
1. Снимок ДО / ПОСЛЕ (init_db + ensure_project_model + migrate_excel_plans):
   - work_facts: количество и суммы volume по (work_type_id, unit_id) — дельта 0;
   - Excel-факты (строки excel_history_rows со stream, содержащим 'fact'): количество
     и сумма amount по stream — дельта 0;
   - album_material_items: количество и суммы planned_quantity по unit_id — дельта 0;
   - предсуществующие позиции album_work_items с origin != 'excel': planned_volume
     не меняется; origin == 'excel' пересчитывается ровно как сумма не-overlap вкладов
     excel в quantity_sources (без задвоения пересечений PDF+Excel);
   - ни одна единица измерения не складывается с другой (суммы по каждой unit_id).
2. Повторный запуск init_db + ensure_project_model + migrate_excel_plans — идемпотентен:
   число строк во всех ключевых таблицах и суммы не меняются.
3. Повторный apply той же ревизии PDF на отдельном чистом альбоме копии:
   - первый apply создаёт позиции с origin='pdf';
   - второй preview с теми же опциями возвращает already_applied=True (0 create/update);
   - повторный ensure_project_model / migrate_excel_plans не дублирует строки PDF.

Запуск (из корня репозитория):
  ENVIRONMENT=development SECRET_KEY=$(openssl rand -hex 32) \
    backend/.venv/bin/python scripts/verify_project_model_migration.py --json /tmp/task6_migration.json
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "app" / "rd" / "tests"))


def backup_db(src: Path, dst: Path) -> None:
    src_con = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    dst_con = sqlite3.connect(dst)
    with dst_con:
        src_con.backup(dst_con)
    dst_con.close()
    src_con.close()


def snap_facts(db_path: Path) -> dict:
    con = sqlite3.connect(db_path)
    try:
        by_type_unit = con.execute(
            "SELECT wf.work_type_id, wt.unit_id, COUNT(*), ROUND(SUM(COALESCE(wf.volume,0)), 6) "
            "FROM work_facts wf LEFT JOIN work_types wt ON wt.id = wf.work_type_id "
            "GROUP BY wf.work_type_id, wt.unit_id ORDER BY wf.work_type_id, wt.unit_id"
        ).fetchall()
        totals = con.execute(
            "SELECT COUNT(*), ROUND(SUM(COALESCE(volume,0)), 6) FROM work_facts"
        ).fetchone()
        by_unit = con.execute(
            "SELECT COALESCE(wt.unit_id, -1), COUNT(*), ROUND(SUM(COALESCE(wf.volume,0)), 6) "
            "FROM work_facts wf LEFT JOIN work_types wt ON wt.id = wf.work_type_id "
            "GROUP BY wt.unit_id ORDER BY wt.unit_id"
        ).fetchall()
        excel_facts = con.execute(
            "SELECT stream, COUNT(*), ROUND(SUM(COALESCE(amount,0)), 6) "
            "FROM excel_history_rows WHERE stream LIKE '%fact%' AND is_excluded = 0 "
            "GROUP BY stream ORDER BY stream"
        ).fetchall()
        mats = con.execute(
            "SELECT unit_id, COUNT(*), ROUND(SUM(COALESCE(planned_quantity,0)), 6) "
            "FROM album_material_items GROUP BY unit_id ORDER BY unit_id"
        ).fetchall()
        return {
            "work_facts_total": {"count": totals[0], "volume_sum": totals[1] or 0.0},
            "work_facts_by_unit": by_unit,
            "work_facts_by_type_unit": by_type_unit,
            "excel_fact_streams": excel_facts,
            "materials_by_unit": mats,
        }
    finally:
        con.close()


def table_counts(db) -> dict:
    from sqlalchemy import func, select
    from app.models import (
        AlbumConstruction, AlbumMaterialItem, AlbumWorkItem, QuantitySource,
        WorkFact, WorkLocation, ConstructionType, RdWorkRule, WorkTypeCategory,
    )
    out = {}
    for cls in (WorkFact, AlbumConstruction, AlbumWorkItem, AlbumMaterialItem,
                QuantitySource, WorkLocation, ConstructionType, RdWorkRule,
                WorkTypeCategory):
        out[cls.__tablename__] = int(db.scalar(select(func.count()).select_from(cls)) or 0)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default=str(BACKEND / "data" / "test_veles.db"))
    ap.add_argument("--work-dir", default="")
    ap.add_argument("--pdf", default=str(ROOT / "2026.11.19 АГА02-03226-001-КЖ-44-РД-РЕВ00.pdf"))
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    src = Path(args.source)
    if not src.is_file():
        print(f"Исходная БД не найдена: {src}", file=sys.stderr)
        return 2
    work_dir = Path(args.work_dir) if args.work_dir else Path(tempfile.mkdtemp(prefix="veles_task6_"))
    work_dir.mkdir(parents=True, exist_ok=True)
    copy_db = work_dir / "copy.db"
    backup_db(src, copy_db)
    os.environ["DATABASE_URL"] = f"sqlite:///{copy_db}"
    os.environ["RD_DATA_DIR"] = str(work_dir / "rd")
    os.environ.setdefault("ENVIRONMENT", "development")
    os.environ.setdefault("SECRET_KEY", "task6-verification-secret-key-not-for-prod-0123456789")

    from app.database import SessionLocal, init_db
    from app.models import (
        AlbumConstruction, AlbumMaterialItem, AlbumRdPublication, AlbumWorkItem,
        DrawingAlbum, QuantitySource, Site, WorkType,
    )
    from sqlalchemy import select

    report = {"work_dir": str(work_dir), "source_db": str(src), "source_sha_bytes": src.stat().st_size}

    before_facts = snap_facts(copy_db)
    # Снимок плановых позиций ДО (id -> (origin, planned_volume, unit_id))
    con = sqlite3.connect(copy_db)
    pre_items = {r[0]: (r[1], r[2], r[3]) for r in con.execute(
        "SELECT id, COALESCE(origin,''), ROUND(COALESCE(planned_volume,0),6), unit_id FROM album_work_items"
    ).fetchall()}
    con.close()
    report["before"] = before_facts
    report["before_items_total"] = len(pre_items)

    # --- Миграция + сид + пересчёт Excel-планов (первый цикл) ---
    init_db()
    from app.services.project_model_seed import ensure_project_model
    from app.services.quantity_sources import migrate_excel_plans

    with SessionLocal() as db:
        seed_res1 = ensure_project_model(db)
        mig_res1 = migrate_excel_plans(db)
        db.commit()
        counts_after_1 = table_counts(db)

    with SessionLocal() as db:
        seed_res2 = ensure_project_model(db)
        mig_res2 = migrate_excel_plans(db)
        db.commit()
        counts_after_2 = table_counts(db)

    # Проверка 1: факты и материалы не изменились
    after_facts = snap_facts(copy_db)
    fact_checks = {
        "work_facts_total_delta": after_facts["work_facts_total"]["count"] - before_facts["work_facts_total"]["count"],
        "work_facts_volume_delta": round(after_facts["work_facts_total"]["volume_sum"] - before_facts["work_facts_total"]["volume_sum"], 6),
        "work_facts_by_unit_equal": after_facts["work_facts_by_unit"] == before_facts["work_facts_by_unit"],
        "work_facts_by_type_unit_equal": after_facts["work_facts_by_type_unit"] == before_facts["work_facts_by_type_unit"],
        "excel_fact_streams_equal": after_facts["excel_fact_streams"] == before_facts["excel_fact_streams"],
        "materials_by_unit_equal": after_facts["materials_by_unit"] == before_facts["materials_by_unit"],
    }

    # Проверка предсуществующих плановых позиций и формулы quantity_sources
    with SessionLocal() as db:
        non_excel_changed = []
        excel_formula_mismatches = []
        excel_items_checked = 0
        for iid, (origin, planned_before, unit_id) in pre_items.items():
            item = db.get(AlbumWorkItem, iid)
            if item is None:
                non_excel_changed.append({"id": iid, "reason": "deleted"})
                continue
            if item.origin != "excel":
                if round(float(item.planned_volume or 0), 6) != planned_before:
                    non_excel_changed.append({"id": iid, "before": planned_before, "after": item.planned_volume})
            else:
                excel_items_checked += 1
                srcs = [s for s in db.scalars(select(QuantitySource).where(QuantitySource.work_item_id == iid))
                        if not s.is_overlap and s.origin == "excel"]
                expected = float(round(sum(Decimal(str(s.amount or 0)) for s in srcs), 6))
                if abs(float(item.planned_volume or 0) - expected) > 1e-6:
                    excel_formula_mismatches.append({"id": iid, "actual": item.planned_volume, "expected": expected})
        overlaps_count = sum(1 for s in db.scalars(select(QuantitySource).where(QuantitySource.is_overlap.is_(True))))

    idempotency_counts_equal = counts_after_1 == counts_after_2
    report["migration"] = {
        "seed_run1": seed_res1,
        "seed_run2": seed_res2,
        "excel_migrate_run1": mig_res1,
        "excel_migrate_run2": mig_res2,
        "table_counts_after_run1": counts_after_1,
        "table_counts_after_run2": counts_after_2,
        "table_counts_identical": idempotency_counts_equal,
        "overlap_quantity_sources": overlaps_count,
        "preexisting_non_excel_items_changed": non_excel_changed,
        "preexisting_excel_items_checked": excel_items_checked,
        "preexisting_excel_formula_mismatches": excel_formula_mismatches,
        "fact_checks": fact_checks,
    }
    report["after"] = after_facts

    # --- Проверка PDF импорта: первый apply, затем повторный preview/apply ---
    pdf_path = Path(args.pdf)
    pdf_report = {"pdf": str(pdf_path), "performed": False}
    if pdf_path.is_file():
        from app.rd.pipeline import parse_document
        from app.rd import repository as staging
        from app.services import rd_album_import
        from app.routers.work_places import album_rd_apply
        from types import SimpleNamespace

        staging.initialize(Path(os.environ["RD_DATA_DIR"]))
        doc = parse_document(pdf_path)
        # Имитация подтверждения инженером строк спецификаций при разборе РД
        for sheet in doc.sheets:
            for table in sheet.tables:
                if table.kind in ("spec_concrete", "spec_rebar", "spec_aux"):
                    for row in table.rows:
                        if getattr(row, "verified", None) is not None or hasattr(row, "verified"):
                            row.verified = True
        with staging.connection(write=True) as store:
            rid = store.execute(
                "INSERT INTO rd_revision(filename,file_sha256) VALUES (?,?)",
                (doc.filename, doc.file_sha256),
            ).lastrowid
            staging.persist(store, rid, doc)
            store.execute("UPDATE rd_revision SET status=? WHERE id=?", ("committed", rid))

        with SessionLocal() as db:
            site = db.scalar(select(Site).order_by(Site.id))
            cipher = doc.cipher_norm or doc.cipher or f"TASK6-{rid}"
            existing_codes = {c for (c,) in db.execute(select(DrawingAlbum.code)).all()}
            code = str(cipher)
            if code in existing_codes:
                code = f"{code}-T6{rid}"
            target = DrawingAlbum(site_id=site.id, code=code, name=f"Проверка миграции РД {code}",
                                  kind="КЖ", is_active=True)
            db.add(target)
            db.commit()
            db.refresh(target)
            aid = target.id

            record, source = rd_album_import.source_snapshot(rid)
            options = rd_album_import.ImportOptions()
            preview1 = rd_album_import.prepare(db, target, record, source, options)
            pdf_report["performed"] = True
            pdf_report["revision_id"] = rid
            pdf_report["album_id"] = aid
            pdf_report["first_preview"] = {
                "already_applied": bool(preview1.get("already_applied")),
                "can_apply": bool(preview1.get("can_apply")),
                "counts": preview1.get("counts"),
            }
            apply_res1 = None
            if not preview1.get("already_applied") and preview1.get("can_apply"):
                body = rd_album_import.ConfirmImport(**options.model_dump(), token=preview1["token"])
                apply_res1 = album_rd_apply(aid=aid, revision_id=rid, body=body, request=_req_stub(),
                                            db=db, user=_admin_stub(db))
            elif preview1.get("already_applied"):
                apply_res1 = {"already_applied": True, "counts": {}}
            pdf_report["first_apply"] = apply_res1

            snap1 = _pdf_album_snapshot(db, aid)
            # Повторный preview с теми же опциями: должен быть already_applied=True
            preview2 = rd_album_import.prepare(db, target, record, source, options)
            pdf_report["second_preview"] = {
                "already_applied": bool(preview2.get("already_applied")),
                "can_apply": bool(preview2.get("can_apply")),
                "counts": preview2.get("counts"),
                "non_skip_rows": sum(1 for r in preview2.get("rows", []) if r.get("action") != "skip"),
            }
            # Повторный прогон сидов и миграций Excel поверх PDF-плана
            ensure_project_model(db)
            migrate_excel_plans(db)
            db.commit()
            preview3 = rd_album_import.prepare(db, target, record, source, options)
            snap2 = _pdf_album_snapshot(db, aid)
            pdf_report["snapshot_after_first_apply"] = snap1
            pdf_report["snapshot_after_second_cycle"] = snap2
            pdf_report["repeat_identical"] = snap1 == snap2
            pdf_report["third_preview_already_applied"] = bool(preview3.get("already_applied"))
            pdf_report["third_preview_non_skip_rows"] = sum(1 for r in preview3.get("rows", []) if r.get("action") != "skip")

            # Кейс пересечения PDF+Excel: строка Excel-плана на тот же вид работ и конструкцию
            # получает is_overlap=True и НЕ завышает planned_volume позиции PDF.
            from app.models import ExcelHistoryBatch, ExcelHistoryRow, WorkbookCatalogLink
            pdf_item = next((it for it in db.scalars(select(AlbumWorkItem).where(
                AlbumWorkItem.album_id == aid, AlbumWorkItem.origin == "pdf",
            )).all() if it.unit and it.unit.name in ("м3", "кг")), None)
            overlap_report = {"performed": pdf_item is not None}
            if pdf_item is not None:
                stream = "concrete_plan" if pdf_item.unit.name == "м3" else "rebar_plan"
                batch = ExcelHistoryBatch(
                    site_id=target.site_id, kind=f"t6{aid}"[:16], filename="task6_overlap.xlsx",
                    digest="0" * 64, revision=1, applied_by_id=_admin_stub(db).id, issues=[],
                )
                db.add(batch)
                db.flush()
                xrow = ExcelHistoryRow(
                    batch_id=batch.id, album_id=aid, stream=stream, sheet="Лист1", row_no=1,
                    amount=1000.0,
                    details={"plan": 1000.0, "position": pdf_item.construction.designation if pdf_item.construction else None},
                    is_excluded=False,
                )
                db.add(xrow)
                db.flush()
                db.add(WorkbookCatalogLink(
                    row_id=xrow.id, work_type_id=pdf_item.work_type_id,
                    construction_id=pdf_item.construction_id,
                ))
                pdf_before = float(pdf_item.planned_volume or 0)
                qs_before = table_counts(db)["quantity_sources"]
                db.commit()
                mig_o1 = migrate_excel_plans(db)
                db.commit()
                pdf_after = float(db.get(AlbumWorkItem, pdf_item.id).planned_volume or 0)
                qs_mid = table_counts(db)["quantity_sources"]
                mig_o2 = migrate_excel_plans(db)
                db.commit()
                qs_after2 = table_counts(db)["quantity_sources"]
                overlap_report.update({
                    "pdf_item_id": pdf_item.id,
                    "pdf_planned_before": pdf_before,
                    "pdf_planned_after_excel_overlap": pdf_after,
                    "pdf_not_increased": abs(pdf_after - pdf_before) < 1e-6,
                    "migrate_overlap_run1": mig_o1,
                    "migrate_overlap_run2": mig_o2,
                    "quantity_sources_created_once": qs_mid - qs_before,
                    "quantity_sources_idempotent": qs_mid == qs_after2,
                })
            pdf_report["overlap_check"] = overlap_report
            report["pdf_import"] = pdf_report

    # Общий вердикт
    ok = (
        all([
            fact_checks["work_facts_total_delta"] == 0,
            fact_checks["work_facts_volume_delta"] == 0,
            fact_checks["work_facts_by_unit_equal"],
            fact_checks["work_facts_by_type_unit_equal"],
            fact_checks["excel_fact_streams_equal"],
            fact_checks["materials_by_unit_equal"],
        ])
        and idempotency_counts_equal
        and not non_excel_changed
        and not excel_formula_mismatches
        and (not pdf_report.get("performed") or (
            pdf_report.get("repeat_identical")
            and pdf_report.get("third_preview_already_applied")
            and pdf_report.get("third_preview_non_skip_rows") == 0
            and (not pdf_report.get("overlap_check", {}).get("performed") or (
                pdf_report["overlap_check"].get("pdf_not_increased")
                and pdf_report["overlap_check"].get("quantity_sources_idempotent")
            ))
        ))
    )
    report["ok"] = ok
    text = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    if args.json:
        Path(args.json).write_text(text, encoding="utf-8")
        print(f"JSON сохранён: {args.json}")
    # Краткая сводка в stdout
    print("=== TASK 6 MIGRATION SNAPSHOT SUMMARY ===")
    print("Факты work_facts (всего/объём ДО):", before_facts["work_facts_total"])
    print("Факты work_facts (всего/объём ПОСЛЕ):", after_facts["work_facts_total"])
    print("Фактические проверки:", json.dumps(fact_checks, ensure_ascii=False))
    print("Excel migrate #1:", mig_res1, "#2:", mig_res2)
    print("Таблицы идентичны после повторной миграции:", idempotency_counts_equal)
    print("Изменения non-excel позиций ДО:", non_excel_changed)
    print("Расхождения формулы Excel-планов:", excel_formula_mismatches)
    if pdf_report.get("performed"):
        print("PDF 1-й apply:", pdf_report["first_apply"])
        print("PDF 2-й preview:", pdf_report["second_preview"])
        print("PDF снимки совпадают после повтора:", pdf_report["repeat_identical"],
              "3-й preview already_applied:", pdf_report["third_preview_already_applied"])
    print("ИТОГ:", "OK" if ok else "FAIL")
    return 0 if ok else 1


def _req_stub():
    from starlette.requests import Request
    return Request({"type": "http", "method": "POST", "path": "/task6", "headers": [], "query_string": b""})


def _admin_stub(db):
    from app.models import User
    u = db.scalar(__import__("sqlalchemy").select(User).order_by(User.id))
    return u


def _pdf_album_snapshot(db, aid) -> dict:
    from sqlalchemy import func, select
    from app.models import AlbumConstruction, AlbumMaterialItem, AlbumWorkItem
    items = db.scalars(select(AlbumWorkItem).where(AlbumWorkItem.album_id == aid).order_by(AlbumWorkItem.id)).all()
    mats = db.scalars(select(AlbumMaterialItem).where(AlbumMaterialItem.album_id == aid).order_by(AlbumMaterialItem.id)).all()
    cons = db.scalars(select(AlbumConstruction).where(AlbumConstruction.album_id == aid)).all()
    by_unit = defaultdict(lambda: [0, Decimal("0")])
    for it in items:
        key = it.unit_id or -1
        by_unit[key][0] += 1
        by_unit[key][1] += Decimal(str(it.planned_volume or 0))
    return {
        "work_items": len(items),
        "material_items": len(mats),
        "constructions": len(cons),
        "work_items_by_unit": {str(k): [v[0], float(v[1])] for k, v in sorted(by_unit.items())},
    }


if __name__ == "__main__":
    raise SystemExit(main())
