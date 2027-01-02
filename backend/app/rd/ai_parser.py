"""Server-to-server client for the optional RD extraction agent."""
import asyncio
from decimal import Decimal, ROUND_HALF_UP
from itertools import chain
import logging

import pymupdf
from pydantic import BaseModel, ConfigDict, Field

from . import ai_ssh, bridge_client, repository
from .normalize import canon_cipher
from .pipeline import MAX_PAGES, validate_pdf
from .schemas import Document, Sheet, Source, TableKind
from .validate import document_issues, issue

log = logging.getLogger(__name__)


class AgentResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    cipher_norm: str = Field(min_length=1, max_length=255)
    revision: str = Field(min_length=1, max_length=32)
    sheets: list[Sheet] = Field(min_length=1, max_length=MAX_PAGES)


def checked_box(box, page):
    if box is not None and not (
        0 <= box[0] < box[2] <= page.rect.width and 0 <= box[1] < box[3] <= page.rect.height
    ):
        raise ValueError("Invalid page coordinates")


def check_sql_ints(*values):
    if any(value is not None and not -(2**63) <= value < 2**63 for value in values):
        raise ValueError("Integer does not fit the RD store")


def _plain_decimal(amount: Decimal) -> Decimal:
    text = format(amount, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return Decimal(text or "0")


def volume_basis_values(volume_m3, qty, basis):
    """Согласованные unit/total объёмы для подтверждённого основания, иначе None."""
    if basis not in ("per_unit", "total") or volume_m3 is None:
        return None, None
    try:
        volume = Decimal(str(volume_m3))
        count = Decimal(str(qty)) if qty is not None else None
    except (ArithmeticError, ValueError):
        return None, None
    if not volume.is_finite() or volume <= 0 or (count is not None and not count.is_finite()):
        return None, None
    if basis == "per_unit":
        unit = volume
        total = volume * count if count is not None else volume
    else:
        total = volume
        unit = volume / count if count is not None and count > 0 else volume
    return (_plain_decimal(unit.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)),
            _plain_decimal(total.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)))


def confirmed_volume_basis(row):
    return (row.volume_basis in ("per_unit", "total") and row.volume_m3 is not None
            and bool((row.volume_basis_reason or "").strip()))


def review_document(result, pdf, filename, digest):
    cipher = canon_cipher(result.cipher_norm)
    if not cipher or result.file_sha256 != digest:
        raise ValueError("Unusable agent document identity")
    sheets = sorted(result.sheets, key=lambda sheet: sheet.page_index)
    if [sheet.page_index for sheet in sheets] != list(range(pdf.page_count)):
        raise ValueError("Agent result does not cover the PDF exactly once")
    if len({sheet.sheet_no for sheet in sheets}) != len(sheets):
        raise ValueError("Duplicate drawing numbers in agent result")
    doc = Document(file_sha256=digest, filename=filename, cipher_norm=cipher,
                   revision=result.revision, sheets=sheets)
    usable = False

    for sheet in sheets:
        page = pdf[sheet.page_index]
        sheet.width_pt, sheet.height_pt = page.rect.width, page.rect.height
        stamp = sheet.stamp
        check_sql_ints(sheet.sheet_no)
        stamp.cipher_norm = canon_cipher(stamp.cipher)
        if stamp.sheet_no != sheet.sheet_no:
            raise ValueError("Agent stamp and sheet numbers differ")

        provenance = [stamp.prov, *(placement.prov for placement in sheet.placements)]
        has_rows = any(table.rows or table.vrs or table.details for table in sheet.tables)
        # Идентичность листа — совпадение шифра и наличие номера/обозначения листа. Колонка «Изм.»
        # (stamp.revision) на разных листах одного альбома законно различается (например 04, 03, 01)
        # и не должна делать неопределёнными все строки листа.
        has_identity = stamp.cipher_norm == doc.cipher_norm and (
            sheet.sheet_no > 0 or bool(stamp.sheet_label)
        )
        if has_rows:
            usable |= has_identity
            if not has_identity:
                doc.issues.append(issue("E114", "ИИ-парсер не подтвердил шифр, ревизию или номер листа. Сверьте штамп.",
                                        sheet, bbox=stamp.prov.bbox))
        for table in sheet.tables:
            provenance.append(table.prov)
            provenance.extend(entry.prov for entry in chain(table.rows, table.vrs, table.details))
            for row in table.rows:
                check_sql_ints(row.diameter_mm, row.length_mm)
                if row.prov.source in (Source.llm, Source.ocr):
                    # Rows produced by the AI/OCR path always need a reviewer; deterministic
                    # baseline rows keep the provenance and verification flags they arrived with.
                    row.verified = False
                row.uncertain = row.uncertain or not has_identity
                if confirmed_volume_basis(row):
                    unit, total = volume_basis_values(row.volume_m3, row.qty, row.volume_basis)
                    if total is not None:
                        row.volume_unit_m3, row.volume_total_m3 = unit, total
                        row.volume_basis_reason = row.volume_basis_reason.strip()[:300]
                        row.volume_needs_basis = False
                        if has_identity:
                            row.uncertain = False
                        continue
                # An inferred basis for a concrete volume needs the reviewer's confirmation.
                row.volume_basis = row.volume_total_m3 = row.volume_unit_m3 = row.volume_basis_reason = None
                row.volume_needs_basis = (table.kind == TableKind.spec_concrete and row.volume_m3 is not None
                                          and row.qty is not None and row.qty > 1)
                row.uncertain |= row.volume_needs_basis
            for entry in table.vrs:
                check_sql_ints(entry.diameter_mm)
            for detail in table.details:
                check_sql_ints(detail.variant_idx)
                checked_box(detail.sketch_bbox, page)
        for prov in provenance:
            if prov.page != sheet.page_index:
                raise ValueError("Invalid provenance page")
            checked_box(prov.bbox, page)
            # Keep the real provenance (rule/ocr/llm/manual); only AI-produced entries stay AI.

    if not usable:
        raise ValueError("No extracted entries on an identified sheet")
    doc.issues.extend(document_issues(doc))
    return doc


def try_parse(source, *, filename, digest, settings, progress, render, bridge_settings=None, notify=None):
    def emit(text):
        if notify is not None:
            notify(text)

    if bridge_settings is not None and bridge_settings.enabled:
        emit("ИИ-агент анализирует документ через внешний мост. Обычно это занимает несколько минут (до 15 минут при загрузке модели) — страница обновляется автоматически.")
        try:
            raw_reply = bridge_client.parse_pdf(bridge_settings, source_path=source, filename=filename,
                                                digest=digest, return_llm_flag=True)
            payload, llm_flag = raw_reply if isinstance(raw_reply, tuple) else (raw_reply, None)
            with pymupdf.open(source) as pdf:
                doc = review_document(AgentResult.model_validate_json(payload), pdf, filename, digest)
        except (bridge_client.BridgeClientError, OSError, ValueError, ArithmeticError, RecursionError) as exc:
            log.warning("Bridge AI result unavailable (%s); using the standard parser", type(exc).__name__)
            emit("ИИ-агент не смог обработать документ (мост недоступен или результат не прошёл проверку) — используется штатный разбор PDF без ИИ.")
            return None
        with pymupdf.open(source) as pdf:
            for sheet in doc.sheets:
                render(pdf[sheet.page_index], sheet.page_index, sheet)
                progress(sheet.page_index + 1, pdf.page_count)
        if llm_flag is False:
            emit("ИИ-мост вернул штатный разбор без правок ИИ-агента (модель перегружена или нарушила формат ответа) — использован программный разбор PDF. Позже можно запустить повторный разбор.")
        elif llm_flag == "confirmed":
            emit("Документ проверен ИИ-агентом через внешний мост: агент не внёс дополнительных правок к программному разбору (итоговые значения сверены с PDF и подтверждены).")
        else:
            emit("Документ обработан ИИ-агентом через внешний мост.")
        return doc

    if not settings["enabled"]:
        return None

    with pymupdf.open(source) as pdf:
        validate_pdf(pdf)
        try:
            connection = ai_ssh.Settings.model_validate(settings)
            result = asyncio.run(ai_ssh.exchange(connection, ai_ssh.identity(repository.root()),
                                                 source=source, filename=filename, digest=digest))
            doc = review_document(AgentResult.model_validate_json(result), pdf, filename, digest)
        except (OSError, ValueError, ArithmeticError, RecursionError) as exc:
            log.warning("RD AI result unavailable (%s); using the standard parser", type(exc).__name__)
            return None

        for sheet in doc.sheets:
            render(pdf[sheet.page_index], sheet.page_index, sheet)
            progress(sheet.page_index + 1, pdf.page_count)
        return doc


def try_parse_audit(source, *, filename, digest, bridge_settings=None, progress=None, render=None, notify=None):
    """Комплексный анализ «Проверки РД» через мост. Возвращает (doc, llm_analysis) или None при фолбэке."""
    def emit(text):
        if notify is not None:
            notify(text)

    if bridge_settings is None or not bridge_settings.enabled:
        emit("Выполняется программный анализ PDF (структура, спецификации, ВРС, арифметика и замечания).")
        return None

    emit("ИИ-агент изучает альбом РД: структуру и штампы, спецификации и ВРС, графику и замечания по нормам. "
         "Это может занять несколько минут — страница обновляется автоматически.")
    try:
        data = bridge_client.audit_pdf(bridge_settings, source_path=source, filename=filename, digest=digest)
        agent_result = AgentResult.model_validate(data["result"])
        with pymupdf.open(source) as pdf:
            doc = review_document(agent_result, pdf, filename, digest)
            if render is not None:
                for sheet in doc.sheets:
                    render(pdf[sheet.page_index], sheet.page_index, sheet)
                    if progress is not None:
                        progress(sheet.page_index + 1, pdf.page_count)
        llm_analysis = data.get("analysis") if isinstance(data.get("analysis"), dict) else {}
        emit("Комплексный анализ через ИИ-мост завершён. Заключение и замечания сохранены — повторная загрузка того же файла откроет этот результат.")
        return doc, llm_analysis
    except (bridge_client.BridgeClientError, OSError, ValueError, ArithmeticError, RecursionError) as exc:
        log.warning("Bridge audit unavailable (%s); falling back to standard parser and deterministic analysis", type(exc).__name__)
        emit("ИИ-мост недоступен или вернул ошибку — выполняется программный разбор и сводная проверка без ИИ-заключения.")
        return None
