"""Виртуальный помощник, этап 2 концепта docs/AI_ASSISTANT.md: черновики текстов.

Два детерминированных черновика (правила берут факты из данных, модель лишь
полирует формулировку при ASSISTANT_LLM=on):
  return_reason — причина возврата отчёта офисом (инженер/руководитель);
  reply_return  — ответ прораба на причину возврата (в примечание отчёта).
Черновик всегда редактирует человек: кнопки «править/принять» в SPA.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from .models import ShiftReport

# обязательные этапы отчёта (machinery/materials — опциональны, verified/
# returned — статусы, а не этапы заполнения)
REQUIRED_STAGES = {
    "rollcall": "перекличка",
    "works": "работы за смену",
    "timesheet": "табель (часы)",
}


def draft_return_reason(db: Session, r: ShiftReport) -> tuple[str, list[str]]:
    """Причина возврата: незакрытые этапы + замечания автоэкспертизы."""
    from .routers.assistant import report_remarks
    from .routers.reports import report_dict
    d = report_dict(db, r)
    stages = d.get("stages") or {}
    missing = [t for k, t in REQUIRED_STAGES.items() if not stages.get(k)]
    remarks = report_remarks(db, r)
    parts: list[str] = []
    facts: list[str] = []
    if missing:
        parts.append("не заполнены этапы: " + ", ".join(missing))
        facts.append("missing_stages")
    if remarks:
        parts.append("замечания автоэкспертизы: "
                     + "; ".join(x["title"] for x in remarks[:4]))
        facts.append("remarks")
    if not parts:
        parts.append("объёмы не сходятся с РД — приложите пояснения и схему")
        facts.append("rd_mismatch")
    text = ("Отчёт возвращён на доработку: " + "; ".join(parts)
            + ". Исправьте и отправьте повторно.")
    return text, facts


def draft_reply_return(db: Session, r: ShiftReport) -> tuple[str, list[str]]:
    """Ответ прораба на причину возврата: что устранено по текущему состоянию."""
    from .routers.assistant import report_remarks
    remarks = report_remarks(db, r)
    reason = (r.return_reason or "причина не указана").strip()
    if not remarks:
        tail = ("замечания устранены, отчёт дополнен по причине возврата "
                "и готов к повторной отправке.")
        facts = ["resolved"]
    else:
        tail = ("частично устранено; перед отправкой закройте: "
                + "; ".join(x["title"] for x in remarks[:4]) + ".")
        facts = ["open_remarks"]
    text = f"По причине возврата «{reason}»: {tail}"
    return text, facts
