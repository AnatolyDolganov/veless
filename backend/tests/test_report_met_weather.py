from datetime import date, datetime, timezone
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import ShiftReport, Site, User
from app.routers import reports
from app.security import current_user
from app.services.current_weather import CurrentWeather, WeatherUnavailable


def sample():
    return CurrentWeather(
        temp_c=-4.5, feels_like_c=-9.1, wind_ms=3.25, wind_dir=180.5, humidity=86.5,
        precipitation_mm=1.2, precipitation_period_hours=1, symbol_code="snow",
        text_ru="Снег", icon="❄️", updated_at=datetime(2026, 6, 1, 3, tzinfo=timezone.utc),
        stale=False,
    )


class ReportWeatherTest(TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        with Session(self.engine) as db:
            db.add_all([
                Site(id=1, name="Test site"),
                User(id=1, username="foreman", full_name="Foreman", password_hash="none", role="foreman"),
                User(id=2, username="other", full_name="Other", password_hash="none", role="foreman"),
                ShiftReport(id=1, site_id=1, foreman_id=1, report_date=date(2026, 6, 1),
                            shift="day", status="draft", weather="ясно",
                            temperature_min=1, temperature_max=7, wind=8),
            ])
            db.commit()
        self.actor = SimpleNamespace(id=1, username="foreman", effective_role="foreman")
        app = FastAPI()
        app.include_router(reports.router, prefix="/api")

        def local_db():
            with Session(self.engine, autoflush=False) as db:
                yield db

        app.dependency_overrides[get_db] = local_db
        app.dependency_overrides[current_user] = lambda: self.actor
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.engine.dispose()

    def test_capture_and_exports_are_stable_and_preserve_shift_conditions(self):
        with patch("app.services.current_weather.current_weather.get", return_value=sample()) as fetch:
            result = self.client.post("/api/reports/1/met-weather")
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["met_weather"]["temp_c"], -4.5)
            result = self.client.post("/api/reports/1/met-weather")
            self.assertEqual(result.status_code, 200)
            fetch.assert_called_once()
        report = self.client.get("/api/reports/1").json()
        self.assertEqual((report["weather"], report["temperature_min"], report["temperature_max"], report["wind"]),
                         ("ясно", 1, 7, 8))
        self.assertEqual(report["met_weather"]["wind_dir"], 180.5)
        summary = ("Снег; -4.5 °C, ощущается -9.1 °C; ветер 3.3 м/с, направление 181°; "
                   "влажность 87%; осадки 1.2 мм за 1 ч")
        self.assert_rendered_weather(summary)

    def assert_rendered_weather(self, expected):
        for endpoint in ("shift.xlsx", "full.xlsx"):
            result = self.client.get(f"/api/reports/1/{endpoint}")
            self.assertEqual(result.status_code, 200)
            sheet = load_workbook(BytesIO(result.content), data_only=True).worksheets[0]
            content = " ".join(str(cell.value or "") for row in sheet for cell in row)
            self.assertEqual(content.count("MET Norway"), 1)
            self.assertIn(expected, content)
            self.assertNotIn("ясно", content)
            self.assertNotIn("км/ч", content)
        html = self.client.get("/api/reports/1/print")
        self.assertEqual(html.status_code, 200)
        self.assertEqual(html.text.count("MET Norway"), 1)
        self.assertIn(expected, html.text)
        self.assertNotIn("ясно", html.text)

    def test_exports_do_not_use_legacy_weather_when_met_snapshot_is_missing(self):
        self.assert_rendered_weather("Нет данных для этой смены")

    def test_access_status_unavailable_and_historical_time(self):
        self.actor.id = 2
        self.assertEqual(self.client.post("/api/reports/1/met-weather").status_code, 403)
        self.actor.id = 1
        with patch("app.services.current_weather.current_weather.get", side_effect=WeatherUnavailable):
            self.assertEqual(self.client.post("/api/reports/1/met-weather").status_code, 502)
        with Session(self.engine) as db:
            r = db.get(ShiftReport, 1)
            r.report_date = date(2026, 5, 31)
            db.commit()
        with patch("app.services.current_weather.current_weather.get", return_value=sample()):
            self.assertEqual(self.client.post("/api/reports/1/met-weather").status_code, 409)
        with Session(self.engine) as db:
            r = db.get(ShiftReport, 1)
            self.assertIsNone(r.met_weather)
            r.report_date = date(2026, 6, 1)
            r.signature = {"name": "Foreman"}
            db.commit()
        with patch("app.services.current_weather.current_weather.get", return_value=sample()) as fetch:
            self.assertEqual(self.client.post("/api/reports/1/met-weather").status_code, 409)
            fetch.assert_not_called()
        with Session(self.engine) as db:
            r = db.get(ShiftReport, 1)
            r.signature = None
            r.status = "submitted"
            db.commit()
        self.assertEqual(self.client.post("/api/reports/1/met-weather").status_code, 409)

    def test_stale_six_hour_forecast_retains_period_and_marker_in_export(self):
        stale = replace(sample(), stale=True, precipitation_period_hours=6)
        with patch("app.services.current_weather.current_weather.get", return_value=stale):
            response = self.client.post("/api/reports/1/met-weather")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["met_weather"]["stale"])
        response = self.client.get("/api/reports/1/shift.xlsx")
        sheet = load_workbook(BytesIO(response.content), data_only=True).worksheets[0]
        content = " ".join(str(cell.value or "") for row in sheet for cell in row)
        self.assertIn("устарели", content)
        self.assertIn("1.2 мм за 6 ч", content)

    def test_signing_during_provider_request_prevents_late_capture(self):
        def sign_during_fetch():
            with Session(self.engine) as db:
                db.get(ShiftReport, 1).signature = {"name": "Foreman"}
                db.commit()
            return sample()

        with patch("app.services.current_weather.current_weather.get", side_effect=sign_during_fetch):
            response = self.client.post("/api/reports/1/met-weather")
        self.assertEqual(response.status_code, 409)
        with Session(self.engine) as db:
            self.assertIsNone(db.get(ShiftReport, 1).met_weather)

    def test_night_shift_uses_start_date_and_local_timezone(self):
        report = SimpleNamespace(report_date=date(2026, 6, 1), shift="night")
        self.assertTrue(reports._weather_in_shift(report, datetime(2026, 6, 1, 16, tzinfo=timezone.utc)))
        self.assertTrue(reports._weather_in_shift(report, datetime(2026, 6, 2, 0, tzinfo=timezone.utc)))
        self.assertFalse(reports._weather_in_shift(report, datetime(2026, 6, 2, 2, tzinfo=timezone.utc)))
