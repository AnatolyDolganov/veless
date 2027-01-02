"""Stream PDFs to content-addressed storage without opening them in HTTP handlers."""
from hashlib import file_digest
import os
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
from uuid import uuid4

from fastapi import HTTPException

from .repository import connection, next_review_id, pdf_path, root

MIB = 1024 * 1024
DIRECT_LIMIT = 50 * MIB
PDF_LIMIT = 512 * MIB
CHUNK_LIMIT = 8 * MIB


def safe_filename(filename):
    name = Path((filename or "").replace("\\", "/")).name
    if not name.lower().endswith(".pdf") or len(name) > 255 or any(ord(ch) < 32 for ch in name):
        raise HTTPException(422, "Выберите файл PDF.")
    return name


def queue_comparison(db, revision_id):
    db.execute("""
        INSERT INTO rd_comparison(revision_id,status) VALUES (?,'queued')
        ON CONFLICT(revision_id) DO UPDATE SET status='queued',report_json=NULL,failure=NULL
        WHERE rd_comparison.status IN ('ready','failed')
        """, (revision_id,))


def enqueue(db, path, filename, *, compare=False, purpose="import"):
    if purpose not in ("audit", "import"):
        raise HTTPException(422, "Неизвестное назначение загрузки PDF.")
    with path.open("rb") as f:
        if b"%PDF-" not in f.read(1024):
            raise HTTPException(422, "Файл не является PDF.")
        f.seek(0)
        digest = file_digest(f, "sha256").hexdigest()
    old = db.execute("""SELECT r.id,r.status,a.revision_id IS NOT NULL AS archived
        FROM rd_revision r LEFT JOIN rd_archived_revision a ON a.revision_id=r.id
        WHERE r.file_sha256=? AND r.purpose=? AND r.reparse_of IS NULL""", (digest, purpose)).fetchone()
    if old:
        if old["archived"]:
            raise HTTPException(409, "Этот PDF уже в архиве РД. Верните ревизию из архива или загрузите новую версию PDF.")
        if old["status"] == "failed":
            db.execute("UPDATE rd_revision SET status='queued',pages_done=0,failure=NULL WHERE id=?", (old["id"],))
            return {"revision_id": old["id"], "status": "queued", "duplicate": True, "requeued": True}
        # На странице «Проверка РД» повторная проверка и сравнение одного и того же PDF не запускаются.
        if compare and purpose != "audit" and old["status"] in ("review", "committed"):
            queue_comparison(db, old["id"])
        return {"revision_id": old["id"], "status": old["status"], "duplicate": True}
    target = pdf_path(digest)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(path, target)
    except FileExistsError:
        pass  # An interrupted transaction may have stored the same content.
    rid = db.execute("INSERT INTO rd_revision(id,filename,file_sha256,purpose) VALUES (?,?,?,?)",
                     (next_review_id(db, "rd_revision"), filename, digest, purpose)).lastrowid
    return {"revision_id": rid, "status": "queued", "duplicate": False}


def direct_upload(file, *, compare=False, purpose="import"):
    filename = safe_filename(file.filename)
    if file.size is None or not 0 < file.size <= DIRECT_LIMIT:
        raise HTTPException(413, "Файлы больше 50 МБ загружаются частями.")
    with NamedTemporaryFile(dir=root(), delete=False) as target:
        path = Path(target.name)
        try:
            copyfileobj(file.file, target, MIB)
            target.close()
            with connection(write=True) as db:
                return enqueue(db, path, filename, compare=compare, purpose=purpose)
        finally:
            path.unlink(missing_ok=True)


def start_upload(actor, filename, size):
    filename = safe_filename(filename)
    if not 0 < size <= PDF_LIMIT:
        raise HTTPException(413, "Максимальный размер PDF — 512 МБ.")
    token = uuid4().hex
    with connection(write=True) as db:
        expired = db.execute("SELECT token FROM rd_upload WHERE updated_at < datetime('now','-1 day')").fetchall()
        for row in expired:
            (root() / f"upload-{row['token']}").unlink(missing_ok=True)
        db.executemany("DELETE FROM rd_upload WHERE token=?", ((row["token"],) for row in expired))
        if db.execute("""SELECT count(*) FROM rd_upload WHERE actor_id=? AND revision_id IS NULL""",
                      (actor,)).fetchone()[0] >= 4:
            raise HTTPException(429, "Завершите или отмените предыдущие загрузки PDF.")
        db.execute("INSERT INTO rd_upload(token,actor_id,filename,size) VALUES(?,?,?,?)",
                   (token, actor, filename, size))
    return {"upload_id": token, "received": 0}


def add_chunk(actor, token, offset, file, *, compare=False, purpose="import"):
    if file.size is None or not 0 < file.size <= CHUNK_LIMIT:
        raise HTTPException(413, "Максимальный размер части — 8 МБ.")
    with connection(write=True) as db:
        row = db.execute("SELECT * FROM rd_upload WHERE token=? AND actor_id=?", (token, actor)).fetchone()
        if not row:
            raise HTTPException(404, "Загрузка не найдена.")
        if row["revision_id"] is not None:
            state = db.execute("SELECT status FROM rd_revision WHERE id=?", (row["revision_id"],)).fetchone()
            return {"received": row["received"], "revision_id": row["revision_id"], "status": state["status"]}
        path = root() / f"upload-{row['token']}"
        received = row["received"]
        if offset < received and offset + file.size <= received:
            return {"received": received}
        if offset != received or received + file.size > row["size"]:
            raise HTTPException(409, f"Ожидается смещение {received}.")
        with path.open("r+b" if path.exists() else "w+b") as out:
            out.truncate(received)
            out.seek(received)
            copyfileobj(file.file, out, MIB)
        received += file.size
        revision = enqueue(db, path, row["filename"], compare=compare, purpose=purpose) if received == row["size"] else {}
        db.execute("UPDATE rd_upload SET received=?,revision_id=?,updated_at=CURRENT_TIMESTAMP WHERE token=?",
                   (received, revision.get("revision_id"), token))
    if revision:
        path.unlink(missing_ok=True)
    return {"received": received, **revision}


def cancel_upload(actor, token):
    with connection(write=True) as db:
        row = db.execute("""SELECT token FROM rd_upload WHERE token=? AND actor_id=? AND revision_id IS NULL""",
                         (token, actor)).fetchone()
        if row:
            (root() / f"upload-{row['token']}").unlink(missing_ok=True)
            db.execute("DELETE FROM rd_upload WHERE token=?", (token,))
