"""Current conditions for the construction site from MET Norway."""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import isfinite
from threading import Lock
from time import monotonic

import httpx

MET_URL = "https://api.met.no/weatherapi/locationforecast/2.0/compact"
SITE_COORDINATES = {"lat": "51.962981", "lon": "85.839663"}
USER_AGENT = "VelesStroyMontazh/1.0 (dolganov04@mail.ru)"
CACHE_TTL = 30 * 60
RETRY_DELAY = CACHE_TTL

SKY = {
    "clearsky": ("Ясно", "☀️"), "fair": ("Малооблачно", "🌤️"),
    "partlycloudy": ("Переменная облачность", "⛅"), "cloudy": ("Облачно", "☁️"),
    "fog": ("Туман", "🌫️"), "thunder": ("Гроза", "⛈️"),
}
PRECIPITATION = {
    "light": {"rain": "Небольшой дождь", "sleet": "Небольшой мокрый снег", "snow": "Небольшой снег"},
    "": {"rain": "Дождь", "sleet": "Мокрый снег", "snow": "Снег"},
    "heavy": {"rain": "Сильный дождь", "sleet": "Сильный мокрый снег", "snow": "Сильный снег"},
}
ICONS = {"rain": "🌧️", "sleet": "🌨️", "snow": "❄️"}


def describe_symbol(symbol: str) -> tuple[str, str]:
    code = symbol
    for suffix in ("_day", "_night", "_polartwilight"):
        if code.endswith(suffix):
            code = code.removesuffix(suffix)
            break
    if code in SKY:
        text, icon = SKY[code]
        return text, "🌙" if code == "clearsky" and symbol.endswith("_night") else icon
    thunder = code.endswith("andthunder")
    base = code.removesuffix("andthunder")
    # MET publishes these two legacy spellings in its weather icon set.
    base = {"lightssleetshowers": "lightsleetshowers", "lightssnowshowers": "lightsnowshowers"}.get(base, base)
    showers = base.endswith("showers")
    base = base.removesuffix("showers")
    for intensity, names in PRECIPITATION.items():
        for kind, text in names.items():
            if base == intensity + kind:
                if showers:
                    text = {"rain": "Ливневый дождь", "sleet": "Ливневый мокрый снег", "snow": "Снежный заряд"}[kind]
                    text = {"light": "Слабый ", "heavy": "Сильный ", "": ""}[intensity] + (text.lower() if intensity else text)
                return text + (" с грозой" if thunder else ""), "⛈️" if thunder else ICONS[kind]
    for fragment, text in (("thunder", "Гроза"), ("sleet", "Мокрый снег"), ("snow", "Снег"),
                           ("rain", "Дождь"), ("cloud", "Облачно"), ("fog", "Туман")):
        if fragment in code:
            return text, "◌"
    return "Нет описания", "◌"


@dataclass(frozen=True)
class CurrentWeather:
    temp_c: float
    feels_like_c: float
    wind_ms: float
    wind_dir: float
    humidity: float
    precipitation_mm: float
    precipitation_period_hours: int
    symbol_code: str
    text_ru: str
    icon: str
    updated_at: datetime
    stale: bool = False


def parse_weather(payload: dict, updated_at: datetime) -> CurrentWeather:
    series = payload["properties"]["timeseries"]
    for period, hours in (("next_1_hours", 1), ("next_6_hours", 6)):
        forecast = next((entry["data"] for entry in series if entry["data"].get(period)), None)
        if forecast is not None:
            break
    else:
        raise ValueError("No hourly forecast")

    instant = forecast["instant"]["details"]
    temp, wind, direction, humidity = (float(instant[key]) for key in (
        "air_temperature", "wind_speed", "wind_from_direction", "relative_humidity",
    ))
    precipitation = float(forecast[period]["details"]["precipitation_amount"])
    symbol = forecast[period]["summary"]["symbol_code"]
    if not isinstance(symbol, str) or not all(isfinite(n) for n in (temp, wind, direction, humidity, precipitation)):
        raise ValueError("Invalid forecast values")
    feels = temp
    if temp <= 10 and wind >= 1.3:
        speed_factor = (wind * 3.6) ** 0.16
        feels = 13.12 + 0.6215 * temp - 11.37 * speed_factor + 0.3965 * temp * speed_factor
    text, icon = describe_symbol(symbol)
    return CurrentWeather(temp, round(feels, 1), wind, direction, humidity, precipitation,
                          hours, symbol, text, icon, updated_at)


class WeatherUnavailable(Exception):
    pass


class WeatherCache:
    def __init__(self):
        self._lock = Lock()
        self._value: CurrentWeather | None = None
        self._last_modified: str | None = None
        self._refresh_at = 0.0
        self._failed = False

    def get(self) -> CurrentWeather:
        with self._lock:
            if monotonic() >= self._refresh_at:
                self._refresh()
            if self._value is None:
                raise WeatherUnavailable
            return replace(self._value, stale=True) if self._failed else self._value

    def _refresh(self):
        headers = {"User-Agent": USER_AGENT}
        if self._last_modified:
            headers["If-Modified-Since"] = self._last_modified
        try:
            response = httpx.get(MET_URL, params=SITE_COORDINATES, headers=headers, timeout=10.0)
            now = datetime.now(timezone.utc)
            if response.status_code != 304 or self._value is None:
                response.raise_for_status()
                self._value = parse_weather(response.json(), now)
                self._last_modified = response.headers.get("Last-Modified")
            ttl = CACHE_TTL
            if expires := response.headers.get("Expires"):
                try:
                    ttl = max(ttl, (parsedate_to_datetime(expires) - now).total_seconds())
                except (TypeError, ValueError, OverflowError):
                    pass
            self._refresh_at = monotonic() + ttl
            self._failed = False
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
            self._refresh_at = monotonic() + RETRY_DELAY
            self._failed = True


current_weather = WeatherCache()
