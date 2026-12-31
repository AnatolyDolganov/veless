"""Гибридный разбор PDF РД: детерминированный бейзлайн + коррекция агентом с проверкой review_document."""
import hashlib
import json
from pathlib import Path

import pymupdf

from .openclaw_runner import BridgeAgentError


class PdfTooLargeError(Exception):
    pass


class InvalidPdfError(Exception):
    pass


def _clamp_box(bbox, width: float, height: float) -> list[float]:
    try:
        x0, y0, x1, y1 = (float(v) for v in bbox)
    except (TypeError, ValueError):
        return [0.0, 0.0, min(10.0, width), min(10.0, height)]
    x0 = max(0.0, min(x0, width - 1))
    y0 = max(0.0, min(y0, height - 1))
    x1 = max(x0 + 0.5, min(x1, width))
    y1 = max(y0 + 0.5, min(y1, height))
    return [x0, y0, x1, y1]


def _num(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    try:
        return float(str(value).replace(",", ".").strip())
    except ValueError:
        return None


def parse_pdf_bytes(content: bytes, filename: str, file_sha256: str, job_id: str, *, config, runner):
    """Возвращает AgentResult (валидированный через review_document) или бросает исключение."""
    from app.rd.ai_parser import AgentResult, review_document
    from app.rd.pipeline import MAX_PAGES, parse_document, validate_pdf
    from app.rd.schemas import Provenance, Sheet, Source, SpecRow, Stamp, Table, TableKind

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
        baseline = parse_document(pdf_path, filename=filename, file_sha256=file_sha256,
                                  progress=lambda done, total: None, render=lambda *a: None,
                                  ocr_stamps=False, ocr_tables=False)
    except Exception as exc:
        raise InvalidPdfError(f"Не удалось обработать PDF штатным парсером: {exc}") from exc

    blocks = {}
    block_rows = []
    pages_meta = []
    with pymupdf.open(pdf_path) as pdf:
        if pdf.page_count > MAX_PAGES:
            raise InvalidPdfError(f"Слишком много страниц ({pdf.page_count} > {MAX_PAGES})")
        for idx, page in enumerate(pdf):
            pages_meta.append({"page_index": idx, "width_pt": page.rect.width, "height_pt": page.rect.height})
            for b in page.get_text("blocks"):
                text = str(b[4]).strip()
                if not text or len(b) < 5:
                    continue
                bid = f"b{idx}_{len(blocks)}"
                bbox = _clamp_box(b[:4], page.rect.width, page.rect.height)
                blocks[bid] = {"page_index": idx, "bbox": bbox, "text": text}
                block_rows.append({"block_id": bid, "page_index": idx,
                                   "bbox": [round(v, 1) for v in bbox], "text": text[:260]})

    # Компактный контекст для агента (приоритет нижней части листа — штампы, затем табличные строки)
    block_rows.sort(key=lambda item: (item["page_index"], -item["bbox"][1]))
    compact_baseline = []
    for s in baseline.sheets:
        compact_baseline.append({
            "page_index": s.page_index,
            "sheet_no": s.sheet_no,
            "stamp": {"cipher": s.stamp.cipher, "cipher_norm": s.stamp.cipher_norm,
                      "revision": s.stamp.revision, "title": s.stamp.title, "stage": s.stamp.stage},
            "tables": [{"kind": t.kind.value, "title_raw": t.title_raw,
                        "row_count": len(t.rows),
                        "rows": [{"pos": r.pos, "name": r.name, "diameter_mm": r.diameter_mm,
                                  "length_mm": r.length_mm, "qty": r.qty, "unit": r.unit}
                                 for r in t.rows[:12]]} for t in s.tables],
        })

    input_data = {
        "filename": filename,
        "file_sha256": file_sha256,
        "cipher_norm": baseline.cipher_norm,
        "revision": baseline.revision,
        "pages": pages_meta,
        "baseline_sheets": compact_baseline,
        "text_blocks": block_rows[:800],
    }
    input_file = job_dir / "input.json"
    input_file.write_text(json.dumps(input_data, ensure_ascii=False, indent=1, default=str), encoding="utf-8")

    kinds = [k.value for k in TableKind if k.value.startswith("spec_") or k.value == "work_quantities"]
    prompt = f"""Ты выполняешь разбор строительного альбома РД для приложения Veles. Ничего не отправляй наружу и не меняй файлы вне рабочей папки.

Входной файл: {input_file}
Запиши итоговый JSON строго в файл: {job_dir / 'result.json'} (инструментом write). В финальном ответе напиши только OK.

Во входном файле есть: cipher_norm, revision (документа по версии штатного парсера), pages (все страницы), baseline_sheets (результат штатного парсера с координатами), text_blocks (текстовые блоки PDF с полем block_id и page_index; файл может быть большим — читай его частями через read с offset/limit).

Составь result.json со структурой:
{{
  "cipher_norm": "{baseline.cipher_norm}",
  "revision": "{baseline.revision}",
  "sheets": [
    {{
      "page_index": 0,
      "sheet_no": 1,
      "sheet_label": null,
      "stamp": {{"cipher": "шифр альбома", "revision": "00", "title": "наименование листа", "stage": "РД"}},
      "tables": [
        {{"kind": "spec_rebar", "title_raw": "Спецификация арматуры",
          "rows": [{{"pos": "1", "name": "Арматура A500C Ø12", "diameter_mm": 12, "length_mm": 6000, "qty": 10, "unit": "шт", "concrete_class": null, "volume_m3": null, "mass_total_kg": 106.6, "block_id": "b0_12"}}]}}
      ]
    }}
  ]
}}

Жёсткие правила:
- Должно быть ровно {len(baseline.sheets)} листов с page_index от 0 до {len(baseline.sheets) - 1} по одному разу.
- sheet_no — целое положительное (номер листа в альбоме, например 1, 2, 3...), у всех листов РАЗНЫЕ; stamp.sheet_no указывай равным sheet_no.
- stamp.cipher и stamp.revision ставь так, чтобы у большинства листов с таблицами они совпадали с верхними cipher_norm и revision (если уверен в шифре из штампа — используй его).
- kind таблицы только из: {", ".join(kinds)}. Для листов без таблиц укажи tables: [] (бейзлайн дополнит пустые листы сам).
- В строках обязательны непустые pos (строка, если нет — поставь порядковый номер) и name; diameter_mm, length_mm, qty, volume_m3, mass_total_kg — числа или null. block_id указывай из text_blocks этой же страницы, если строка взята из текста (если строка взята из бейзлайна без нового block_id — null).
"""
    session_key = f"agent:{config.agent_id}:veles-bridge-{job_id}"
    raw = runner.run_agent(job_dir, prompt, timeout=config.default_timeout, session_key=session_key)

    try:
        assembled = _assemble(raw, baseline, blocks, file_sha256)
        with pymupdf.open(pdf_path) as pdf:
            review_document(assembled, pdf, filename, file_sha256)
        return assembled
    except Exception:
        fallback = AgentResult(file_sha256=baseline.file_sha256, cipher_norm=baseline.cipher_norm,
                               revision=baseline.revision, sheets=[s.model_copy(deep=True) for s in baseline.sheets])
        try:
            with pymupdf.open(pdf_path) as pdf:
                review_document(fallback, pdf, filename, file_sha256)
            return fallback
        except Exception as exc:
            raise BridgeAgentError("Результат агента и штатный бейзлайн не прошли проверку схемы") from exc


def _assemble(data: dict, baseline, blocks: dict, file_sha256: str):
    from app.rd.ai_parser import AgentResult
    from app.rd.schemas import Provenance, Sheet, Source, SpecRow, Stamp, Table, TableKind

    if not isinstance(data, dict) or not isinstance(data.get("sheets"), list):
        raise ValueError("Неверный формат result.json")
    by_page = {s["page_index"]: s for s in data["sheets"] if isinstance(s, dict) and "page_index" in s}
    base_by_page = {s.page_index: s for s in baseline.sheets}
    pages = sorted(base_by_page)
    if set(by_page) != set(pages):
        raise ValueError("Агент покрыл не все страницы документа")

    used_numbers = set()
    resolved_numbers = {}
    for p in pages:
        base_s = base_by_page[p]
        candidate = _as_int(by_page[p].get("sheet_no"))
        if candidate is None or candidate <= 0 or candidate in used_numbers:
            candidate = base_s.sheet_no if base_s.sheet_no not in used_numbers else None
        if candidate is None:
            candidate = p + 1
            while candidate in used_numbers:
                candidate += 1
        used_numbers.add(candidate)
        resolved_numbers[p] = candidate

    doc_cipher = str(data.get("cipher_norm") or baseline.cipher_norm or "").strip()
    doc_rev = str(data.get("revision") if data.get("revision") is not None else baseline.revision)
    sheets = []
    for p in pages:
        base_s = base_by_page[p]
        item = by_page[p]
        page_w, page_h = base_s.width_pt or 595.0, base_s.height_pt or 842.0
        fallback_prov = base_s.stamp.prov.model_copy(deep=True)
        fallback_prov.page = p
        stamp_data = item.get("stamp") if isinstance(item.get("stamp"), dict) else {}
        sheet_no = resolved_numbers[p]
        stamp = Stamp(
            cipher=str(stamp_data.get("cipher") or base_s.stamp.cipher or doc_cipher),
            cipher_norm=base_s.stamp.cipher_norm or "",
            stage=stamp_data.get("stage") or base_s.stamp.stage or "РД",
            sheet_no=sheet_no,
            sheet_label=stamp_data.get("sheet_label") or item.get("sheet_label") or base_s.stamp.sheet_label,
            sheets_total=base_s.stamp.sheets_total,
            title=str(stamp_data.get("title") or base_s.stamp.title or "Лист РД")[:500],
            object_name=base_s.stamp.object_name,
            revision=str(stamp_data.get("revision") if stamp_data.get("revision") is not None else doc_rev),
            prov=Provenance(page=p, bbox=list(fallback_prov.bbox) if fallback_prov.bbox else _clamp_box([20, page_h - 100, page_w - 20, page_h - 20], page_w, page_h),
                            source=Source.llm, confidence=0.8, raw=base_s.stamp.prov.raw or "agent"),
        )

        tables = []
        raw_tables = item.get("tables") if isinstance(item.get("tables"), list) else []
        for t_idx, t_item in enumerate(raw_tables):
            if not isinstance(t_item, dict):
                continue
            try:
                kind = TableKind(str(t_item.get("kind") or "spec_rebar"))
            except ValueError:
                kind = TableKind.spec_rebar
            base_table_prov = (base_s.tables[t_idx].prov.model_copy(deep=True)
                               if t_idx < len(base_s.tables) else stamp.prov.model_copy(deep=True))
            base_table_prov.page = p
            if not base_table_prov.bbox:
                base_table_prov.bbox = stamp.prov.bbox
            rows = []
            raw_rows = t_item.get("rows") if isinstance(t_item.get("rows"), list) else []
            for r_item in raw_rows:
                if not isinstance(r_item, dict):
                    continue
                name = str(r_item.get("name") or "").strip()
                if not name:
                    continue
                block_id = r_item.get("block_id")
                if block_id in blocks and blocks[block_id]["page_index"] == p:
                    binfo = blocks[block_id]
                    prov = Provenance(page=p, bbox=binfo["bbox"], source=Source.llm,
                                      confidence=0.8, raw=binfo["text"][:200])
                else:
                    prov = base_table_prov.model_copy(deep=True)
                qty = _num(r_item.get("qty"))
                rows.append(SpecRow(
                    pos=str(r_item.get("pos") if r_item.get("pos") is not None else "-")[:64] or "-",
                    name=name[:500],
                    diameter_mm=_num(r_item.get("diameter_mm")),
                    length_mm=_num(r_item.get("length_mm")),
                    qty=qty,
                    unit=str(r_item.get("unit"))[:32] if r_item.get("unit") else None,
                    mass_total_kg=_num(r_item.get("mass_total_kg")),
                    concrete_class=str(r_item.get("concrete_class"))[:32] if r_item.get("concrete_class") else None,
                    volume_m3=_num(r_item.get("volume_m3")),
                    prov=prov,
                ))
            if rows:
                tables.append(Table(kind=kind, title_raw=str(t_item.get("title_raw") or "Спецификация")[:500],
                                    prov=base_table_prov, rows=rows))
        if not any(t.rows for t in tables) and base_s.tables:
            tables = [t.model_copy(deep=True) for t in base_s.tables]
            for t in tables:
                t.prov.page = p
        sheets.append(Sheet(sheet_no=sheet_no, page_index=p, width_pt=page_w, height_pt=page_h,
                            stamp=stamp, tables=tables))

    cipher_norm = doc_cipher or baseline.cipher_norm
    return AgentResult(file_sha256=file_sha256, cipher_norm=cipher_norm, revision=doc_rev, sheets=sheets)


def _as_int(value):
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
