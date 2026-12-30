"""Набор 16 — усиление электронной подписи (Задача 6): каркас УЭП/КЭП,
сертификаты, история подписей с хэшем данных; простая подпись не изменилась."""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _harness import Suite, run, today, uid  # noqa: E402

BACKEND = pathlib.Path(__file__).resolve().parents[2] / "backend"
TEST_DB = BACKEND / "data" / "test_veles.db"


def _fake_user():
    return types.SimpleNamespace(full_name="Тестов Тест Тестович",
                                 username="test", role="foreman")


def body(s: Suite) -> None:
    pro = s.client("prorab")
    eng = s.client("engineer")
    admin = s.client("admin")

    sys.path.insert(0, str(BACKEND))
    os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB}"

    # ------------------------------------------------------------------ #
    s.section("схема: таблицы подписей существуют")
    from sqlalchemy import create_engine, inspect, select

    ins = inspect(create_engine(f"sqlite:///{TEST_DB}"))
    tabs = ins.get_table_names()
    s.check("signature_history в схеме", "signature_history" in tabs, str(tabs[-4:]))
    s.check("signature_certificates в схеме", "signature_certificates" in tabs)

    # ------------------------------------------------------------------ #
    s.section("провайдеры подписи")
    from app.config import settings as st
    from app.services import signature_provider as sp

    s.eq("по умолчанию simple", sp.get_provider().name, "simple")
    simple = sp.get_provider("simple")
    sig = simple.sign(_fake_user(), note="тест")
    s.check("простая подпись: name/role/signed_at",
            {"name", "role", "signed_at"} <= set(sig), str(sig))
    s.check("verify простой подписи", simple.verify(sig))
    for name in ("gosuslugi", "cryptopro"):
        prov = sp.get_provider(name)
        s.eq(f"каркас {name} выбирается переменной", prov.name, name)
        try:
            prov.sign(_fake_user())
            s.check(f"{name}.sign — заглушка (NotImplementedError)", False)
        except NotImplementedError:
            s.check(f"{name}.sign — заглушка (NotImplementedError)", True)
    old = st.signature_provider
    st.signature_provider = "cryptopro"
    try:
        s.eq("переключение через settings", sp.get_provider().name, "cryptopro")
    finally:
        st.signature_provider = old
    h1 = sp.data_hash({"b": 2, "a": 1})
    h2 = sp.data_hash({"a": 1, "b": 2})
    s.eq("хэш не зависит от порядка ключей", h1, h2)
    s.check("хэш — 64 hex символа",
            len(h1) == 64 and all(c in "0123456789abcdef" for c in h1))

    # ------------------------------------------------------------------ #
    s.section("подпись прораба → история (через API)")
    from datetime import timedelta

    from app.database import SessionLocal
    from app.models import ShiftReport, SignatureCertificate, SignatureHistory, Worker

    with SessionLocal() as db:
        worker_id = db.scalar(select(Worker.id).where(Worker.is_active.is_(True)))
    day = (today() - timedelta(days=2)).isoformat()
    rr = pro.post("/api/reports/rollcall", json={
        "day": day, "shift": "night",
        "brigade": [{"worker_id": worker_id, "present": True, "hours": 8}]})
    if not s.status("перекличка создана (черновик)", rr, 201):
        return
    rid = rr.json()["id"]
    sg = pro.post(f"/api/reports/{rid}/sign", json={})
    if s.status("подпись отчёта 200", sg, 200):
        sig_api = (sg.json().get("signature") or {})
        s.check("signature в ответе (поведение прежнее)", bool(sig_api), str(sig_api))
        s.check("name/signed_at в signature",
                bool(sig_api.get("name")) and bool(sig_api.get("signed_at")))
    with SessionLocal() as db:
        rows = db.scalars(select(SignatureHistory).where(
            SignatureHistory.entity == "shift_report",
            SignatureHistory.entity_id == rid,
            SignatureHistory.kind == "foreman")).all()
        s.check("история подписи прораба записана", len(rows) == 1, str(len(rows)))
        if rows:
            s.eq("provider simple", rows[0].provider, "simple")
            s.eq("entity", rows[0].entity, "shift_report")
            s.check("data_hash заполнен (64 hex)",
                    len(rows[0].data_hash) == 64, rows[0].data_hash)
            s.check("signature в истории = signature отчёта",
                    rows[0].signature == sig_api)
            s.check("user_id в истории", rows[0].user_id is not None)
            s.check("prev_hash первой подписи пуст", not rows[0].prev_hash,
                    str(rows[0].prev_hash))
            s.eq("chain_hash = sha256(data_hash + prev)", rows[0].chain_hash,
                 sp.chain_link(rows[0].data_hash, rows[0].prev_hash))

    # ------------------------------------------------------------------ #
    s.section("подпись офиса → история (через API)")
    with SessionLocal() as db:
        sub_id = db.scalar(select(ShiftReport.id).where(
            ShiftReport.status.in_(("submitted", "verified")))
            .order_by(ShiftReport.id.desc()))
    s.check("в тестовой БД есть отправленный отчёт", sub_id is not None)
    if sub_id:
        # Категории с requires_construction требуют реальную конструкцию:
        # дополняем тестовый отчёт перед проверкой офисом.
        drep = eng.get(f"/api/reports/{sub_id}").raise_for_status().json()
        wt_req = {w["id"]: bool(w.get("requires_construction")) for w in
                  eng.get("/api/refs/work-types", params={"limit": 1000}).json()["items"]}
        for item in drep.get("work_items", []):
            if item.get("is_auto") or item.get("construction_id"):
                continue
            if not wt_req.get(item.get("work_type_id")):
                continue
            album_id = item.get("album_id") or drep.get("album_id")
            choices = admin.get("/api/work-places/constructions", params={"album_id": album_id}).raise_for_status().json()["items"]
            cid = choices[0]["id"] if choices else admin.post(
                f"/api/work-places/albums/{album_id}/constructions", json={
                    "name": "Тестовая конструкция", "designation": uid("Км")}).raise_for_status().json()["id"]
            admin.patch(f"/api/reports/{sub_id}/work-items/{item['id']}", json={
                "work_type_id": item["work_type_id"], "construction_id": cid}).raise_for_status()
        vf = eng.post(f"/api/reports/{sub_id}/verify")
        if s.status("проверка офисом 200", vf, 200):
            with SessionLocal() as db:
                oh = db.scalar(select(SignatureHistory).where(
                    SignatureHistory.entity_id == sub_id,
                    SignatureHistory.kind == "office").order_by(
                    SignatureHistory.id.desc()))
                s.check("история подписи офиса записана", oh is not None)
                if oh:
                    s.eq("provider simple", oh.provider, "simple")
                    s.check("хэш офиса заполнен (64 hex)", len(oh.data_hash) == 64)

    # ------------------------------------------------------------------ #
    s.section("сертификаты: ORM-цикл")
    from app.models import User

    with SessionLocal() as db:
        u = db.scalar(select(User).where(User.username == "prorab"))
        cert = SignatureCertificate(user_id=u.id, kind="simple",
                                    data={"note": "s16"}, status="active")
        db.add(cert)
        db.commit()
        cert_id = cert.id
        got = db.get(SignatureCertificate, cert_id)
        s.check("сертификат создан и читается", got is not None and got.kind == "simple")
        db.delete(got)
        db.commit()
        s.check("сертификат удалён (чистота)", db.get(SignatureCertificate, cert_id) is None)

    # ------------------------------------------------------------------ #
    s.section("хеш-цепочка подписей: verify, API, tamper")
    import hashlib

    s.eq("chain_link = sha256(data+prev)",
         sp.chain_link("ab", "cd"), hashlib.sha256(b"abcd").hexdigest())
    with SessionLocal() as db:
        v1 = sp.verify_signature_chain(db, "shift_report", rid)
        s.check("цепочка отчёта цела после подписей", v1["ok"] and v1["checked"] >= 1, str(v1))

    hg = pro.get(f"/api/reports/{rid}/signature-history")
    if s.status("GET signature-history 200", hg, 200):
        hj = hg.json()
        s.eq("report_id в ответе", hj["report_id"], rid)
        s.check("items: подписи есть", len(hj["items"]) >= 1, str(len(hj["items"])))
        it = hj["items"][0]
        s.check("ФИО подписанта в items", bool(it.get("user")), str(it.get("user")))
        s.check("data_hash/chain_hash в items (64 hex)",
                len(it.get("data_hash") or "") == 64 and len(it.get("chain_hash") or "") == 64)
        s.check("chain ok в ответе API", (hj.get("chain") or {}).get("ok") is True,
                str(hj.get("chain")))
    pro2 = s.client("prorab2")
    s.status("signature-history: чужой прораб → 403",
             pro2.get(f"/api/reports/{rid}/signature-history"), 403)
    pro2.close()

    # tamper: порча исторического data_hash ломает цепочку
    with SessionLocal() as db:
        row = db.scalar(select(SignatureHistory).where(
            SignatureHistory.entity_id == rid, SignatureHistory.kind == "foreman"))
        good_hash = row.data_hash
        row.data_hash = "0" * 64
        db.commit()
    with SessionLocal() as db:
        v2 = sp.verify_signature_chain(db, "shift_report", rid)
        s.check("tamper data_hash → цепочка сломана (broken_at)",
                v2["ok"] is False and v2["broken_at"] is not None, str(v2))
    with SessionLocal() as db:
        row = db.scalar(select(SignatureHistory).where(
            SignatureHistory.entity_id == rid, SignatureHistory.kind == "foreman"))
        row.data_hash = good_hash
        db.commit()
    with SessionLocal() as db:
        v3 = sp.verify_signature_chain(db, "shift_report", rid)
        s.check("после восстановления цепочка снова цела", v3["ok"] is True, str(v3))

    # ------------------------------------------------------------------ #
    s.section("миграция Alembic: upgrade/downgrade")
    import sqlite3

    probe = "/tmp/s16_alembic_probe.db"
    for f in (probe, probe + "-wal", probe + "-shm"):
        if os.path.exists(f):
            os.remove(f)
    env = {**os.environ, "ALEMBIC_DATABASE_URL": f"sqlite:///{probe}"}
    # В CI зависимости ставятся в системный Python (без backend/.venv) —
    # запускаем alembic модулем текущего интерпретатора.
    alembic = [sys.executable, "-m", "alembic"]

    def tables() -> set:
        con = sqlite3.connect(probe)
        try:
            return {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            con.close()

    def cols(table: str) -> set:
        con = sqlite3.connect(probe)
        try:
            return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        finally:
            con.close()

    def security_cols_ok() -> bool:
        return ("must_change_password" in cols("users")
                and {"prev_hash", "chain_hash"} <= cols("signature_history"))

    up = subprocess.run(alembic + ["upgrade", "601bd099daa6"], cwd=str(BACKEND), env=env,
                        capture_output=True, text=True)
    s.check("alembic upgrade 601bd099daa6", up.returncode == 0, up.stderr[-200:])
    s.check("таблицы подписей созданы миграцией",
            {"signature_history", "signature_certificates"} <= tables())
    s.check("колонки безопасности созданы (must_change_password, prev/chain_hash)",
            security_cols_ok())
    # откат ДО миграции подписей (dd3a2b3de951): снимает подписи и безопасность
    down = subprocess.run(alembic + ["downgrade", "dd3a2b3de951"], cwd=str(BACKEND),
                          env=env, capture_output=True, text=True)
    s.check("alembic downgrade dd3a2b3de951", down.returncode == 0, down.stderr[-200:])
    s.check("downgrade убирает таблицы подписей",
            not ({"signature_history", "signature_certificates"} & tables()))
    s.check("downgrade убирает users.must_change_password",
            "must_change_password" not in cols("users"))
    up2 = subprocess.run(alembic + ["upgrade", "601bd099daa6"], cwd=str(BACKEND), env=env,
                         capture_output=True, text=True)
    s.check("повторный upgrade 601bd099daa6", up2.returncode == 0, up2.stderr[-200:])
    s.check("таблицы снова на месте",
            {"signature_history", "signature_certificates"} <= tables())
    s.check("колонки безопасности снова на месте", security_cols_ok())
    for f in (probe, probe + "-wal", probe + "-shm"):
        if os.path.exists(f):
            os.remove(f)


if __name__ == "__main__":
    sys.exit(run(Suite("s16_signature_provider",
                       "Усиление ЭП: провайдеры, сертификаты, история подписей"), body))
