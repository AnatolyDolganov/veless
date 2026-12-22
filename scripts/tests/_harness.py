"""Общий harness наборов тестов «ВелесстройМонтаж».

Наборы — обычные скрипты на httpx (без pytest): каждый проверяет свою область
по живому API и печатает итог в последней строке вида

    SUITE_RESULT <код> <успешно> <ошибок>

Запуск одного набора:
    cd backend && .venv/bin/python ../scripts/tests/s04_daily_report.py http://127.0.0.1:8001

Полный прогон: `bash scripts/run_tests.sh`.
"""
from __future__ import annotations

import os
import sys
import uuid
from datetime import date as _date
from datetime import timedelta

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("VELES_BASE",
                                                              "http://127.0.0.1:8001")).rstrip("/")
PASSWORD = os.environ.get("VELES_TEST_PASSWORD", "demo123")
TIMEOUT = float(os.environ.get("VELES_TEST_TIMEOUT", "120"))


def today() -> _date:
    return _date.today()


def uid(prefix: str = "t") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


class Suite:
    """Счётчик проверок одного набора + удобные обёртки HTTP."""

    def __init__(self, code: str, title: str, *, quiet: bool = False):
        self.code = code
        self.title = title
        self.quiet = quiet
        self.passed = 0
        self.failed = 0
        self.failures: list[str] = []
        print(f"\n=== {code}: {title} ===")

    # ------------------------------------------------------------------ #
    def section(self, name: str) -> None:
        print(f"-- {name}")

    def check(self, name: str, cond: bool, extra: str = "") -> bool:
        if cond:
            self.passed += 1
            if not self.quiet:
                print(f"  ✓ {name}")
        else:
            self.failed += 1
            tail = (extra or "")[:400]
            self.failures.append(f"{name} :: {tail}")
            print(f"  ✗ {name} {tail}")
        return bool(cond)

    def eq(self, name: str, got, want) -> bool:
        return self.check(name, got == want, f"получено {got!r}, ожидалось {want!r}")

    def status(self, name: str, resp: httpx.Response, want: int | tuple[int, ...]) -> bool:
        ok = resp.status_code in (want if isinstance(want, tuple) else (want,))
        return self.check(f"{name} → {want if not isinstance(want, tuple) else '/'.join(map(str, want))}",
                          ok, f"{resp.status_code} {resp.text[:300]}")

    def near(self, name: str, got: float, want: float, eps: float = 0.5) -> bool:
        try:
            ok = abs(float(got) - float(want)) <= eps
        except (TypeError, ValueError):
            ok = False
        return self.check(name, ok, f"получено {got}, ожидалось {want} ±{eps}")

    # ------------------------------------------------------------------ #
    def client(self, username: str | None = None, password: str | None = None) -> httpx.Client:
        """httpx-клиент; если username задан — сразу с токеном этого пользователя."""
        c = httpx.Client(base_url=BASE, timeout=TIMEOUT)
        if username:
            self.login(c, username, password or PASSWORD)
        return c

    def user_fields(self, admin: httpx.Client) -> dict:
        """Configure a demo organization for the user creation contract."""
        if not hasattr(self, '_user_org_id'):
            rows = admin.get('/api/refs/organizations').raise_for_status().json()['items']
            organization = next(row for row in rows if row['is_active'])
            if not organization.get('code_prefix'):
                admin.patch(f"/api/refs/organizations/{organization['id']}",
                            json={'data': {'code_prefix': 'ТЕСТ'}}).raise_for_status()
            self._user_org_id = organization['id']
        return {'organization_id': self._user_org_id, 'code_series': 7}

    @staticmethod
    def login(c: httpx.Client, username: str, password: str | None = None) -> dict:
        r = c.post("/api/auth/login",
                   json={"username": username, "password": password or PASSWORD})
        r.raise_for_status()
        d = r.json()
        c.headers["Authorization"] = f"Bearer {d['access_token']}"
        c.username = username  # type: ignore[attr-defined]
        return d

    # ------------------------------------------------------------------ #
    def finish(self) -> int:
        total = self.passed + self.failed
        print(f"-- {self.code}: {self.passed}/{total} проверок успешно, {self.failed} ошибок")
        if self.failures:
            for f in self.failures:
                print(f"   ! {f}")
        print(f"SUITE_RESULT {self.code} {self.passed} {self.failed}")
        return 1 if self.failed else 0


def run(suite: Suite, body) -> int:
    """Обёртка: тело набора + гарантированный итог даже при исключении."""
    try:
        body(suite)
    except Exception as exc:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        suite.check(f"{suite.code}: набор завершился без исключений", False,
                    f"{type(exc).__name__}: {exc}")
    return suite.finish()


def period(days_back: int = 45) -> dict:
    return {"date_from": (today() - timedelta(days=days_back)).isoformat(),
            "date_to": today().isoformat()}


def xlsx_ok(resp: httpx.Response) -> bool:
    return resp.status_code == 200 and resp.content[:2] == b"PK" and len(resp.content) > 2000


def csv_ok(resp: httpx.Response) -> bool:
    return resp.status_code == 200 and (resp.content[:3] == b"\xef\xbb\xbf" or b";" in resp.content[:400])


def pdf_ok(resp: httpx.Response) -> bool:
    return resp.status_code == 200 and resp.content[:5] == b"%PDF-"
