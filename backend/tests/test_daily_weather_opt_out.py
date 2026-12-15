"""The web UI may omit weather while existing API clients retain auto-fill."""
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.database import get_db
from app.security import current_user
from app.routers import reports


class DailyWeatherOptOutTest(unittest.TestCase):
    def test_daily_report_preserves_legacy_auto_fill_by_default(self):
        day = date(2026, 6, 1)
        user = SimpleNamespace(id=1, full_name="Foreman", code="F1", section_id=None, section=None)
        report = SimpleNamespace(shift="night", status="draft", weather=None,
                                 temperature_min=None, temperature_max=None, wind=None)
        db = Mock()
        weather = {"weather": "дождь", "temperature_min": 2, "temperature_max": 8, "wind": 4}
        with patch.object(reports, "is_foreman", return_value=True), \
             patch.object(reports, "get_or_create_report", return_value=report), \
             patch.object(reports, "report_dict", return_value={"stages": {}}), \
             patch.object(reports, "_next_actions", return_value=[]), \
             patch.object(reports.settings, "weather_auto", True), \
             patch("app.services.weather.fetch_weather", return_value=weather) as fetch:
            reports.daily_report(db, user, day.isoformat(), "night", auto_weather=False)
            fetch.assert_not_called()
            db.commit.assert_not_called()
            self.assertIsNone(report.weather)
            reports.daily_report(db, user, day.isoformat(), "night")
            fetch.assert_called_once_with(day.isoformat(), shift="night")
            db.commit.assert_called_once()
            self.assertEqual((report.weather, report.temperature_min, report.temperature_max, report.wind),
                             ("дождь", 2, 8, 4))


    def test_http_false_disables_fetch_but_omitting_parameter_preserves_it(self):
        user = SimpleNamespace(id=1, full_name="Foreman", code="F1", section_id=None, section=None)
        report = SimpleNamespace(shift="day", status="draft", weather=None,
                                 temperature_min=None, temperature_max=None, wind=None)
        db = Mock()
        app = FastAPI()
        app.include_router(reports.router, prefix="/api")
        app.dependency_overrides[current_user] = lambda: user
        app.dependency_overrides[get_db] = lambda: db
        with patch.object(reports, "is_foreman", return_value=True), \
             patch.object(reports, "get_or_create_report", return_value=report), \
             patch.object(reports, "report_dict", return_value={"stages": {}}), \
             patch.object(reports, "_next_actions", return_value=[]), \
             patch.object(reports.settings, "weather_auto", True), \
             patch("app.services.weather.fetch_weather", return_value=None) as fetch, TestClient(app) as client:
            self.assertEqual(client.get("/api/daily-report?auto_weather=false").status_code, 200)
            fetch.assert_not_called()
            self.assertEqual(client.get("/api/daily-report").status_code, 200)
            fetch.assert_called_once()


if __name__ == "__main__":
    unittest.main()
