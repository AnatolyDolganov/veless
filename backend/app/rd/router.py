import asyncio
from decimal import Decimal
import json
from pathlib import Path
import logging
import sqlite3
import subprocess
import threading
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from ..audit import write_audit
from ..database import get_db
from ..security import require_roles
from ..services.rd_album_import import add_accepted_sheet_materials
from ..services.site_catalog import lock_catalog
from . import ai_ssh, analysis as rd_analysis, bridge_client, repository as rd
from .concrete_volume import candidates as volume_candidates, reconciliation, revision_source
from .export import workbook
from .normalize import canon_class, canon_mark
from .schemas import DetailSketch, Provenance, Severity, Source, SpecRow, VrsRow
from .uploads import add_chunk, cancel_upload, direct_upload, queue_comparison, start_upload

reviewer = require_roles("engineer", "admin")
admin_only = require_roles("admin")
Reviewer = Annotated[object, Depends(reviewer)]
WorkerUpload = Annotated[UploadFile, File()]
router = APIRouter(prefix="/rd", tags=["РД"], dependencies=[Depends(reviewer)])


def db_path():
    path = rd.root()
    rd.initialize(path)
    return path


DBPath = Annotated[Path, Depends(db_path)]


class UploadRequest(BaseModel):
    filename: str
    size: int = Field(gt=0)


class Resolution(BaseModel):
    note: str = Field(min_length=1, max_length=2000)


def ai_public_key(path: Path):
    try:
        return ai_ssh.public_key(ai_ssh.identity(path))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


@router.get("/ai-parser-settings", dependencies=[Depends(admin_only)])
def get_ai_parser_settings(path: DBPath, response: Response):
    response.headers["Cache-Control"] = "no-store"
    with rd.connection(path) as db:
        settings = ai_ssh.Settings.model_validate(rd.ai_parser_settings(db))
    return {**settings.model_dump(mode="json"), "public_key": ai_public_key(path)}


@router.put("/ai-parser-settings", dependencies=[Depends(admin_only)])
def put_ai_parser_settings(payload: ai_ssh.Settings, path: DBPath, response: Response):
    response.headers["Cache-Control"] = "no-store"
    key = ai_public_key(path)
    if payload.enabled and key is None:
        raise HTTPException(422, "Создайте SSH-ключ приложения перед включением ИИ-парсера.")
    settings = payload.model_dump(mode="json")
    with rd.connection(path, write=True) as db:
        db.execute("""INSERT INTO rd_ai_ssh_settings(id,enabled,address,port,username,host_key,timeout_seconds)
                    VALUES(1,:enabled,:address,:port,:username,:host_key,:timeout_seconds)
                    ON CONFLICT(id) DO UPDATE SET enabled=excluded.enabled,address=excluded.address,
                        port=excluded.port,username=excluded.username,host_key=excluded.host_key,
                        timeout_seconds=excluded.timeout_seconds""", settings)
    return {**settings, "public_key": key}


@router.post("/ai-parser-settings/key", dependencies=[Depends(admin_only)])
def create_ai_parser_key(path: DBPath):
    try:
        return {"public_key": ai_ssh.create_identity(ai_ssh.identity(path))}
    except (OSError, ValueError, subprocess.SubprocessError):
        raise HTTPException(503, "Не удалось создать SSH-ключ приложения. Проверьте OpenSSH и права на каталог РД.")


@router.post("/ai-parser-settings/check", dependencies=[Depends(admin_only)])
async def check_ai_parser_connection(payload: ai_ssh.Settings, path: DBPath):
    if not payload.complete:
        raise HTTPException(422, "Укажите IP, пользователя и ключ SSH сервера.")
    try:
        await ai_ssh.exchange(payload, ai_ssh.identity(path))
    except (OSError, ValueError):
        return {"ready": False}
    return {"ready": True}


def found(row, label):
    if row is None:
        raise HTTPException(404, f"{label} не найден.")
    return row


def review(row):
    if row["status"] != "review":
        raise HTTPException(409, "Изменения разрешены только во время проверки.")


def item_context(db, item_id):
    return found(db.execute("""
        SELECT i.*, t.kind, s.revision_id,s.id AS sheet_id,r.status FROM rd_item i
        JOIN rd_table t ON t.id=i.table_id JOIN rd_sheet s ON t.sheet_id=s.id
        JOIN rd_revision r ON s.revision_id=r.id WHERE i.id=?""", (item_id,)).fetchone(), "Позиция")


def sheet_context(db, sheet_id):
    return found(db.execute("""
        SELECT s.*,r.status,r.file_sha256 FROM rd_sheet s JOIN rd_revision r ON s.revision_id=r.id WHERE s.id=?
        """, (sheet_id,)).fetchone(), "Лист")


def counts(db, revision_id):
    return {r[0]: r[1] for r in db.execute("""
        SELECT severity,COUNT(*) FROM rd_issue WHERE revision_id=? AND resolved=0 GROUP BY severity""",
                                           (revision_id,))}


@router.post("/documents", status_code=202)
def upload(file: WorkerUpload, path: DBPath, compare: bool = False,
           purpose: Literal["audit", "import"] = "import"):
    return direct_upload(file, compare=compare, purpose=purpose)


@router.post("/uploads", status_code=201)
def begin_upload(payload: UploadRequest, path: DBPath, actor: Reviewer):
    return start_upload(actor.id, payload.filename, payload.size)


@router.put("/uploads/{token}")
def upload_chunk(token: str, offset: Annotated[int, Query(ge=0)], file: WorkerUpload, path: DBPath, actor: Reviewer,
                 compare: bool = False, purpose: Literal["audit", "import"] = "import"):
    return add_chunk(actor.id, token, offset, file, compare=compare, purpose=purpose)


@router.delete("/uploads/{token}", status_code=204)
def drop_upload(token: str, path: DBPath, actor: Reviewer):
    cancel_upload(actor.id, token)


@router.get("/documents")
def documents(path: DBPath, archived: bool = False, purpose: Literal["audit", "import"] | None = None):
    with rd.connection(path) as db:
        return [rd.revision_info(row) for row in db.execute("""
            SELECT r.id,r.filename,r.revision,r.status,r.reparse_of,d.cipher_norm,
                   a.revision_id IS NOT NULL AS archived
            FROM rd_revision r LEFT JOIN rd_document d ON d.id=r.document_id
            LEFT JOIN rd_archived_revision a ON a.revision_id=r.id
            WHERE (a.revision_id IS NOT NULL)=? AND (? IS NULL OR r.purpose=?)
            ORDER BY r.id DESC LIMIT 100""", (archived, purpose, purpose))]


@router.get("/concrete-volume-candidates")
def concrete_volume_candidates(path: DBPath):
    with rd.connection(path) as db:
        revisions = db.execute("""SELECT r.id,r.filename,r.revision,r.status,d.cipher_norm,
                                         a.revision_id IS NOT NULL AS archived
                                  FROM rd_revision r JOIN rd_document d ON d.id=r.document_id
                                  LEFT JOIN rd_archived_revision a ON a.revision_id=r.id
                                  WHERE r.status IN ('review','committed')
                                  ORDER BY r.id DESC""").fetchall()
        return [{**rd.revision_info(row), "positions": positions} for row in revisions
                if (positions := volume_candidates(revision_source(db, row["id"])))]


@router.get("/revisions/{revision_id}")
def get_revision(revision_id: int, path: DBPath):
    with rd.connection(path) as db:
        r = found(rd.revision(db, revision_id), "Ревизия")
        other = [rd.revision_info(row) for row in db.execute("""
            SELECT id,revision,filename,reparse_of FROM rd_revision WHERE document_id=? AND id<>? ORDER BY id DESC
            """, (r["document_id"], revision_id))]
        remaining = db.execute("SELECT count(*) FROM rd_sheet WHERE revision_id=? AND accepted=0", (revision_id,)).fetchone()[0]
        comparison = db.execute("SELECT status,report_json,failure FROM rd_comparison WHERE revision_id=?",
                                (revision_id,)).fetchone()
        if comparison and comparison["report_json"]:
            report = json.loads(comparison["report_json"])
            deleted_tables = rd.tables_with_deleted_items(db, revision_id)
            if deleted_tables:
                report["restore_candidates"] = [c for c in report.get("restore_candidates", [])
                                                if c["table_id"] not in deleted_tables]
                comparison = dict(comparison, report_json=rd.dumps(report))
        volume_rows = revision_source(db, revision_id) if r["status"] in ("review", "committed") else []
        analysis = json.loads(r["analysis_json"]) if r["analysis_json"] else None
        analysis_stale = False
        if analysis is not None:
            current_hash = rd_analysis.content_hash(rd_analysis.payload_from_db(db, revision_id))
            analysis_stale = current_hash != r["analysis_data_hash"]
        return {**dict(r), "analysis": analysis, "analysis_stale": analysis_stale,
                "issue_counts": counts(db, revision_id), "sheets_unaccepted": remaining, "related": other,
                "volume_candidates": volume_candidates(volume_rows), "volume_reconciliation": reconciliation(volume_rows),
                "comparison": {"status": comparison["status"], "failure": comparison["failure"],
                               "report": json.loads(comparison["report_json"] or "null")} if comparison else None}


@router.post("/revisions/{revision_id}/archive")
def archive_revision(revision_id: int, path: DBPath, actor: Reviewer):
    with rd.connection(path, write=True) as db:
        record = found(rd.revision(db, revision_id), "Ревизия")
        if record["status"] != "committed":
            raise HTTPException(409, "В архив можно убрать только опубликованную ревизию.")
        if db.execute("SELECT 1 FROM rd_comparison WHERE revision_id=? AND status IN ('queued','parsing')",
                      (revision_id,)).fetchone():
            raise HTTPException(409, "Дождитесь завершения сравнения.")
        if not record["archived"]:
            db.execute("INSERT INTO rd_archived_revision(revision_id,actor_id) VALUES(?,?)", (revision_id, actor.id))
            rd.audit(db, revision_id, actor.id, "archive_revision", revision_id, False, True)
        return {"archived": True}


@router.post("/revisions/{revision_id}/unarchive")
def unarchive_revision(revision_id: int, path: DBPath, actor: Reviewer):
    with rd.connection(path, write=True) as db:
        record = found(rd.revision(db, revision_id), "Ревизия")
        if record["archived"]:
            db.execute("DELETE FROM rd_archived_revision WHERE revision_id=?", (revision_id,))
            rd.audit(db, revision_id, actor.id, "unarchive_revision", revision_id, True, False)
        return {"archived": False}


@router.delete("/revisions/{revision_id}")
def delete_revision(revision_id: int, path: DBPath, actor: Reviewer):
    with rd.connection(path, write=True) as db:
        record = found(rd.revision(db, revision_id), "Ревизия")
        if record["status"] == "committed":
            raise HTTPException(409, "Опубликованную ревизию удалить нельзя.")
        if record["status"] not in ("review", "failed"):
            raise HTTPException(409, "Дождитесь завершения обработки ревизии.")
        if db.execute("SELECT 1 FROM rd_comparison WHERE revision_id=? AND status IN ('queued','parsing')",
                      (revision_id,)).fetchone():
            raise HTTPException(409, "Дождитесь завершения сравнения.")
        history = [dict(r) for r in db.execute("SELECT * FROM rd_audit WHERE revision_id=? ORDER BY id",
                                              (revision_id,))]
        db.execute("""INSERT INTO rd_deleted_revision
            (revision_id,filename,file_sha256,cipher_norm,revision,deleted_by,audit_json)
            VALUES(?,?,?,?,?,?,?)""", (revision_id, record["filename"], record["file_sha256"],
            record["cipher_norm"], record["revision"], actor.id, rd.dumps(history)))
        # Stale URLs must never target a later revision or its child records.
        db.executemany("""INSERT INTO rd_id_floor(table_name,last_id) VALUES (?,?)
            ON CONFLICT(table_name) DO UPDATE SET last_id=excluded.last_id""",
            ((table, rd.next_review_id(db, table) - 1) for table in rd.REVIEW_ID_TABLES))
        db.execute("DELETE FROM rd_audit WHERE revision_id=?", (revision_id,))
        db.execute("DELETE FROM rd_upload WHERE revision_id=?", (revision_id,))
        db.execute("DELETE FROM rd_revision WHERE id=?", (revision_id,))
        digest = record["file_sha256"]

    # Recheck under the writer lock, so a concurrent upload cannot lose its PDF.
    removed = True
    try:
        with rd.connection(path, write=True) as db:
            if not db.execute("SELECT 1 FROM rd_revision WHERE file_sha256=?", (digest,)).fetchone():
                pdf = rd.pdf_path(digest)
                for file in [pdf, *pdf.parent.glob(f"{digest}.*.webp")]:
                    file.unlink(missing_ok=True)
    except (OSError, sqlite3.Error):
        removed = False
        logging.getLogger(__name__).exception("Could not remove RD files for deleted revision")
    return {"deleted": True, "files_removed": removed}


@router.post("/revisions/{revision_id}/compare", status_code=202)
def compare_revision(revision_id: int, path: DBPath, actor: Reviewer):
    with rd.connection(path, write=True) as db:
        record = found(rd.revision(db, revision_id), "Ревизия")
        if record["archived"]:
            raise HTTPException(409, "Верните ревизию из архива перед сравнением.")
        if record["status"] not in ("review", "committed"):
            raise HTTPException(409, "Сравнение доступно для ревизии на проверке или опубликованной ревизии.")
        queue_comparison(db, revision_id)
    return {"revision_id": revision_id}


@router.post("/revisions/{revision_id}/reparse-draft", status_code=202)
def reparse_draft(revision_id: int, path: DBPath, actor: Reviewer):
    with rd.connection(path, write=True) as db:
        source = found(rd.revision(db, revision_id), "Ревизия")
        if source["archived"] or source["status"] not in ("review", "committed"):
            raise HTTPException(409, "Выберите ревизию на проверке или опубликованную ревизию вне архива.")
        if source["reparse_of"] is not None and source["status"] == "review":
            raise HTTPException(409, "Завершите проверку текущего черновика.")
        draft = db.execute("""SELECT id,status FROM rd_revision
            WHERE reparse_of=? AND status<>'committed'""", (revision_id,)).fetchone()
        if draft:
            if draft["status"] == "failed":
                db.execute("UPDATE rd_revision SET status='queued',failure=NULL WHERE id=?", (draft["id"],))
            return {"revision_id": draft["id"]}
        draft_id = rd.next_review_id(db, "rd_revision")
        db.execute("""INSERT INTO rd_revision(id,document_id,revision,filename,file_sha256,reparse_of)
            VALUES(?,?,?,?,?,?)""",
            (draft_id, source["document_id"], source["revision"], source["filename"],
             source["file_sha256"], revision_id))
        rd.audit(db, draft_id, actor.id, "create_reparse_draft", draft_id, after={"source_revision_id": revision_id})
        return {"revision_id": draft_id}


@router.post("/revisions/{revision_id}/volume-draft", status_code=201)
def volume_draft(revision_id: int, path: DBPath, actor: Reviewer):
    """Create a review copy with saved edits; the published revision stays intact."""
    with rd.connection(path, write=True) as db:
        source = found(rd.revision(db, revision_id), "Ревизия")
        if source["archived"] or source["status"] != "committed":
            raise HTTPException(409, "Выберите опубликованную ревизию вне архива.")
        existing = db.execute("SELECT id FROM rd_revision WHERE reparse_of=? AND status<>'committed'", (revision_id,)).fetchone()
        if existing:
            raise HTTPException(409, "Для этой ревизии уже открыт черновик. Завершите его проверку.")
        candidates = {row["id"] for row in volume_candidates(revision_source(db, revision_id))}
        draft = rd.next_review_id(db, "rd_revision")
        db.execute("""INSERT INTO rd_revision(id,document_id,revision,issued_date,filename,file_sha256,reparse_of,
                     pages,pages_done,status,parsed_at) VALUES(?,?,?,?,?,?,?,?,?,'review',CURRENT_TIMESTAMP)""",
                   (draft, source["document_id"], source["revision"], source["issued_date"], source["filename"],
                    source["file_sha256"], revision_id, source["pages"], source["pages_done"]))
        for sheet in rd.sheets(db, revision_id):
            sid = rd.next_review_id(db, "rd_sheet")
            db.execute("""INSERT INTO rd_sheet(id,revision_id,sheet_no,page_index,width_pt,height_pt,title,format_label,stamp_json,notes_json)
                          VALUES(?,?,?,?,?,?,?,?,?,?)""", (sid, draft, sheet["sheet_no"], sheet["page_index"],
                       sheet["width_pt"], sheet["height_pt"], sheet["title"], sheet["format_label"], sheet["stamp_json"], sheet["notes_json"]))
            images = {}
            for image in db.execute("SELECT * FROM rd_sketch_image WHERE sheet_id=?", (sheet["id"],)).fetchall():
                new_id = db.execute("INSERT INTO rd_sketch_image(sheet_id,bbox,webp) VALUES(?,?,?)",
                                    (sid, image["bbox"], image["webp"])).lastrowid
                images[image["id"]] = new_id
            for table in rd.sheet_tables(db, sheet["id"]):
                tid = db.execute("INSERT INTO rd_table(id,sheet_id,kind,title_raw,title_elevation,bbox,ord) VALUES(?,?,?,?,?,?,?)",
                                 (rd.next_review_id(db, "rd_table"), sid, table["kind"], table["title_raw"],
                                  table["title_elevation"], rd.dumps(table["bbox"]), table["ord"])).lastrowid
                for index, row in enumerate(table["rows"], 1):
                    item = SpecRow.model_validate(row)
                    if row["id"] in candidates:
                        item.volume_needs_basis = True
                        item.uncertain = True
                    rd.save_item(db, tid, index, item)
                for row in db.execute("SELECT * FROM rd_vrs WHERE table_id=?", (table["id"],)).fetchall():
                    db.execute("INSERT INTO rd_vrs(id,sheet_id,table_id,scope,element_mark,diameter_mm,payload_json) VALUES(?,?,?,?,?,?,?)",
                               (rd.next_review_id(db, "rd_vrs"), sid, tid, row["scope"], row["element_mark"], row["diameter_mm"], row["payload_json"]))
                for row in db.execute("SELECT * FROM rd_detail WHERE table_id=?", (table["id"],)).fetchall():
                    did = db.execute("INSERT INTO rd_detail(id,sheet_id,table_id,pos,variant_idx,payload_json) VALUES(?,?,?,?,?,?)",
                                     (rd.next_review_id(db, "rd_detail"), sid, tid, row["pos"], row["variant_idx"], row["payload_json"])).lastrowid
                    link = db.execute("SELECT image_id FROM rd_detail_image WHERE detail_id=?", (row["id"],)).fetchone()
                    if link:
                        db.execute("INSERT INTO rd_detail_image(detail_id,image_id) VALUES(?,?)", (did, images[link["image_id"]]))
            for row in db.execute("SELECT pos,payload_json FROM rd_placement WHERE sheet_id=?", (sheet["id"],)).fetchall():
                db.execute("INSERT INTO rd_placement(sheet_id,pos,payload_json) VALUES(?,?,?)", (sid, row["pos"], row["payload_json"]))
        for row in db.execute("SELECT * FROM rd_issue WHERE revision_id=?", (revision_id,)).fetchall():
            db.execute("""INSERT INTO rd_issue(id,revision_id,sheet_no,pos,code,severity,message,payload_json,resolved,generated,resolution_note)
                          VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (rd.next_review_id(db, "rd_issue"), draft, row["sheet_no"], row["pos"],
                       row["code"], row["severity"], row["message"], row["payload_json"], row["resolved"], row["generated"], row["resolution_note"]))
        db.execute("INSERT INTO rd_link(revision_id,target_cipher_norm,kind) SELECT ?,target_cipher_norm,kind FROM rd_link WHERE revision_id=?", (draft, revision_id))
        rd.audit(db, draft, actor.id, "create_volume_draft", draft, after={"source_revision_id": revision_id})
        return {"revision_id": draft}


@router.post("/revisions/{revision_id}/reparse", status_code=202)
def reparse_revision(revision_id: int, path: DBPath, actor: Reviewer):
    with rd.connection(path, write=True) as db:
        r = found(rd.revision(db, revision_id), "Ревизия")
        if r["status"] not in ("review", "failed"):
            raise HTTPException(409, "Изменения разрешены только во время проверки.")
        if db.execute("SELECT 1 FROM rd_comparison WHERE revision_id=? AND status IN ('queued','parsing')",
                      (revision_id,)).fetchone():
            raise HTTPException(409, "Дождитесь завершения сравнения.")
        changed = db.execute("""
            SELECT 1 FROM rd_audit WHERE revision_id=? AND action<>'request_reparse'
            UNION ALL SELECT 1 FROM rd_sheet WHERE revision_id=? AND accepted=1
            UNION ALL SELECT 1 FROM rd_issue WHERE revision_id=? AND resolved=1
            UNION ALL SELECT 1 FROM rd_item i JOIN rd_table t ON t.id=i.table_id
                JOIN rd_sheet s ON s.id=t.sheet_id
                WHERE s.revision_id=? AND (i.verified=1 OR i.source NOT IN ('rule','ocr','llm'))
            UNION ALL SELECT 1 FROM rd_vrs v JOIN rd_sheet s ON s.id=v.sheet_id
                WHERE s.revision_id=? AND json_extract(v.payload_json,'$.prov.source')='manual'
            UNION ALL SELECT 1 FROM rd_detail d JOIN rd_sheet s ON s.id=d.sheet_id
                WHERE s.revision_id=? AND json_extract(d.payload_json,'$.prov.source')='manual'
            LIMIT 1
            """, (revision_id,) * 6).fetchone()
        if changed:
            raise HTTPException(409, "Повторный разбор недоступен: в ревизии есть правки или подтверждения.")
        db.execute("INSERT INTO rd_reparse_job(revision_id,actor_id) VALUES (?,?)", (revision_id, actor.id))
        db.execute("UPDATE rd_revision SET status='queued',pages_done=0,failure=NULL WHERE id=?", (revision_id,))
        rd.audit(db, revision_id, actor.id, "request_reparse", revision_id)
    return {"revision_id": revision_id, "status": "queued"}


@router.post("/revisions/{revision_id}/analyze")
def analyze_revision(revision_id: int, path: DBPath, retry_fallback: bool = False):
    """Пересчитывает заключение только при изменении данных (или отсутствии результата)."""
    with rd.connection(path, write=True) as db:
        r = found(rd.revision(db, revision_id), "Ревизия")
        review(r)
        prior = json.loads(r["analysis_json"]) if r["analysis_json"] else None
        current_hash = rd_analysis.content_hash(rd_analysis.payload_from_db(db, revision_id))
        if prior and r["analysis_data_hash"] == current_hash and not (retry_fallback and not prior.get("llm_used")):
            return {"cached": True, "analysis": prior}
        rd.revalidate(db, revision_id)
        llm_prior = None
        if prior and prior.get("llm_used"):
            llm_prior = {
                "summary_text": prior.get("summary_text"),
                "remarks": prior.get("remarks") or [],
                "recommendations": prior.get("recommendations") or [],
            }
        data = rd_analysis.build_for_revision(
            db, revision_id, r["file_sha256"], llm_analysis=llm_prior,
            mode="ai+program" if llm_prior else "program")
        db.execute("UPDATE rd_revision SET analysis_json=?,analysis_data_hash=? WHERE id=?",
                   (rd.dumps(data), data["data_hash"], revision_id))
        return {"cached": False, "analysis": data}


_NET_PLAN_JOBS: dict[str, dict] = {}
_NET_PLAN_LOCK = threading.Lock()


@router.get("/revisions/{revision_id}/network-plan")
def revision_network_plan(revision_id: int, path: DBPath, retry: bool = False):
    """План наружных сетей PDF (колодцы, маркировка, расстояния между точками, объёмы).

    Первый разбор профилей занимает ~18–25 с, а фронтенд обрывает запрос через 15 с,
    поэтому расчёт выполняется в фоновом потоке с кэшем на диске, а фронт опрашивает статус.
    Доступен на этапе проверки PDF (до публикации ревизии), а не только при переносе работ.
    """
    from ..services import rd_album_import as rai
    with rd.connection(path) as db:
        rec = found(rd.revision(db, revision_id), "Ревизия")
    sha = rec.get("file_sha256")
    if not sha:
        return {"status": "ready", "plan": None}
    cache_file = rd.root() / "network_cache" / f"{sha}.json"
    try:
        if cache_file.exists():
            payload = json.loads(cache_file.read_text(encoding="utf-8"))
            if (payload.get("version") == rai._NETWORK_CACHE_VERSION
                    and payload.get("sha256") == sha):
                # Повторный запрос по кнопке «Перечитать» для ранее пустого/сбойного кэша.
                if retry and payload.get("plan") is None:
                    cache_file.unlink(missing_ok=True)
                else:
                    with _NET_PLAN_LOCK:
                        _NET_PLAN_JOBS.pop(sha, None)
                    return {"status": "ready", "plan": payload.get("plan")}
    except Exception:
        logging.getLogger(__name__).warning("Ошибка чтения кэша сетей %s", cache_file)

    with _NET_PLAN_LOCK:
        job = _NET_PLAN_JOBS.get(sha)
        if job and job.get("status") == "error" and retry:
            _NET_PLAN_JOBS.pop(sha, None)
            job = None
        if job and job.get("status") == "error":
            return {"status": "error", "detail": job.get("detail") or "Ошибка разбора наружных сетей"}
        if not job:
            _NET_PLAN_JOBS[sha] = {"status": "building"}

            def _build():
                try:
                    rai.network_plan_for_record({"file_sha256": sha})
                except Exception as exc:
                    logging.getLogger(__name__).warning("Сбой фонового разбора сетей %s: %s", sha, exc)
                    with _NET_PLAN_LOCK:
                        _NET_PLAN_JOBS[sha] = {"status": "error", "detail": str(exc)}
                    return
                with _NET_PLAN_LOCK:
                    if _NET_PLAN_JOBS.get(sha, {}).get("status") != "error":
                        _NET_PLAN_JOBS.pop(sha, None)

            threading.Thread(target=_build, name=f"net-plan-{sha[:10]}", daemon=True).start()
    return {"status": "building", "plan": None}


@router.get("/revisions/{revision_id}/sheets")
def get_sheets(revision_id: int, path: DBPath):
    with rd.connection(path) as db:
        found(rd.revision(db, revision_id), "Ревизия")
        return [rd.unpack_sheet(s) for s in rd.sheets(db, revision_id)]


@router.get("/revisions/{revision_id}/diff")
def revision_diff(revision_id: int, base_id: int, path: DBPath):
    with rd.connection(path) as db:
        current = found(rd.revision(db, revision_id), "Ревизия")
        base = found(rd.revision(db, base_id), "Ревизия")
        if current["document_id"] is None or current["document_id"] != base["document_id"]:
            raise HTTPException(422, "Сравнивать можно ревизии одного комплекта.")
        return rd.diff(db, revision_id, base_id)


@router.get("/sheets/{sheet_id}/items")
def sheet_items(sheet_id: int, path: DBPath):
    with rd.connection(path) as db:
        sheet_context(db, sheet_id)
        tables = rd.sheet_tables(db, sheet_id)
        placements = [json.loads(row[0]) for row in db.execute(
            "SELECT payload_json FROM rd_placement WHERE sheet_id=? ORDER BY id", (sheet_id,))]
        return {"tables": tables, "placements": placements}


@router.get("/sheets/{sheet_id}/render")
def render(sheet_id: int, path: DBPath, dpi: Annotated[int, Query(ge=150, le=150)] = 150):
    with rd.connection(path) as db:
        s = sheet_context(db, sheet_id)
    image = rd.preview_path(s["file_sha256"], s["page_index"])
    if not image.is_file():
        raise HTTPException(404, "Изображение страницы ещё не готово.")
    return FileResponse(image, media_type="image/webp", headers={"Cache-Control": "private, no-store"})


@router.get("/details/{detail_id}/image")
def detail_image(detail_id: int, path: DBPath):
    with rd.connection(path) as db:
        row = found(db.execute("""SELECT s.webp FROM rd_detail_image d
                                  JOIN rd_sketch_image s ON s.id=d.image_id WHERE d.detail_id=?""",
                               (detail_id,)).fetchone(), "Эскиз")
    return Response(row["webp"], media_type="image/webp", headers={"Cache-Control": "private, no-store"})


EDITABLE = set(SpecRow.model_fields) - {"prov", "verified", "steel_class_raw", "volume_unit_m3", "volume_total_m3", "volume_needs_basis"}


def edited(data, changes, prov):
    if not changes or changes.keys() - EDITABLE:
        raise HTTPException(422, "Укажите допустимые поля для исправления позиции.")
    try:
        merged = dict(data, **changes)
        if "steel_class" in changes:
            steel = changes["steel_class"]
            merged["steel_class_raw"] = steel
            if isinstance(steel, str):
                merged["steel_class"] = canon_class(steel)
        item = SpecRow.model_validate(dict(merged, prov=prov, verified=True))
        if item.volume_basis:
            item.volume_basis_reason = (item.volume_basis_reason or "").strip() or "Указано проверяющим"
            if item.volume_m3 is None or not item.volume_m3.is_finite() or not 0 < item.volume_m3 <= 1_000_000_000:
                raise HTTPException(422, "Укажите положительный исходный объём.")
            if item.volume_basis == "per_unit":
                if item.qty is None or not item.qty.is_finite() or not 0 < item.qty <= 1_000_000_000 or item.qty != item.qty.to_integral_value() or (item.unit or '').strip().rstrip('.').lower() != 'шт':
                    raise HTTPException(422, "Для объёма на изделие укажите целое количество в штуках.")
                item.volume_unit_m3 = item.volume_m3
                item.volume_total_m3 = item.qty * item.volume_m3
            else:
                item.volume_unit_m3 = None
                item.volume_total_m3 = item.volume_m3
            if item.volume_total_m3 > 1_000_000_000:
                raise HTTPException(422, "Общий объём превышает допустимое значение.")
            item.volume_basis_reason = item.volume_basis_reason.strip()
            item.volume_needs_basis = False
            item.uncertain = False
        else:
            item.volume_unit_m3 = item.volume_total_m3 = None
            item.volume_basis_reason = None
            if data.get("volume_basis") and "volume_basis" in changes:
                item.volume_needs_basis = True
                item.uncertain = True
        return item
    except ValidationError as exc:
        raise HTTPException(422, exc.errors(include_context=False, include_input=False)) from exc


@router.patch("/items/{item_id}")
def update_item(item_id: int, changes: Annotated[dict, Body()], path: DBPath, actor: Reviewer):
    with rd.connection(path, write=True) as db:
        row = item_context(db, item_id)
        review(row)
        data = rd.unpack_item(row, row["kind"])
        if row["kind"] == "spec_concrete" and not changes.get("volume_basis") and not data.get("volume_basis"):
            if changes.get("volume_m3", data.get("volume_m3")) is not None:
                changes = {**changes, "volume_basis": "per_unit"}
        prov = dict(data["prov"], source=Source.manual)
        item = edited(data, changes, prov)
        if item.volume_basis and row["kind"] != "spec_concrete":
            raise HTTPException(422, "Расчёт объёма доступен только для спецификации бетона.")
        rd.save_item(db, row["table_id"], row["row_no"], item, item_id)
        db.execute("UPDATE rd_sheet SET accepted=0 WHERE id=?", (row["sheet_id"],))
        rd.audit(db, row["revision_id"], actor.id, "edit_item", item_id, data, item.model_dump(mode="json"))
        rd.revalidate(db, row["revision_id"])
        return {"id": item_id, **item.model_dump(mode="json")}


def finish_row_deletion(db, sheet_id, revision_id, table_id, actor, action, row_id, before):
    db.execute("UPDATE rd_sheet SET accepted=0 WHERE id=?", (sheet_id,))
    rd.audit(db, revision_id, actor.id, action, row_id, dict(before, table_id=table_id))
    rd.revalidate(db, revision_id)


@router.delete("/items/{item_id}", status_code=204)
def delete_item(item_id: int, path: DBPath, actor: Reviewer):
    with rd.connection(path, write=True) as db:
        row = item_context(db, item_id)
        review(row)
        before = rd.unpack_item(row, row["kind"])
        if not before["parent_pos"] and db.execute("""
            SELECT 1 FROM rd_item i JOIN rd_table t ON t.id=i.table_id
            WHERE t.sheet_id=? AND i.id<>? AND json_extract(i.payload_json, '$.parent_pos')=?
              AND (i.element_mark IS NULL OR ? IS NULL OR i.element_mark=?)
            LIMIT 1
        """, (row["sheet_id"], item_id, row["pos"], row["element_mark"], row["element_mark"])).fetchone():
            raise HTTPException(409, "Сначала удалите или измените привязку зависимых деталей.")
        db.execute("DELETE FROM rd_item WHERE id=?", (item_id,))
        finish_row_deletion(db, row["sheet_id"], row["revision_id"], row["table_id"],
                            actor, "delete_item", item_id, before)


@router.post("/tables/{table_id}/restore-rebar")
def restore_rebar(table_id: int, path: DBPath, actor: Reviewer):
    with rd.connection(path, write=True) as db:
        table = found(db.execute("SELECT * FROM rd_table WHERE id=?", (table_id,)).fetchone(), "Таблица")
        sheet = sheet_context(db, table["sheet_id"])
        review(sheet)
        comp = db.execute("SELECT status,report_json FROM rd_comparison WHERE revision_id=?",
                          (sheet["revision_id"],)).fetchone()
        if not comp or comp["status"] != "ready":
            raise HTTPException(409, "Загрузите PDF заново и дождитесь результата сравнения.")
        report = json.loads(comp["report_json"] or "{}")
        matches = [c for c in report.get("restore_candidates", []) if c["table_id"] == table_id]
        if (len(matches) != 1 or table["kind"] != "spec_rebar"
                or table_id in rd.tables_with_deleted_items(db, sheet["revision_id"])
                or matches[0]["sheet_id"] != sheet["id"]
                or matches[0]["sheet_no"] != sheet["sheet_no"]
                or matches[0]["title"] != table["title_raw"]
                or matches[0]["bbox"] != json.loads(table["bbox"] or "null")
                or db.execute("SELECT 1 FROM rd_item WHERE table_id=? LIMIT 1", (table_id,)).fetchone()):
            raise HTTPException(409, "Таблица изменилась. Загрузите PDF заново и проверьте результат.")
        rows = [SpecRow.model_validate(data) for data in matches[0]["rows"]]
        if not rows or any(r.prov.page != sheet["page_index"] or r.verified for r in rows):
            raise HTTPException(409, "Результат сравнения недействителен. Загрузите PDF заново.")
        for index, row in enumerate(rows, 1):
            rd.save_item(db, table_id, index, row)
        db.execute("UPDATE rd_sheet SET accepted=0 WHERE id=?", (sheet["id"],))
        rd.audit(db, sheet["revision_id"], actor.id, "restore_rebar", table_id,
                 after={"count": len(rows), "previously_accepted": bool(sheet["accepted"])})
        # Retain acknowledged findings even if recalculation no longer produces them.
        resolved = db.execute("SELECT * FROM rd_issue WHERE revision_id=? AND resolved=1 AND generated=1",
                              (sheet["revision_id"],)).fetchall()
        rd.revalidate(db, sheet["revision_id"])
        for old in resolved:
            if not db.execute("SELECT 1 FROM rd_issue WHERE id=?", (old["id"],)).fetchone():
                db.execute("""INSERT INTO rd_issue
                    (id,revision_id,sheet_no,pos,code,severity,message,payload_json,resolved,generated,resolution_note)
                    VALUES(?,?,?,?,?,?,?,?,1,0,?)""",
                    (old["id"], old["revision_id"], old["sheet_no"], old["pos"], old["code"], old["severity"],
                     old["message"], old["payload_json"], old["resolution_note"]))
        report["restore_candidates"] = [c for c in report["restore_candidates"] if c["table_id"] != table_id]
        db.execute("UPDATE rd_comparison SET report_json=? WHERE revision_id=?",
                   (rd.dumps(report), sheet["revision_id"]))
        return {"count": len(rows)}


@router.post("/tables/{table_id}/items", status_code=201)
def add_item(table_id: int, changes: Annotated[dict, Body()], path: DBPath, actor: Reviewer):
    with rd.connection(path, write=True) as db:
        table = found(db.execute("SELECT * FROM rd_table WHERE id=?", (table_id,)).fetchone(), "Таблица")
        if not table["kind"].startswith("spec_") and table["kind"] != "work_quantities":
            raise HTTPException(422, "Ручная позиция добавляется в спецификацию.")
        sheet = sheet_context(db, table["sheet_id"])
        review(sheet)
        pos = Provenance(page=sheet["page_index"], bbox=json.loads(table["bbox"]), source=Source.manual)
        item = edited({}, changes, pos)
        if item.volume_basis and table["kind"] != "spec_concrete":
            raise HTTPException(422, "Расчёт объёма доступен только для спецификации бетона.")
        if table["kind"] == "spec_concrete" and not item.volume_basis and item.volume_m3 is not None and item.qty is not None and item.qty > 1:
            item.volume_needs_basis = True
            item.uncertain = True
        index = db.execute("SELECT COALESCE(MAX(row_no),0)+1 FROM rd_item WHERE table_id=?", (table_id,)).fetchone()[0]
        item_id = rd.save_item(db, table_id, index, item)
        db.execute("UPDATE rd_sheet SET accepted=0 WHERE id=?", (sheet["id"],))
        rd.audit(db, sheet["revision_id"], actor.id, "add_item", item_id, after=item.model_dump(mode="json"))
        rd.revalidate(db, sheet["revision_id"])
        return {"id": item_id, **item.model_dump(mode="json")}

class VrsEdit(BaseModel):
    element_mark: str = Field(min_length=1)
    steel_class: str = Field(min_length=1)
    diameter_mm: int | None = Field(default=None, gt=0)
    mass_kg: Annotated[Decimal, Field(ge=0)]
    subtotal_label: Literal["Итого", "Всего"] | None = None


class DetailEdit(BaseModel):
    pos: str = Field(min_length=1)
    variant_idx: int = Field(ge=0)
    params: dict[str, str]
    variable: bool = False


def table_context(db, table_id):
    table = found(db.execute("SELECT * FROM rd_table WHERE id=?", (table_id,)).fetchone(), "Таблица")
    sheet = sheet_context(db, table["sheet_id"])
    review(sheet)
    return table, sheet


def refresh_vrs_totals(db, table_id):
    rows = [(i, VrsRow.model_validate_json(data)) for i, data in db.execute(
        "SELECT id,payload_json FROM rd_vrs WHERE table_id=?", (table_id,))]
    totals = {r.element_mark: r.mass_kg for _, r in rows if r.subtotal_label == "Всего"}
    for i, r in rows:
        r.declared_total = totals.get(r.element_mark)
        db.execute("UPDATE rd_vrs SET payload_json=? WHERE id=?", (r.model_dump_json(), i))
    return totals


def update_schedule_row(db, table_id, row_id, payload, actor):
    table, sheet = table_context(db, table_id)
    is_vrs = isinstance(payload, VrsEdit)
    if (is_vrs and table["kind"] not in ("vrs", "vrs_opening")
            or not is_vrs and table["kind"] != "details"):
        raise HTTPException(422, "Тип строки не соответствует таблице.")
    store = "rd_vrs" if is_vrs else "rd_detail"
    previous = None
    if row_id is not None:
        previous = json.loads(found(db.execute(
            f"SELECT payload_json FROM {store} WHERE id=? AND table_id=?", (row_id, table_id),
        ).fetchone(), "Строка")[0])
    prov = Provenance(**dict(previous["prov"], source=Source.manual)) if previous else Provenance(
        page=sheet["page_index"], bbox=json.loads(table["bbox"]), source=Source.manual)
    values = payload.model_dump()
    if is_vrs:
        if not canon_mark(payload.element_mark) or not canon_class(payload.steel_class):
            raise HTTPException(422, "Укажите марку и класс стали.")
        if bool(payload.diameter_mm) == bool(payload.subtotal_label):
            raise HTTPException(422, "Укажите диаметр либо тип итога.")
        values.update(element_mark=canon_mark(payload.element_mark), steel_class=canon_class(payload.steel_class))
        row = VrsRow(**values, prov=prov, steel_class_raw=payload.steel_class, is_subtotal=bool(payload.subtotal_label),
                     scope="opening" if table["kind"] == "vrs_opening" else "main")
        cols = ("scope", "element_mark", "diameter_mm")
    else:
        values["pos"] = canon_mark(payload.pos)
        if not values["pos"]:
            raise HTTPException(422, "Укажите марку детали.")
        row = DetailSketch(**values, prov=prov, sketch_bbox=previous.get("sketch_bbox") if previous else None)
        cols = ("pos", "variant_idx")
    parameters = tuple(getattr(row, name) for name in cols) + (row.model_dump_json(),)
    fields = (*cols, "payload_json")
    if row_id is None:
        placeholders = ",".join("?" for _ in range(len(fields) + 3))
        row_id = db.execute(
            f"INSERT INTO {store}(id,sheet_id,table_id,{','.join(fields)}) VALUES({placeholders})",
            (rd.next_review_id(db, store), sheet["id"], table_id, *parameters),
        ).lastrowid
    else:
        assignments = ",".join(f"{name}=?" for name in fields)
        db.execute(f"UPDATE {store} SET {assignments} WHERE id=? AND table_id=?", (*parameters, row_id, table_id))
    if is_vrs:
        row.declared_total = refresh_vrs_totals(db, table_id).get(row.element_mark)
    db.execute("UPDATE rd_sheet SET accepted=0 WHERE id=?", (sheet["id"],))
    rd.audit(db, sheet["revision_id"], actor.id, "edit_vrs" if is_vrs else "edit_detail",
             row_id, previous, row.model_dump(mode="json"))
    rd.revalidate(db, sheet["revision_id"])
    return {"id": row_id, **row.model_dump(mode="json")}


@router.post("/tables/{table_id}/vrs", status_code=201)
def add_vrs(table_id: int, payload: VrsEdit, path: DBPath, actor: Reviewer):
    with rd.connection(path, write=True) as db:
        return update_schedule_row(db, table_id, None, payload, actor)


@router.patch("/tables/{table_id}/vrs/{row_id}")
def edit_vrs(table_id: int, row_id: int, payload: VrsEdit, path: DBPath, actor: Reviewer):
    with rd.connection(path, write=True) as db:
        return update_schedule_row(db, table_id, row_id, payload, actor)


@router.post("/tables/{table_id}/details", status_code=201)
def add_detail(table_id: int, payload: DetailEdit, path: DBPath, actor: Reviewer):
    with rd.connection(path, write=True) as db:
        return update_schedule_row(db, table_id, None, payload, actor)


@router.patch("/tables/{table_id}/details/{row_id}")
def edit_detail(table_id: int, row_id: int, payload: DetailEdit, path: DBPath, actor: Reviewer):
    with rd.connection(path, write=True) as db:
        return update_schedule_row(db, table_id, row_id, payload, actor)


@router.delete("/tables/{table_id}/{schedule}/{row_id}", status_code=204)
def delete_schedule_row(table_id: int, schedule: Literal["vrs", "details"], row_id: int, path: DBPath, actor: Reviewer):
    with rd.connection(path, write=True) as db:
        table, sheet = table_context(db, table_id)
        is_vrs = schedule == "vrs"
        if table["kind"] not in (("vrs", "vrs_opening") if is_vrs else ("details",)):
            raise HTTPException(422, "Тип строки не соответствует таблице.")
        store = "rd_vrs" if is_vrs else "rd_detail"
        before = json.loads(found(db.execute(
            f"SELECT payload_json FROM {store} WHERE id=? AND table_id=?", (row_id, table_id),
        ).fetchone(), "Строка")[0])
        db.execute(f"DELETE FROM {store} WHERE id=? AND table_id=?", (row_id, table_id))
        if is_vrs:
            refresh_vrs_totals(db, table_id)
        finish_row_deletion(db, sheet["id"], sheet["revision_id"], table_id, actor,
                            "delete_vrs" if is_vrs else "delete_detail", row_id, before)


@router.post("/items/{item_id}/verify")
def verify_item(item_id: int, path: DBPath, actor: Reviewer):
    with rd.connection(path, write=True) as db:
        row = item_context(db, item_id)
        review(row)
        if not row["verified"]:
            item = SpecRow.model_validate_json(row["payload_json"])
            item.verified = True
            rd.save_item(db, row["table_id"], row["row_no"], item, item_id)
            rd.audit(db, row["revision_id"], actor.id, "verify_item", item_id, False, True)
        return {"verified": True}


@router.post("/sheets/{sheet_id}/verify-items")
def verify_sheet_items(sheet_id: int, path: DBPath, actor: Reviewer):
    """Batch-confirm all pending positions on a sheet (e.g. AI/OCR rows verified by reviewer)."""
    with rd.connection(path, write=True) as db:
        sheet = sheet_context(db, sheet_id)
        review(sheet)
        verified = 0
        for row in db.execute("""SELECT i.* FROM rd_item i JOIN rd_table t ON i.table_id=t.id
                                 WHERE t.sheet_id=? AND i.verified=0""", (sheet_id,)).fetchall():
            item = SpecRow.model_validate_json(row["payload_json"])
            item.verified = True
            rd.save_item(db, row["table_id"], row["row_no"], item, row["id"])
            verified += 1
        if verified:
            rd.audit(db, sheet["revision_id"], actor.id, "verify_sheet_items", sheet_id, 0, verified)
        return {"verified": verified}


@router.post("/sheets/{sheet_id}/accept")
def accept_sheet(sheet_id: int, request: Request, path: DBPath, actor: Reviewer, catalog: Annotated[Session, Depends(get_db)]):
    with rd.connection(path, write=True) as db:
        s = sheet_context(db, sheet_id)
        review(s)
        pending = {row[0] for row in db.execute("""SELECT DISTINCT i.source FROM rd_item i JOIN rd_table t ON t.id=i.table_id
                                               WHERE t.sheet_id=? AND i.verified=0 AND i.source IN ('ocr','llm')""",
                                             (sheet_id,))}
        if pending:
            label = "OCR и ИИ" if len(pending) > 1 else "OCR" if "ocr" in pending else "ИИ"
            raise HTTPException(409, f"Сверьте и примите каждую строку {label} перед принятием листа.")
        for row in db.execute("""SELECT i.* FROM rd_item i JOIN rd_table t ON i.table_id=t.id
                                 WHERE t.sheet_id=? AND i.verified=0""", (sheet_id,)).fetchall():
            item = SpecRow.model_validate_json(row["payload_json"])
            item.verified = True
            rd.save_item(db, row["table_id"], row["row_no"], item, row["id"])
        lock_catalog(catalog)
        created = add_accepted_sheet_materials(catalog, rd.sheet_tables(db, sheet_id), s["sheet_no"])
        db.execute("UPDATE rd_sheet SET accepted=1 WHERE id=?", (sheet_id,))
        rd.audit(db, s["revision_id"], actor.id, "accept_sheet", sheet_id, bool(s["accepted"]), True)
        if created:
            rd.audit(db, s["revision_id"], actor.id, "add_sheet_materials", sheet_id, after=created)
            write_audit(catalog, action="rd_sheet_materials_create", user=actor, request=request,
                        entity="rd_sheet", entity_id=sheet_id,
                        detail={"revision_id": s["revision_id"], "material_ids": created}, commit=False)
        catalog.commit()
        return {"accepted": True, "materials_added": len(created)}


@router.get("/issues")
def get_issues(revision_id: int, path: DBPath, severity: Severity | None = None):
    with rd.connection(path) as db:
        found(rd.revision(db, revision_id), "Ревизия")
        return rd.issues(db, revision_id, severity)


@router.post("/issues/{issue_id}/resolve")
def resolve_issue(issue_id: int, resolution: Resolution, path: DBPath, actor: Reviewer):
    note = resolution.note.strip()
    if not note:
        raise HTTPException(422, "Укажите обоснование.")
    with rd.connection(path, write=True) as db:
        row = found(db.execute("""SELECT i.*,r.status FROM rd_issue i JOIN rd_revision r ON i.revision_id=r.id
                                WHERE i.id=?""", (issue_id,)).fetchone(), "Замечание")
        review(row)
        data = json.loads(row["payload_json"])
        if row["code"] == "E114" and data.get("kind"):
            tables = db.execute("SELECT id FROM rd_sheet WHERE revision_id=? AND sheet_no=?",
                                (row["revision_id"], row["sheet_no"]))
            regional = [t for s in tables for t in rd.sheet_tables(db, s[0])
                        if t["kind"] == data["kind"] and t["bbox"] == data["bbox"]]
            if not any(t["rows"] or t["vrs"] or t["details"] for t in regional):
                raise HTTPException(409, "Добавьте проверенные строки таблицы перед закрытием ошибки.")
        db.execute("UPDATE rd_issue SET resolved=1,resolution_note=? WHERE id=?", (note, issue_id))
        rd.audit(db, row["revision_id"], actor.id, "resolve_issue", issue_id, row["resolution_note"], note)
        return {"resolved": True}


@router.post("/revisions/{revision_id}/commit")
def commit_revision(revision_id: int, path: DBPath, actor: Reviewer):
    with rd.connection(path, write=True) as db:
        row = found(rd.revision(db, revision_id), "Ревизия")
        if row["status"] == "committed":
            return {"status": "committed"}
        review(row)
        if db.execute("SELECT 1 FROM rd_sheet WHERE revision_id=? AND accepted=0", (revision_id,)).fetchone():
            raise HTTPException(409, "Примите каждый лист перед публикацией.")
        db.execute("INSERT INTO rd_published_revision(revision_id,actor_id) VALUES(?,?)", (revision_id, actor.id))
        db.execute("UPDATE rd_revision SET status='committed',committed_at=CURRENT_TIMESTAMP WHERE id=?", (revision_id,))
        rd.audit(db, revision_id, actor.id, "commit_revision", revision_id, "review", "committed")
        return {"status": "committed"}


@router.get("/revisions/{revision_id}/export.xlsx")
def export(revision_id: int, path: DBPath, order_only: bool = False):
    with rd.connection(path) as db:
        row = found(rd.revision(db, revision_id), "Ревизия")
        if row["status"] not in ("review", "committed") or order_only and (row["status"] != "committed" or row["archived"]):
            raise HTTPException(409, "Выгрузка пока недоступна.")
        # Take a single consistent snapshot across sheets, items and issues.
        db.execute("BEGIN")
        if order_only and counts(db, revision_id).get("error"):
            raise HTTPException(409, "Закройте ошибки в комментариях альбома перед выгрузкой для заказа.")
        data = workbook(db, row, order_only)
    filename = quote(f"{row['cipher_norm']}-РЕВ{row['revision']}.xlsx", safe="")
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
                             "Cache-Control": "private, no-store"})


def _bridge_from_db(path: Path) -> bridge_client.BridgeSettings:
    with rd.connection(path) as db:
        values = rd.bridge_settings(db)
    return bridge_client.BridgeSettings.model_validate(values)


def _resolve_bridge_input(payload: bridge_client.BridgeSettingsIn, current: bridge_client.BridgeSettings) -> bridge_client.BridgeSettings:
    # token=None -> оставить сохранённый токен; строка -> заменить (пустая строка очищает)
    token = current.token if payload.token is None else payload.token
    return bridge_client.BridgeSettings(
        enabled=payload.enabled,
        url=payload.url,
        token=token,
        timeout_seconds=payload.timeout_seconds,
        proposal_timeout_seconds=payload.proposal_timeout_seconds,
    )


@router.get("/ai-bridge/settings", dependencies=[Depends(admin_only)])
def get_ai_bridge_settings(path: DBPath, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return _bridge_from_db(path).public_dict()


@router.put("/ai-bridge/settings", dependencies=[Depends(admin_only)])
def put_ai_bridge_settings(payload: bridge_client.BridgeSettingsIn, path: DBPath, response: Response):
    response.headers["Cache-Control"] = "no-store"
    current = _bridge_from_db(path)
    try:
        settings = _resolve_bridge_input(payload, current)
    except ValidationError as exc:
        raise HTTPException(422, "Некорректные параметры моста: проверьте URL и таймауты.") from exc
    if settings.enabled and not settings.complete:
        raise HTTPException(422, "Для включения моста укажите его URL и токен.")
    with rd.connection(path, write=True) as db:
        rd.save_bridge_settings(db, settings.model_dump())
    return settings.public_dict()


@router.post("/ai-bridge/settings/check", dependencies=[Depends(admin_only)])
def check_ai_bridge_settings(path: DBPath, payload: bridge_client.BridgeSettingsIn | None = None):
    current = _bridge_from_db(path)
    try:
        settings = _resolve_bridge_input(payload, current) if payload is not None else current
    except ValidationError:
        raise HTTPException(422, "Некорректные параметры подключения моста.")
    try:
        health = bridge_client.check_health(settings)
    except bridge_client.BridgeClientError as exc:
        return {"ready": False, "detail": str(exc)}
    return {"ready": True, "detail": "Мост доступен", "health": health}


@router.get("/ai-bridge/status", dependencies=[Depends(admin_only)])
def get_ai_bridge_status(path: DBPath, response: Response):
    response.headers["Cache-Control"] = "no-store"
    settings = _bridge_from_db(path)
    health = None
    reachable = False
    if settings.enabled and settings.complete:
        try:
            health = bridge_client.check_health(settings)
            reachable = True
        except bridge_client.BridgeClientError:
            pass
    return {"enabled": settings.enabled, "url": settings.url, "reachable": reachable, "health": health}
