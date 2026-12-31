"""Предложения привязки работ и мест выполнения работ для импорта альбома в древо объекта."""
import json
from pathlib import Path

from .openclaw_runner import BridgeAgentError


def sanitize_options(answer: dict, sources: list, works: list, locations: list) -> dict:
    work_ids = {w["id"] for w in works if isinstance(w, dict) and isinstance(w.get("id"), int)}
    loc_ids = {l["id"] for l in locations if isinstance(l, dict) and isinstance(l.get("id"), int)}
    allowed_sources = {}
    for s in sources:
        if isinstance(s, dict) and isinstance(s.get("id"), int) and s["id"] > 0:
            allowed_sources[s["id"]] = {wid for wid in s.get("work_ids", [])
                                        if isinstance(wid, int) and not isinstance(wid, bool)}
    raw_sug = answer.get("suggested_options") if isinstance(answer.get("suggested_options"), dict) else {}

    def pick(value):
        return value if isinstance(value, int) and not isinstance(value, bool) and value in work_ids else None

    loc = raw_sug.get("default_location_id")
    if not (isinstance(loc, int) and not isinstance(loc, bool) and loc in loc_ids):
        loc = None

    bindings = {}
    raw_b = raw_sug.get("work_bindings")
    if isinstance(raw_b, dict):
        for key, values in raw_b.items():
            if not isinstance(values, list):
                continue
            try:
                sid = int(key)
            except (TypeError, ValueError):
                continue
            if sid not in allowed_sources or str(sid) in bindings:
                continue
            clean = []
            for v in values:
                if isinstance(v, int) and not isinstance(v, bool) and v in allowed_sources[sid] and v not in clean:
                    clean.append(v)
            if clean:
                bindings[str(sid)] = clean[:30]

    raw_notes = answer.get("notes") if isinstance(answer.get("notes"), list) else []
    return {
        "summary": str(answer.get("summary") or "Предложение привязок сформировано")[:4000],
        "suggested_options": {
            "concrete_work_id": pick(raw_sug.get("concrete_work_id")),
            "rebar_work_id": pick(raw_sug.get("rebar_work_id")),
            "default_location_id": loc,
            "work_bindings": bindings,
        },
        "notes": [n[:1000] for n in raw_notes if isinstance(n, str)][:50],
    }


def process_tree_import(payload: dict, job_id: str, *, config, runner) -> dict:
    job_dir = Path(config.workdir) / f"job_{job_id}"
    job_dir.mkdir(parents=True, exist_ok=True)
    sources = payload.get("sources") or []
    works = payload.get("works") or []
    locations = payload.get("locations") or []

    tables = payload.get("tables") or []
    input_data = {
        "album": payload.get("album") or {},
        "revision_id": payload.get("revision_id"),
        "tables": tables[:500],
        "sources": sources[:500],
        "works": works[:3000],
        "current_options": payload.get("current_options") or {},
        "locations": locations[:2000],
    }
    input_file = job_dir / "input.json"
    input_file.write_text(json.dumps(input_data, ensure_ascii=False, indent=1, default=str), encoding="utf-8")

    prompt = f"""Ты помогаешь инженеру привязать ведомость альбома РД к видам работ и местам выполнения работ в системе учёта Veles. Это ТОЛЬКО черновик: его подтвердит человек. Ничего не отправляй наружу и не меняй чужие файлы.

Входные данные: {input_file}
Запиши результат инструментом write в файл: {job_dir / 'result.json'} (в финальном ответе напиши OK).

Правила:
- В sources[] поле id — идентификатор источника (ведомости/таблицы), а work_ids — допустимые для него ID работ. В current_options может быть уже подтверждённый пользователем вариант options — учитывай его приоритетно.
- Подбери для каждого полезного источника подходящие work_id ТОЛЬКО из его work_ids (не больше 30 на источник).
- concrete_work_id и rebar_work_id выбирай ТОЛЬКО из works[].id (если подходящих нет — null).
- default_location_id выбирай ТОЛЬКО из locations[].id (если непонятно — null). Чтобы определить место выполнения работ, смотри отметки и названия схем в tables[] (поля sheet_no, title, kind), названия источников sources[].title, notes и наименования в locations[].name: подбирай максимально близкий по смыслу/отметке раздел древа. Если подходящего раздела в locations[] нет — оставь null и отрази в notes.
- work_bindings заполняй максимально полно для всех источников с осмысленными work_ids (сверяй названия работ works[].name с наименованием таблицы источника label/title и family: армирование/арматура — к rebar/спецификациям стержней, бетонирование — к бетонным спецификациям, монтаж металла/муфт/закладных — к соответствующим работам из work_ids). Не назначай работу, чей id не входит в work_ids конкретного источника.

Время: не трать время на чтение чужих файлов, работай только с {input_file} и запиши {job_dir / 'result.json'} (это должно занять 2–5 минут).

Формат result.json:
{{
  "summary": "1-2 предложения на русском, что предложено",
  "suggested_options": {{
    "concrete_work_id": null,
    "rebar_work_id": null,
    "default_location_id": null,
    "work_bindings": {{"101": [11]}}
  }},
  "notes": ["краткое примечание при необходимости"]
}}
"""
    session_key = f"agent:{config.agent_id}:veles-bridge-{job_id}"
    answer = runner.run_agent(job_dir, prompt, timeout=config.proposal_timeout, session_key=session_key)
    if not isinstance(answer, dict):
        raise BridgeAgentError("Агент вернул не словарь")
    return sanitize_options(answer, sources, works, locations)
