"""Набор 45 — проверка усилений безопасности (аудит 16 пунктов, 2026-12).

Покрывает:
- HSTS-заголовок на бэкенде;
- экранирование пользовательских строк в печатной форме численности (XSS);
- очистку паролей/токенов перед отправкой событий в Sentry;
- проверку сигнатуры загружаемого изображения на сервере (не только MIME клиента).
"""
from __future__ import annotations

import io
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _harness import Suite, run  # noqa: E402

BACKEND = pathlib.Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND))


def _png_bytes() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (2, 2), (200, 30, 30)).save(buf, format="PNG")
    return buf.getvalue()


def body(s: Suite) -> None:
    eng = s.client("engineer")
    admin = s.client("admin")

    # 1. Security-заголовки
    s.section("Заголовки защиты")
    r = eng.get("/api/meta")
    if s.status("GET /api/meta → 200", r, 200):
        s.eq("Strict-Transport-Security включён",
             r.headers.get("strict-transport-security"),
             "max-age=31536000; includeSubDomains")
        s.eq("X-Content-Type-Options=nosniff", r.headers.get("x-content-type-options"), "nosniff")
        s.eq("X-Frame-Options=DENY", r.headers.get("x-frame-options"), "DENY")
    pr = eng.get("/api/headcount/print")
    if s.status("GET /api/headcount/print → 200", pr, 200):
        s.check("печатная форма численности — HTML",
                pr.headers.get("content-type", "").startswith("text/html"))

    # 2. Экранирование HTML в печатной форме численности
    s.section("XSS: экранирование печатной формы численности")
    from app.routers.headcount import _headcount_html_fragments

    rows_html, warn_html = _headcount_html_fragments({
        "places": [{
            "place": 'Секция <script>alert(1)</script>',
            "people": [{"full_name": 'Иванов <img src=x onerror=alert(2)>'}],
            "foremen": ['Петров <svg onload=alert(3)>'],
            "count": 1,
            "hours": 8,
        }],
        "warnings": ['Предупреждение <b onclick=alert(4)>текст</b>'],
    })
    for tag in ("<script", "<img", "<svg", "<b onclick"):
        s.check(f"нет сырого тега {tag}", tag not in rows_html and tag not in warn_html)
    s.check("HTML-сущности экранированы (&lt;)", "&lt;script&gt;" in rows_html
            and "&lt;img" in rows_html)

    # 3. Очистка паролей и токенов для Sentry
    s.section("Логи и телеметрия: очистка секретов перед Sentry")
    from app.security import scrub_sentry_event

    scrubbed = scrub_sentry_event({
        "request": {
            "data": {"username": "prorab", "password": "SuperSecret123",
                     "new_password": "AnotherSecret456"},
            "headers": {"Authorization": "Bearer secret.jwt.token"},
            "cookies": {"veles_token": "cookie-jwt-value"},
            "query_string": "token=secret-token-value&next=/home",
        },
        "extra": {"access_token": "secret.jwt.token", "page": "login"},
    })
    data = scrubbed["request"]["data"]
    s.eq("password вычищен", data["password"], "***")
    s.eq("new_password вычищен", data["new_password"], "***")
    s.eq("username сохранён для диагностики", data["username"], "prorab")
    s.eq("Authorization-заголовок скрыт", scrubbed["request"]["headers"]["Authorization"], "***")
    s.eq("Cookie скрыта", scrubbed["request"]["cookies"]["veles_token"], "***")
    s.eq("access_token в extra скрыт", scrubbed["extra"]["access_token"], "***")
    s.check("токен в query_string скрыт", "secret-token-value" not in scrubbed["request"]["query_string"])

    # 4. Файлы: проверка сигнатуры изображения на сервере
    s.section("Файлы: загрузка изображений проверяется по сигнатуре")
    bad = eng.post("/api/photos",
                   files={"file": ("evil.html", b"<script>alert('xss')</script>", "image/jpeg")})
    s.eq("HTML с поддельным MIME image/jpeg отклонён (415)", bad.status_code, 415)

    bad_mime = eng.post("/api/photos",
                        files={"file": ("x.pdf", b"%PDF-1.7\n", "application/pdf")})
    s.eq("PDF в архив фото отклонён (415)", bad_mime.status_code, 415)

    ok = eng.post("/api/photos",
                  files={"file": ("photo.jpg", _png_bytes(), "image/jpeg")})
    if s.status("валидный PNG с неверным внутренним именем принят (201)", ok, 201):
        pid = ok.json()["id"]
        dl = admin.get(f"/api/photos/{pid}")
        if s.status("скачивание архивного фото → 200", dl, 200):
            s.check("при скачивании выдаётся проверенный MIME image/png (не угадываемый клиентом)",
                    dl.headers.get("content-type", "").startswith("image/png"),
                    dl.headers.get("content-type", ""))
            s.check("Content-Disposition attachment", "attachment" in dl.headers.get("content-disposition", ""))

    for c in (eng, admin):
        c.close()


if __name__ == "__main__":
    sys.exit(run(Suite("s45_security_hardening",
                       "Безопасность: HSTS, XSS-экранирование, очистка логов, сигнатуры фото"), body))
