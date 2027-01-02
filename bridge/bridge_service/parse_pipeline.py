"""Гибридный разбор PDF РД: полный штатный парсер (baseline) + точечные проверенные патчи агента.

Штатный parse_document извлекает ВСЕ таблицы, строки, ВРС, ведомости деталей (с эскизами),
размещения и точные координаты bbox строк. Агент не перерисовывает документ с нуля, а:
  1) проверяет сомнительные места по оригинальному PDF (input.pdf) через pdf_verify_tool.py;
  2) присылает только патчи (stamp_updates / row_updates / new_rows);
  3) подтверждает основание объёма бетона (volume_basis + volume_basis_reason).
Неизменённые строки сохраняют prov.source = Source.rule и принимаются листом без покликового verify.
"""
from decimal import Decimal, InvalidOperation
import hashlib
import json
import logging
from pathlib import Path
import sys

import pymupdf

VERIFY_TOOL_PATH = str(Path(__file__).resolve().with_name("pdf_verify_tool.py"))

logger = logging.getLogger(__name__)


class PdfTooLargeError(Exception):
    pass


class InvalidPdfError(Exception):
    pass


def _num(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    try:
        f = float(str(value).replace(",", ".").strip())
        return f if f == f and abs(f) != float("inf") else None
    except ValueError:
        return None


def _round_box(box):
    if not box or len(box) != 4:
        return None
    return [round(float(v), 1) for v in box]


def _clamp_box(bbox, width: float, height: float):
    try:
        x0, y0, x1, y1 = (float(v) for v in bbox)
    except (TypeError, ValueError):
        return (0.0, 0.0, min(10.0, width), min(10.0, height))
    x0 = max(0.0, min(x0, max(0.0, width - 1)))
    y0 = max(0.0, min(y0, max(0.0, height - 1)))
    x1 = max(x0 + 0.5, min(x1, width))
    y1 = max(y0 + 0.5, min(y1, height))
    return (x0, y0, x1, y1)


def _clean_str(value, limit: int = 500):
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or cleaned.lower() in ("null", "none"):
        return None
    return cleaned[:limit]


def _clean_int(value, minimum: int = 0):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number >= minimum else None


def _clean_decimal(value, positive: bool = False):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value).replace(",", ".").strip())
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite():
        return None
    if positive and number <= 0:
        return None
    if not positive and number < 0:
        return None
    return number


def _apply_row_set(row, changes: dict) -> bool:
    """Применяет только валидные непустые значения к SpecRow. Возвращает True, если были изменения."""
    from app.rd.normalize import canon_mark
    from app.rd.schemas import Group

    if not isinstance(changes, dict):
        return False
    changed = False
    groups = {g.value for g in Group}

    def assign(field, value):
        nonlocal changed
        if value is not None and getattr(row, field) != value:
            setattr(row, field, value)
            changed = True

    if "pos" in changes:
        canon = canon_mark(str(changes.get("pos") or ""))
        if canon:
            assign("pos", canon)
    for field in ("name", "designation", "steel_class", "concrete_class", "concrete_grade",
                  "unit", "element_mark"):
        if field in changes:
            assign(field, _clean_str(changes.get(field), 300))
    if "note" in changes and isinstance(changes.get("note"), str):
        note = changes["note"].strip()[:500]
        assign("note", note or None)
    if "group" in changes and changes.get("group") in groups:
        assign("group", Group(changes["group"]))
    if "diameter_mm" in changes:
        assign("diameter_mm", _clean_int(changes.get("diameter_mm"), 1))
    if "length_mm" in changes:
        assign("length_mm", _clean_int(changes.get("length_mm"), 1))
    if "qty" in changes:
        assign("qty", _clean_decimal(changes.get("qty")))
    for field in ("mass_unit_kg", "mass_total_kg"):
        if field in changes:
            assign(field, _clean_decimal(changes.get(field)))
    if "volume_m3" in changes:
        assign("volume_m3", _clean_decimal(changes.get("volume_m3"), positive=True))
    for field in ("length_is_total", "length_variable", "uncertain"):
        if field in changes and isinstance(changes[field], bool):
            assign(field, changes[field])
    if changes.get("volume_basis") in ("per_unit", "total"):
        assign("volume_basis", changes["volume_basis"])
    if "volume_basis_reason" in changes:
        reason = _clean_str(changes.get("volume_basis_reason"), 280)
        if reason:
            assign("volume_basis_reason", reason)
    return changed


def _apply_stamp_set(stamp, changes: dict) -> None:
    if not isinstance(changes, dict):
        return
    from app.rd.normalize import canon_cipher

    for field in ("title", "object_name", "section", "issued_date", "format_label"):
        if field in changes:
            value = _clean_str(changes.get(field), 300)
            if value is not None:
                setattr(stamp, field, value)
    if changes.get("revision") is not None:
        value = _clean_str(changes.get("revision"), 30)
        if value:
            stamp.revision = value
    if changes.get("cipher") is not None:
        value = _clean_str(changes.get("cipher"), 250)
        if value:
            stamp.cipher = value
            stamp.cipher_norm = canon_cipher(value)
    if "sheet_no" in changes:
        value = _clean_int(changes.get("sheet_no"), 1)
        if value and value < 100000:
            stamp.sheet_no = value
    if changes.get("sheet_label") is not None:
        value = _clean_str(changes.get("sheet_label"), 60)
        if value:
            stamp.sheet_label = value
    if "sheets_total" in changes:
        total = _clean_int(changes.get("sheets_total"), 1)
        if total and total < 10000:
            stamp.sheets_total = total
    for field in ("elevation", "zero_abs"):
        if field in changes:
            value = _clean_decimal(changes.get(field))
            if value is not None:
                setattr(stamp, field, value)


def _apply_volume_basis(row) -> None:
    from app.rd.ai_parser import volume_basis_values

    if row.volume_basis in ("per_unit", "total") and (row.volume_basis_reason or "").strip():
        unit, total = volume_basis_values(row.volume_m3, row.qty, row.volume_basis)
        if total is not None:
            row.volume_unit_m3, row.volume_total_m3 = unit, total
            row.volume_needs_basis = False


def _assemble(baseline, patch: dict | None, file_sha256: str):
    """Собирает AgentResult из полного baseline + точечных патчей агента."""
    from app.rd.ai_parser import AgentResult
    from app.rd.schemas import Group, Provenance, Source, SpecRow

    patch = patch if isinstance(patch, dict) else {}
    doc = baseline.model_copy(deep=True)

    cipher = _clean_str(patch.get("cipher_norm"), 250)
    revision = _clean_str(patch.get("revision"), 30)
    if cipher:
        doc.cipher_norm = cipher
    if revision:
        doc.revision = revision

    stamp_updates: dict[int, list] = {}
    for item in patch.get("stamp_updates") or []:
        if isinstance(item, dict):
            pidx = _clean_int(item.get("page_index"), 0)
            if pidx is not None:
                stamp_updates.setdefault(pidx, []).append(item.get("set"))

    row_updates: dict[tuple[int, int, int], list] = {}
    for item in patch.get("row_updates") or []:
        if isinstance(item, dict):
            key = (_clean_int(item.get("page_index"), 0),
                   _clean_int(item.get("table_index"), 0),
                   _clean_int(item.get("row_index"), 0))
            if all(v is not None for v in key):
                row_updates.setdefault(key, []).append(item.get("set"))

    for sheet in doc.sheets:
        stamp = sheet.stamp
        for changes in stamp_updates.get(sheet.page_index, []):
            if not isinstance(changes, dict):
                continue
            if "sheet_no" in changes:
                target_no = _clean_int(changes.get("sheet_no"), 1)
                used_nos = {s.sheet_no for s in doc.sheets if s.page_index != sheet.page_index}
                # Не допускаем отрицательных/дублирующихся номеров листов от модели.
                if target_no is None or target_no in used_nos:
                    changes = {k: v for k, v in changes.items() if k != "sheet_no"}
            if changes:
                _apply_stamp_set(stamp, changes)
                stamp.prov.source = Source.llm
            if "sheet_no" in changes:
                sheet.sheet_no = stamp.sheet_no
        if sheet.sheet_no <= 0:
            # Страницы без распознанного штампа (sheet_no <= 0, в т.ч. отрицательные номера
            # «Фрагмент без штампа») обязаны иметь sheet_label — иначе review_document
            # считает их неидентифицированными и роняет даже чистый бейзлайн (502 моста).
            if not (stamp.sheet_label or "").strip():
                title = (stamp.title or "").strip()
                if not title or title.lower() == "фрагмент без штампа":
                    specs = [t for t in sheet.tables
                             if t.kind.value not in ("vrs", "vrs_opening", "details") and (t.title_raw or "").strip()]
                    fallback_t = [t for t in sheet.tables if (t.title_raw or "").strip()]
                    chosen_t = specs[0] if specs else (fallback_t[0] if fallback_t else None)
                    title = (chosen_t.title_raw if chosen_t else "") or "Лист без штампа"
                stamp.sheet_label = title.strip()[:120]
            if not (stamp.cipher or "").strip() and doc.cipher_norm:
                stamp.cipher = doc.cipher_norm
            if not (stamp.revision or "").strip() and doc.revision:
                stamp.revision = doc.revision
        if not (stamp.title or "").strip() and sheet.tables:
            specs = [t for t in sheet.tables if t.kind.value not in ("vrs", "vrs_opening", "details")]
            chosen = (specs or sheet.tables)[0]
            stamp.title = chosen.title_raw[:200]

        for table_index, table in enumerate(sheet.tables):
            for row_index, row in enumerate(table.rows):
                updates = row_updates.get((sheet.page_index, table_index, row_index))
                if not updates:
                    continue
                for changes in updates:
                    if not isinstance(changes, dict):
                        continue
                    old_vol, old_qty = row.volume_m3, row.qty
                    applied = _apply_row_set(row, changes)
                    if applied or "uncertain" in changes:
                        row.prov.source = Source.llm
                        row.verified = False
                        # Подтверждённая или исправленная по PDF строка больше не «неопределённая»,
                        # если агент явно не попросил оставить флаг uncertain=True.
                        if changes.get("uncertain") is True:
                            row.uncertain = True
                        else:
                            row.uncertain = False
                        if (row.volume_m3 != old_vol or row.qty != old_qty) and "volume_basis" not in changes:
                            row.volume_basis = None
                        _apply_volume_basis(row)

    for item in patch.get("new_rows") or []:
        if not isinstance(item, dict) or not isinstance(item.get("set"), dict):
            continue
        pidx = _clean_int(item.get("page_index"), 0)
        tidx = _clean_int(item.get("table_index"), 0)
        if pidx is None or tidx is None or not (0 <= pidx < len(doc.sheets)):
            continue
        sheet = doc.sheets[pidx]
        if not (0 <= tidx < len(sheet.tables)):
            continue
        table = sheet.tables[tidx]
        name = _clean_str(item["set"].get("name"), 300)
        if not name:
            continue
        from app.rd.normalize import canon_mark
        pos = canon_mark(str(item["set"].get("pos") or "")) or "—"
        page_w, page_h = max(sheet.width_pt, 1.0), max(sheet.height_pt, 1.0)
        fallback_box = table.prov.bbox or (0.0, 0.0, min(10.0, page_w), min(10.0, page_h))
        bbox = _clamp_box(item.get("bbox") or fallback_box, page_w, page_h)
        dia = _clean_int(item["set"].get("diameter_mm"), 1)
        qty_val = _clean_decimal(item["set"].get("qty"))
        if any(r.pos == pos and r.diameter_mm == dia and r.qty == qty_val and r.name == name for r in table.rows):
            continue
        group_val = item["set"].get("group") if item["set"].get("group") in {g.value for g in Group} else ""
        try:
            new_row = SpecRow(pos=pos, name=name, group=Group(group_val),
                              prov=Provenance(page=pidx, bbox=bbox, source=Source.llm, confidence=0.8),
                              verified=False)
        except Exception:
            continue
        _apply_row_set(new_row, item["set"])
        new_row.prov.source = Source.llm
        new_row.verified = False
        _apply_volume_basis(new_row)
        table.rows.append(new_row)

    # Автоматическая база объёма бетона: не заставляем проверяющего вручную подтверждать очевидное.
    # В спецификациях к схемам объём указан на изделие; если агент явно подтвердил total — сохраняем его.
    from app.rd.schemas import TableKind
    for sheet in doc.sheets:
        for table in sheet.tables:
            if table.kind != TableKind.spec_concrete:
                continue
            for row in table.rows:
                if row.volume_m3 is None:
                    continue
                if row.volume_basis not in ("per_unit", "total"):
                    row.volume_basis = "per_unit"
                if not (row.volume_basis_reason or "").strip():
                    row.volume_basis_reason = "Объём в спецификации указан на одно изделие"
                _apply_volume_basis(row)
                if row.prov.source == Source.rule:
                    row.verified = True

    return AgentResult(file_sha256=file_sha256, cipher_norm=doc.cipher_norm,
                       revision=doc.revision or "00", sheets=doc.sheets)


def _brief_baseline(baseline) -> list[dict]:
    out = []
    for s in baseline.sheets:
        tables_b = []
        for ti, t in enumerate(s.tables):
            rows_b = [{
                "row_index": ri, "pos": r.pos, "name": r.name,
                "steel_class": r.steel_class, "diameter_mm": r.diameter_mm,
                "length_mm": r.length_mm, "length_is_total": r.length_is_total,
                "length_variable": r.length_variable, "qty": _num(r.qty), "unit": r.unit,
                "mass_unit_kg": _num(r.mass_unit_kg), "mass_total_kg": _num(r.mass_total_kg),
                "concrete_class": r.concrete_class, "volume_m3": _num(r.volume_m3),
                "note": r.note, "volume_needs_basis": r.volume_needs_basis,
                "uncertain": bool(r.uncertain),
                "bbox": _round_box(r.prov.bbox),
            } for ri, r in enumerate(t.rows)]
            vrs_b = [{"element_mark": v.element_mark, "steel_class": v.steel_class,
                      "diameter_mm": v.diameter_mm, "mass_kg": _num(v.mass_kg),
                      "is_subtotal": v.is_subtotal} for v in t.vrs]
            tables_b.append({
                "table_index": ti, "kind": t.kind.value, "title_raw": t.title_raw,
                "title_elevation": _num(t.title_elevation),
                "bbox": _round_box(t.prov.bbox),
                "rows_count": len(t.rows), "rows": rows_b,
                "vrs_count": len(t.vrs), "vrs": vrs_b,
                "details_count": len(t.details),
                "sketches_count": sum(1 for d in t.details if d.sketch_bbox is not None),
            })
        out.append({
            "page_index": s.page_index, "sheet_no": s.sheet_no,
            "stamp": {"title": s.stamp.title, "cipher": s.stamp.cipher, "revision": s.stamp.revision,
                      "stage": s.stamp.stage, "sheet_label": s.stamp.sheet_label,
                      "bbox": _round_box(s.stamp.prov.bbox)},
            "notes": list(s.notes)[:20],
            "tables": tables_b,
        })
    return out


def _finalize_review(result, pdf_path: Path, filename: str, file_sha256: str):
    from app.rd.ai_parser import review_document

    with pymupdf.open(pdf_path) as pdf:
        return review_document(result, pdf, filename, file_sha256)


def parse_pdf_bytes(content: bytes, filename: str, file_sha256: str, job_id: str, *, config, runner):
    """Разбор для импорта: возвращает проверенный AgentResult (без аналитического заключения).

    Приватный атрибут `_agent_responded` (не сериализуется в JSON) показывает, что агент
    вернул валидный результат (в отличие от чистого фолбэка на бейзлайн).
    """
    doc, meta = _parse_impl(content, filename, file_sha256, job_id, config=config, runner=runner, audit=False)
    agent_responded = isinstance(meta, dict) and bool(meta.get("_agent_responded"))
    object.__setattr__(doc, "_agent_responded", agent_responded)
    return doc


def audit_pdf_bytes(content: bytes, filename: str, file_sha256: str, job_id: str, *, config, runner):
    """Разбор для «Проверки РД»: возвращает (AgentResult, llm_analysis)."""
    return _parse_impl(content, filename, file_sha256, job_id, config=config, runner=runner, audit=True)


def _parse_impl(content: bytes, filename: str, file_sha256: str, job_id: str, *, config, runner, audit: bool):
    """Возвращает (проверенный AgentResult, llm_analysis) или бросает исключение по PDF."""
    from app.rd.pipeline import MAX_PAGES, parse_document, validate_pdf

    if len(content) > 100 * 1024 * 1024:
        raise PdfTooLargeError("PDF больше 100 МБ")
    if hashlib.sha256(content).hexdigest() != file_sha256:
        raise InvalidPdfError("SHA256 файла не совпадает с file_sha256")

    job_dir = Path(config.workdir) / f"job_{job_id}"
    job_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = job_dir / "input.pdf"
    pdf_path.write_bytes(content)

    try:
        with pymupdf.open(pdf_path) as pdf:
            validate_pdf(pdf)
            if pdf.page_count > MAX_PAGES:
                raise InvalidPdfError(f"Слишком много страниц ({pdf.page_count} > {MAX_PAGES})")
            pages_meta = [{"page_index": i, "width_pt": round(p.rect.width, 1), "height_pt": round(p.rect.height, 1)}
                          for i, p in enumerate(pdf)]
        baseline = parse_document(pdf_path, filename=filename, file_sha256=file_sha256,
                                  progress=lambda done, total: None, render=lambda *a: None,
                                  ocr_stamps=False, ocr_tables=False)
    except InvalidPdfError:
        raise
    except Exception as exc:
        raise InvalidPdfError(f"Не удалось обработать PDF штатным парсером: {exc}") from exc

    baseline_sheets_brief = _brief_baseline(baseline)
    input_data = {
        "filename": filename,
        "file_sha256": file_sha256,
        "cipher_norm": baseline.cipher_norm,
        "revision": baseline.revision,
        "pdf_path": str(pdf_path.resolve()),
        "verify_tool": VERIFY_TOOL_PATH,
        "python_bin": sys.executable,
        "pages": pages_meta,
        "baseline_sheets": baseline_sheets_brief,
    }
    input_file = job_dir / "input.json"
    input_file.write_text(json.dumps(input_data, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    result_file = job_dir / "result.json"
    if result_file.exists():
        result_file.unlink()

    prompt = _build_prompt(input_file, result_file, pdf_path, config, baseline.cipher_norm, baseline.revision,
                           baseline_sheets_brief, audit=audit)

    session_key = f"agent:{config.agent_id}:veles-bridge-{job_id}"
    patch = None
    py_bin = str(sys.executable)
    first_cmd = f'"{py_bin}" "{VERIFY_TOOL_PATH}" lines --pdf "{pdf_path.resolve()}" --page 0,1'
    nudge_prompt = (
        "СТОП: в прошлом ходе ты не записал валидный result.json (например, записал в него вывод инструмента проверки "
        "или текст-план вместо JSON-патчей). result.json — это ТОЛЬКО итоговые патчи с ключами stamp_updates, row_updates, "
        "new_rows, которые пишутся ИСКЛЮЧИТЕЛЬНО инструментом write (не через exec и не из Python-кода)!\n"
        f"Если нужно проверить PDF — сделай ОДИН прямой вызов инструмента exec с параметром command в точности:\n{first_cmd}\n"
        "(не оборачивай в python3 -c, всегда указывай --pdf и --page). Затем СРАЗУ вызови инструмент write и запиши в файл "
        f"{result_file} JSON вида {{\"revision\": \"{baseline.revision or '00'}\", \"stamp_updates\": [], \"row_updates\": [], \"new_rows\": []}} "
        "(с реальными патчами, если нашёл, или с пустыми списками, если правок не требуется). Ничего не пиши текстом — в финальном ответе только OK."
    )
    # Для аудита — одна внешняя попытка (внутри runner уже перебираются модели в общем бюджете agent_budget_seconds),
    # чтобы при перегрузке провайдеров страница не ждала два полных цикла подряд.
    prompts = [prompt] if audit else [prompt, nudge_prompt]
    accept_keys = ("row_updates", "stamp_updates", "new_rows", "analysis") if audit else ("row_updates", "stamp_updates", "new_rows")
    runner_kwargs = {}
    if getattr(runner, "supports_accept_keys", False):
        runner_kwargs["accept_keys"] = accept_keys
    for attempt, current_prompt in enumerate(prompts):
        if result_file.exists():
            try:
                result_file.unlink()
            except OSError:
                pass
        try:
            # Для повторной (nudge) попытки берём чистую сессию, чтобы модель не копировала свой прошлый сбойный ответ.
            attempt_session = session_key if attempt == 0 else f"{session_key}:retry{attempt}"
            raw = runner.run_agent(job_dir, current_prompt, timeout=config.default_timeout,
                                   session_key=attempt_session, **runner_kwargs)
        except Exception as exc:
            logger.warning("Job %s: агент моста не вернул результат на попытке %d (%s)", job_id, attempt + 1, exc)
            raw = None
        has_patch_keys = isinstance(raw, dict) and any(k in raw for k in ("row_updates", "stamp_updates", "new_rows"))
        if has_patch_keys or (audit and isinstance(raw, dict) and isinstance(raw.get("analysis"), dict)):
            patch = raw
            break
        if raw is not None and not isinstance(raw, dict):
            logger.warning("Job %s: неожиданный тип ответа агента (%s)", job_id, type(raw).__name__)
        # Если runner прочитал старый result.json или stdout не дал патча — пробуем толчок (до конца списка prompts)
        if result_file.is_file():
            try:
                file_data = json.loads(result_file.read_text(encoding="utf-8"))
                has_file_keys = isinstance(file_data, dict) and any(k in file_data for k in ("row_updates", "stamp_updates", "new_rows"))
                if has_file_keys or (audit and isinstance(file_data, dict) and isinstance(file_data.get("analysis"), dict)):
                    patch = file_data
                    break
            except (OSError, ValueError):
                pass

    from app.rd.ai_parser import AgentResult
    if patch:
        try:
            assembled = _assemble(baseline, patch, file_sha256)
            reviewed_doc = _finalize_review(assembled, pdf_path, filename, file_sha256)
            (job_dir / "reviewed_document.json").write_text(reviewed_doc.model_dump_json(), encoding="utf-8")
            llm_analysis = dict(patch.get("analysis")) if audit and isinstance(patch.get("analysis"), dict) else {}
            if patch is not None and not audit:
                llm_analysis["_agent_responded"] = True
            return (AgentResult(file_sha256=reviewed_doc.file_sha256, cipher_norm=reviewed_doc.cipher_norm,
                                revision=reviewed_doc.revision, sheets=reviewed_doc.sheets), llm_analysis)
        except Exception as exc:
            logger.warning("Job %s: патчи агента не прошли review_document (%s) — возвращаем чистый бейзлайн", job_id, exc)

    fallback = _assemble(baseline, {}, file_sha256)
    reviewed_doc = _finalize_review(fallback, pdf_path, filename, file_sha256)
    (job_dir / "reviewed_document.json").write_text(reviewed_doc.model_dump_json(), encoding="utf-8")
    return (AgentResult(file_sha256=reviewed_doc.file_sha256, cipher_norm=reviewed_doc.cipher_norm,
                        revision=reviewed_doc.revision, sheets=reviewed_doc.sheets), {})


def _compact_sheet_brief(sheets_brief: list | None) -> list[dict]:
    out = []
    for s in sheets_brief or []:
        st = s.get("stamp") or {}
        notes = [str(n)[:160] for n in (s.get("notes") or [])[:8]]
        tables = [{"kind": t.get("kind"), "title": (t.get("title_raw") or "")[:90],
                   "rows_count": t.get("rows_count"), "vrs_count": t.get("vrs_count")}
                  for t in (s.get("tables") or [])]
        out.append({"page_index": s.get("page_index"), "sheet_no": s.get("sheet_no"),
                    "title": st.get("title"), "cipher": st.get("cipher"), "revision": st.get("revision"),
                    "sheet_label": st.get("sheet_label"), "notes": notes, "tables": tables})
    return out


def _audit_pick_pages(brief: list[dict]) -> str:
    n = len(brief)
    if not n:
        return "0"
    table_pages = [s["page_index"] for s in brief if s.get("page_index") is not None and s.get("tables")]
    concrete_pages = [s["page_index"] for s in (brief or []) if s.get("page_index") is not None
                      and any(t.get("kind") == "spec_concrete" for t in (s.get("tables") or []))]
    picked = {0, min(1, n - 1), n - 1}
    for p in (concrete_pages[:1] + table_pages[:1]):
        picked.add(p)
    return ",".join(str(p) for p in sorted(picked)[:6])


def _build_audit_prompt(input_file: Path, result_file: Path, pdf_path: Path,
                        cipher_norm: str, revision: str, baseline_sheets_brief: list | None) -> str:
    py = sys.executable
    tool = VERIFY_TOOL_PATH
    overview = _compact_sheet_brief(baseline_sheets_brief)
    pages_arg = _audit_pick_pages(baseline_sheets_brief)
    first_cmd = f'"{py}" "{tool}" lines --pdf "{pdf_path}" --page {pages_arg}'
    return f"""КОМПЛЕКСНЫЙ АНАЛИЗ АЛЬБОМА для страницы «Проверка РД».
Ты — старший инженер, пишешь краткое заключение по проверке строительного альбома РД для приложения Veles.
Работай быстро: уложись в 2,5–3 минуты, сделай НЕ БОЛЬШЕ 4 вызовов инструментов за весь ход (рекомендуемый порядок — всего 2 вызова: один exec с lines и один write).
Вызывай инструменты ТОЛЬКО штатным механизмом tool/function calling. НИКОГДА не пиши названия инструментов или вызовы команд просто текстом в сообщении и не пиши комментарии-планы вместо вызова инструмента. Запрещено вызывать render или читать PNG-картинки — работай только с текстом.

Ниже уже есть сводка листов, названий в штампах, проектных примечаний (notes) и состава таблиц из штатного парсера. Используй её — не читай файл input.json целиком (он большой):
Шифр альбома: {cipher_norm}; ревизия: {revision or '00'}; страниц: {len(overview)}
{json.dumps(overview, ensure_ascii=False)}

СХЕМА ТВОЕЙ РАБОТЫ:
Шаг 1 — твой ПЕРВЫЙ ход должен быть ТОЛЬКО настоящим вызовом инструмента exec (поле command) с этой командой:
{first_cmd}
Это даст точный текст строк штампов, общих данных и спецификаций с ключевых страниц.
Шаг 2 — при необходимости (если по выводу Шага 1 непонятно название штампа или не хватает текста примечаний) сделай ещё ОДИН пакетный вызов exec с тем же инструментом lines по 2–4 другим номерам страниц (--page N,M,K). Не вызывай lines по одной странице много раз.
Шаг 3 — сразу после Шага 1 (или Шага 2) сделай один вызов инструмента write и запиши файл {result_file}. Больше никаких проверок после этого не делай — система забирает result.json через 15 секунд и завершает процесс, поэтому result.json пиши СТРОГО ОДИН РАЗ в самом конце, уже со всеми данными.

Формат JSON в {result_file} (через инструмент write):
{{
  "cipher_norm": "{cipher_norm}",
  "revision": "{revision or '00'}",
  "stamp_updates": [],
  "row_updates": [],
  "new_rows": [],
  "analysis": {{
    "summary_text": "3–5 предложений: какие листы в альбоме, какие конструкции и классы бетона/арматуры есть, общее качество оформления и что критично проверить инженеру.",
    "remarks": [
      {{"severity": "error|warning|info", "category": "structure|drawing|calc|gost|data", "sheet_no": 2, "page_index": 1, "basis": "verified_pdf|to_verify", "text": "Конкретное замечание с номером листа и прочитанными значениями (марка, класс бетона/арматуры, защитный слой, расхождение названия или штампа)."}}
    ],
    "recommendations": ["2–4 коротких практических действия для инженера перед согласованием"]
  }}
}}
Правила заполнения analysis:
- Патчи stamp_updates / row_updates / new_rows можно оставить пустыми списками, если явных ошибок распознавания не заметил — НЕ переписывай таблицы и не подбирай volume_basis (это делает программа). Если видишь пустое название листа в штампе (title=""), а в тексте Шага 1 оно читается — добавь в stamp_updates элемент {{"page_index": N, "set": {{"title": "Точное название"}}}}.
- В remarks дай 3–10 содержательных замечаний: сверка состава листов и шифров с названием альбома, дубли/пропуски/чужие шифры, несовпадение названия листа и таблиц, указания по классу бетона/арматуры, защитному слою, анкеровке, сварке, противоречия между примечаниями и таблицами.
- basis="verified_pdf" ставь только для фактов, которые реально видны в сводке выше или в выводе lines. Если требование относится к нормам (ГОСТ/СП) или требует взгляда на графику чертежа, которого нет в тексте, ставь basis="to_verify" и формулируй как «Сверить с...» / «Проверить...».
- Нормы: СТРОГО запрещено выдумывать номера пунктов ГОСТ и СП и их точные цифры. Не привязывай город, климат или сейсмику, если их нет в PDF.
- Арифметические итоги бетона и стали считает само приложение в Python — НЕ складывай массы и объёмы сам.
После успешного write напиши в финальном ответе только: OK."""


def _build_prompt(input_file: Path, result_file: Path, pdf_path: Path, config,
                  cipher_norm: str, revision: str, baseline_sheets_brief: list | None = None,
                  audit: bool = False) -> str:
    if audit:
        return _build_audit_prompt(input_file, result_file, pdf_path, cipher_norm, revision, baseline_sheets_brief)
    py = sys.executable
    tool = VERIFY_TOOL_PATH
    pages_with_tables = [s["page_index"] for s in (baseline_sheets_brief or []) if s.get("tables")]
    concrete_pages = [s["page_index"] for s in (baseline_sheets_brief or [])
                      if any(t.get("kind") == "spec_concrete" for t in s.get("tables", []))]
    start_pages = concrete_pages[:2] or pages_with_tables[:2] or [0]
    volume_targets = []
    for bs in (baseline_sheets_brief or []):
        for bt in bs.get("tables", []):
            if bt.get("kind") != "spec_concrete":
                continue
            for r in bt.get("rows", []):
                if r.get("volume_m3") is not None and (r.get("volume_needs_basis") or (r.get("qty") and r.get("qty") > 1)):
                    volume_targets.append(f"page_index={bs['page_index']}, table_index={bt['table_index']}, row_index={r['row_index']} "
                                          f"(поз. {r['pos']}, кол-во {r.get('qty')}, объём в строке {r.get('volume_m3')} м³, примечание: {r.get('note') or '—'})")
    volume_targets_text = "\n".join(f"  - {line}" for line in volume_targets) or "  (строк с обязательным выбором volume_basis нет)"
    # Строки с неопределённостью или явными пропусками — цель проверки «вторым мозгом».
    suspect_targets = []
    unnumbered_pages = []
    for bs in (baseline_sheets_brief or []):
        st = bs.get("stamp") or {}
        if bs.get("sheet_no", 0) <= 0 and (st.get("title") == "Фрагмент без штампа" or not st.get("sheet_label")):
            unnumbered_pages.append(bs["page_index"])
        for bt in bs.get("tables", []):
            if bt.get("kind") in ("vrs", "vrs_opening"):
                continue
            for r in bt.get("rows", []):
                missing_rebar = bt.get("kind") == "spec_rebar" and (r.get("diameter_mm") is None or r.get("mass_total_kg") is None)
                if r.get("uncertain") or missing_rebar:
                    suspect_targets.append(
                        f"page_index={bs['page_index']}, table_index={bt['table_index']}, row_index={r['row_index']} "
                        f"(kind={bt.get('kind')}, поз. {r['pos']}, Ø={r.get('diameter_mm')}, L={r.get('length_mm')}, "
                        f"qty={r.get('qty')}, масса_ед={r.get('mass_unit_kg')}, масса_общ={r.get('mass_total_kg')}, "
                        f"uncertain={r.get('uncertain')}, bbox={r.get('bbox')})"
                    )
    suspect_targets = suspect_targets[:40]
    suspect_text = "\n".join(f"  - {line}" for line in suspect_targets) or "  (явных неопределённых строк с флагом uncertain бейзлайн не выделил)"
    unnumbered_text = ", ".join(str(p) for p in unnumbered_pages[:25]) or "нет"
    start_page_arg = ",".join(str(p) for p in start_pages)
    first_cmd = f'"{py}" "{tool}" lines --pdf "{pdf_path}" --page {start_page_arg}'
    audit_block = _audit_prompt_block() if audit else ""
    time_limit_text = ("Уложись в 2,5–3 минуты: сделай НЕ БОЛЬШЕ 4 вызовов инструментов суммарно (первый lines + "
                       "1–2 пакетных lines по штампам/примечаниям + 1 вызов write с result.json). "
                       "Категорически НЕ вызывай render." if audit else
                       "Уложись в 4–8 минут: сделай не больше 8–12 вызовов инструментов.")
    render_hint = ("- Рендер PNG в этом режиме ЗАПРЕЩЁН: модель работает с текстом, не трать время на картинки — "
                   "используй только lines по текстовому слою и данные input.json." if audit else
                   "- Если на нужном фрагменте текстовый слой пуст или битый — отрендери область в PNG и прочитай её "
                   "инструментом read (используй только при реальной необходимости, lines быстрее):\n"
                   f'  "{py}" "{tool}" render --pdf "{pdf_path}" --page 2 --bbox x0 y0 x1 y1 --dpi 150')
    return f"""СТРОГОЕ ПРАВИЛО №1: Вызывай инструменты ТОЛЬКО через штатный механизм вызова инструментов (tool/function calling). НИКОГДА не пиши вызов инструмента в виде текстовой строки в сообщении — если ты напечатал в ответе слова «exec», «write» или «command» — ты НЕ выполнил действие, а провалил задачу. Запрещены также текстовые обещания («Я сейчас проверю...»).
Твой ПЕРВЫЙ ход должен состоять ИСКЛЮЧИТЕЛЬНО из настоящего вызова инструмента exec (поле command) со следующей командой оболочки (передай эту строку как значение параметра command вызова инструмента):
{first_cmd}

Ты проверяешь и точечно дополняешь разбор строительного альбома РД для системы Veles. Ничего не отправляй наружу и не меняй файлы вне рабочей папки.

ГЛАВНОЕ: штатный детерминированный парсер УЖЕ извлёк ВСЕ таблицы, строки спецификаций, ведомости расхода стали (ВРС), ведомости деталей и эскизы с ТОЧНЫМИ координатами (bbox) строк. НЕ переписывай их заново и НЕ возвращай весь документ — ты присылаешь ТОЛЬКО точечные изменения (патчи). Все остальные строки автоматически остаются без изменений со своими точными bbox. {time_limit_text}

Файл со сводкой бейзлайна: {input_file}
Обозначения внутри: baseline_sheets[] (page_index — 0-based индекс страницы, table_index — индекс таблицы в sheet.tables, row_index — индекс строки в table.rows). Все bbox указаны в координатах страницы PDF (pt).

ОБЯЗАТЕЛЬНАЯ самопроверка сомнительных данных по оригинальному PDF:
Оригинальный PDF, переданный приложением: {pdf_path}
Ты ОБЯЗАН перед любым исправлением или подтверждением сомнительных данных проверить их в этом PDF самостоятельно через exec:
ВАЖНО: вызывай pdf_verify_tool.py НАПРЯМУЮ одной командой оболочки в параметре command инструмента exec (как в строке выше). НЕ оборачивай её в `python3 -c`/`subprocess.run` и НИКОГДА не сохраняй вывод pdf_verify_tool.py в result.json — это разные вещи: lines даёт тебе текст страницы, а result.json пишется инструментом write один раз в самом конце.
- Текст строк с точными координатами (можно сразу несколько страниц через запятую — одним вызовом!):
  "{py}" "{tool}" lines --pdf "{pdf_path}" --page 2,3
  Чтобы не тянуть лишний текст, сужай по области штампа или строки: добавь --bbox x0 y0 x1 y1 (координаты есть в stamp.bbox и row.bbox в input.json).
{render_hint}

Что проверить и дополнить:
1. Штампы (stamp_updates): где stamp.title пустой ("") — проверь текст штампа командой lines по stamp.bbox и передай title (точное наименование листа из штампа, например «Армирование стен», или название схемы с отметкой). Для страниц-фрагментов с плохим штампом (page_index: {unnumbered_text}) можно передать sheet_label (обозначение листа из штампа, например "3.6" или "Лист без номера") и при чётком чтении положительный целочисленный sheet_no (только если этот номер не занят другим листом и стоит в штампе; stamp.sheet_no синхронизируется автоматически). Также можно исправить явно неверно прочитанные cipher или revision штампа. ВАЖНО: колонка «Изм.» (revision в штампе) на разных листах одного альбома ЗАКОННО отличается (у одних 04, у других 03, у других 01) — это НЕ ошибка, НЕ меняй revision массово и не выравнивай под общую ревизию. Верхнеуровневое поле "revision" в result.json — общая ревизия альбома (из имени файла или большинства штампов).
Вот строки бетона, для которых проверь и верни volume_basis (если список пуст или база уже подтверждена программой — достаточно проверить проблемные строки из п. 1б):
{volume_targets_text}

1б. Проблемные и неопределённые строки бейзлайна (проверь их текст по PDF через lines с --bbox или по странице целиком):
{suspect_text}
Для каждой такой строки, где по тексту PDF ты проверил значения и сомнение снято — верни элемент в row_updates с "set": {{"uncertain": false}} (можно вместе с исправленными diameter_mm, length_mm, qty, mass_unit_kg, mass_total_kg, если парсер прочитал их неверно). Если видишь РЕАЛЬНУЮ ошибку в самом проекте (например, опечатку массы у проектировщика) — НЕ подгоняй числа и НЕ сбрасывай uncertain, оставь проектные значения как напечатано. Не более 20–30 таких row_updates за раз; работай пакетно по 5–10 страниц за один вызов lines.

2. Спецификация бетона (kind = "spec_concrete") — ОСНОВНАЯ ТВОЯ ЗАДАЧА. По каждой строке из списка выше верни отдельный элемент в row_updates с ОБОИМИ полями сразу: и "volume_basis" ("per_unit" или "total"), и непустой "volume_basis_reason". Если передать только "volume_basis_reason" без поля "volume_basis" — твоя проверка считается невыполненной!
   - concrete_class: проверь по PDF, указан ли класс бетона у строк, где он null. Передавай ТОЛЬКО реально напечатанный в альбоме класс (проверив через lines), НЕ выдумывай. Если на листе его нет — не передавай поле.
   - volume_basis для строк, где volume_m3 задан: "per_unit" (объём напечатан на ОДНО изделие) или "total" (объём на ВСЮ позицию). Проверь qty, примечание (note), а при сомнении габариты на чертеже через lines. ОБЯЗАТЕЛЬНО пиши непустой volume_basis_reason с конкретным основанием и числами (10–250 символов; если основание получено перекрёстным расчётом, а не прямой записью — честно укажи это и цифры расчёта). Для строк с qty=1 и объёмом за штуку укажи per_unit и объясни (1 шт.). Для конструкций с qty=null и объёмом в примечании проверь смысл по PDF (обычно это объём на всю позицию данной марки на этой отметке -> "total", если подтверждается).
3. Спецификация арматуры и ВРС (kind = "spec_rebar" и "vrs"): проверь, нет ли ошибок разбора отдельных строк (пустой diameter_mm при указанном диаметре, явно потерянная длина), сверяясь с lines по bbox сомнительной строки. ВРС и спецификацию штатная система сверяет сама — не подгоняй количества и массы из проекта друг под друга. Передавай только реальные ошибки чтения PDF, подтверждённые текстом строки.
4. НЕ меняй координаты bbox существующих строк. Значения null или "" в "set" игнорируются (не стирают существующее значение) — просто не включай их в "set".

Формат result.json — запиши строго инструментом write в файл:
{result_file}
{{
  "cipher_norm": "{cipher_norm}",
  "revision": "{revision or '00'}",
  "stamp_updates": [
    {{"page_index": 2, "set": {{"title": "...", "sheet_label": "3.6"}}}}
  ],
  "row_updates": [
    {{"page_index": 2, "table_index": 0, "row_index": 1, "set": {{"volume_basis": "per_unit", "volume_basis_reason": "...", "uncertain": false}}}}
  ],
  "new_rows": []
}}
Включай в списки только реальные изменения/подтверждения. Если менять нечего — запиши {{"stamp_updates": [], "row_updates": [], "new_rows": []}}.
{audit_block}
В финальном ответе напиши ТОЛЬКО: OK.
"""


def _audit_prompt_block() -> str:
    return """ДОПОЛНИТЕЛЬНАЯ ЗАДАЧА — КОМПЛЕКСНЫЙ АНАЛИЗ АЛЬБОМА ДЛЯ СТРАНИЦЫ «ПРОВЕРКА РД».
Кроме патчей ты выполняешь роль ведущего инженера, который изучает альбом РД и пишет заключение. Пользователь на странице «Проверка РД» увидит ТОЛЬКО твой анализ и замечания (без данных импорта в альбом).
Что изучить дополнительно (не больше 1–2 дополнительных пакетных вызовов lines; общий лимит — НЕ БОЛЬШЕ 4 вызовов инструментов и 2,5–3 минут):
1. Структура и состав: соответствует ли набор листов названию комплекта, нет ли явных пропусков/дублей/чужих шифров, совпадают ли названия в штампах с содержимым таблиц (проверяй через один пакетный вызов lines сразу по нескольким --page через запятую по stamp.bbox и заголовкам).
2. Проектные решения и примечания (notes в input.json и текст листов через lines): классы бетона и арматуры, указания по защитному слою, анкеровке, соединениям/сварке, отметкам, особым условиям. Переноси в замечания ТОЛЬКО то, что реально прочитано в PDF, с конкретными значениями и местом. Не пытайся выгрузить все страницы — достаточно 3–6 ключевых страниц (общие данные, план/схема, спецификация).
3. Графика и таблицы: работай ТОЛЬКО по текстовым выводам lines и данным input.json — render не вызывай. Сравни марки/позиции в тексте схемы и в таблице, если текст доступен.
4. Замечания по нормам (ГОСТ/СП/СПДС): СТРОГО запрещено выдумывать номера пунктов норм и конкретные пункты СП/ГОСТ. Не привязывай город, климат или сейсмику, если их нет в PDF. Если требование нормы не проверено по первоисточнику — ставь basis="to_verify" и формулируй как вопрос инженеру («Сверить с ...», «Проверить соответствие требованиям ...»). Для фактов, прочитанных в самом PDF через lines/render — basis="verified_pdf".
5. Все арифметические итоги (суммы бетона, стали, ВРС) приложение считает само в Python — НЕ выдумывай и НЕ складывай массы/объёмы сам в сводные итоги; можешь лишь указывать на замеченные на листе противоречия с указанием чисел, которые видел на странице.

В JSON result.json добавь ключ "analysis" следующей структуры:
"analysis": {
  "summary_text": "3–6 предложений: состав альбома, качество распознавания, главные инженерные риски и вывод для проверяющего.",
  "remarks": [
    {"severity": "error|warning|info", "category": "structure|drawing|calc|gost|data", "sheet_no": 2, "page_index": 1, "basis": "verified_pdf|to_verify", "text": "Конкретное замечание с листом, маркой/осью и проверенными значениями."}
  ],
  "recommendations": ["Короткое практическое действие для инженера перед согласованием РД"]
}
ВАЖНО: система автоматически забирает result.json через 15 секунд после его появления и завершает процесс! Поэтому запиши result.json СТРОГО ОДИН РАЗ и ТОЛЬКО В САМОМ КОНЦЕ, когда готовы и патчи, и поле analysis. Не создавай черновой result.json раньше времени. Если добавить в analysis нечего — запиши "analysis": {"summary_text": "", "remarks": [], "recommendations": []}."""
