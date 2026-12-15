from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import patch

import httpx

from app.services.current_weather import (
    CACHE_TTL, MET_URL, SITE_COORDINATES, USER_AGENT, WeatherCache,
    WeatherUnavailable, describe_symbol, parse_weather,
)


def payload(*periods):
    return {"properties": {"timeseries": [
        {"data": {"instant": {"details": {
            "air_temperature": 0, "wind_speed": 5, "wind_from_direction": 180,
            "relative_humidity": 82,
        }}, period: {"summary": {"symbol_code": "heavyrainshowersandthunder_night"},
                     "details": {"precipitation_amount": 3}}}}
        for period in periods
    ]}}


class WeatherTest(TestCase):
    def test_parses_first_hourly_forecast_and_computes_wind_chill(self):
        weather = parse_weather(payload("next_6_hours", "next_1_hours"), datetime.now(timezone.utc))
        self.assertEqual((weather.temp_c, weather.feels_like_c, weather.wind_ms), (0, -4.9, 5))
        self.assertEqual((weather.humidity, weather.wind_dir), (82, 180))
        self.assertEqual((weather.precipitation_mm, weather.precipitation_period_hours), (3, 1))
        self.assertEqual((weather.text_ru, weather.icon), ("Сильный ливневый дождь с грозой", "⛈️"))

    def test_falls_back_to_six_hours_and_handles_unknown_symbol(self):
        self.assertEqual(parse_weather(payload("next_6_hours"), datetime.now(timezone.utc))
                         .precipitation_period_hours, 6)
        self.assertEqual(describe_symbol("clearsky_polartwilight"), ("Ясно", "☀️"))
        self.assertEqual(describe_symbol("sleetshowersandthunder_day")[1], "⛈️")
        self.assertEqual(describe_symbol("unknownrain_day"), ("Дождь", "◌"))
        self.assertEqual(describe_symbol("unknown"), ("Нет описания", "◌"))

    def test_caches_and_serves_stale_data_during_provider_failure(self):
        response = httpx.Response(200, json=payload("next_1_hours"), request=httpx.Request("GET", MET_URL))
        cache = WeatherCache()
        with patch("app.services.current_weather.httpx.get", return_value=response) as fetch, \
             patch("app.services.current_weather.monotonic", return_value=100) as clock:
            first = cache.get()
            clock.return_value += CACHE_TTL - 1
            self.assertEqual(cache.get(), first)
            fetch.assert_called_once_with(MET_URL, params=SITE_COORDINATES,
                                          headers={"User-Agent": USER_AGENT}, timeout=10.0)
            clock.return_value += 1
            fetch.side_effect = httpx.ConnectError("Offline")
            self.assertTrue(cache.get().stale)
            clock.return_value += 61
            self.assertEqual(cache.get().updated_at, first.updated_at)
            self.assertEqual(fetch.call_count, 2)
            clock.return_value += CACHE_TTL - 61
            self.assertTrue(cache.get().stale)
            self.assertEqual(fetch.call_count, 3)
            with self.assertRaises(WeatherUnavailable):
                WeatherCache().get()

    def test_conditional_response_reuses_successful_value(self):
        req = httpx.Request("GET", MET_URL)
        modified = "Tue, 15 Dec 2026 03:54:54 GMT"
        responses = [
            httpx.Response(200, json=payload("next_1_hours"), headers={"Last-Modified": modified}, request=req),
            httpx.Response(304, request=req),
        ]
        with patch("app.services.current_weather.httpx.get", side_effect=responses) as fetch, \
             patch("app.services.current_weather.monotonic", return_value=100) as clock:
            cache = WeatherCache()
            first = cache.get()
            clock.return_value += CACHE_TTL
            self.assertEqual(cache.get(), first)
            self.assertEqual(fetch.call_args.kwargs["headers"]["If-Modified-Since"], modified)
