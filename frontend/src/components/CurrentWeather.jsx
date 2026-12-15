import React, { useEffect } from 'react';
import { auth } from '../api';

const REFRESH_MS = 30 * 60 * 1000;

// Capture asynchronously for the report even if the weather step is not open.
export function useCaptureReportWeather(report, enabled, onCaptured) {
  const id = report?.id;
  const captured = !!report?.met_weather;
  const signed = !!report?.signature;
  const status = report?.status;
  useEffect(() => {
    if (!enabled || !id || captured || signed || !['draft', 'returned'].includes(status)) return undefined;
    let active = true;
    let saving = false;
    let done = false;
    const capture = async () => {
      if (saving || done || !navigator.onLine) return;
      saving = true;
      try {
        const response = await fetch(`/api/reports/${id}/met-weather`, {
          method: 'POST', headers: { Authorization: `Bearer ${auth.token}` },
          cache: 'no-store', signal: AbortSignal.timeout(15000),
        });
        if (response.ok) {
          const body = await response.json();
          done = true;
          if (active) onCaptured(id, body.met_weather);
        }
      } catch { /* Weather must never block report editing. */ }
      finally { saving = false; }
    };
    capture();
    const timer = setInterval(capture, REFRESH_MS);
    window.addEventListener('online', capture);
    return () => { active = false; clearInterval(timer); window.removeEventListener('online', capture); };
  }, [id, captured, signed, status, enabled, onCaptured]);
}

export default function CurrentWeather({ weather, timeZone = 'Asia/Barnaul' }) {
  const summary = weather ? [
    weather.text_ru,
    `${weather.temp_c.toFixed(1)} °C, ощущается ${weather.feels_like_c.toFixed(1)} °C`,
    `ветер ${weather.wind_ms.toFixed(1)} м/с, направление ${weather.wind_dir.toFixed(0)}°`,
    `влажность ${weather.humidity.toFixed(0)}%`,
    `осадки ${weather.precipitation_mm.toFixed(1)} мм за ${weather.precipitation_period_hours ?? 1} ч`,
  ].join('; ') : 'Нет данных для этой смены';

  return (
    <div className="report-weather" role="group" aria-label="Погода на стройплощадке">
      <div>{summary}</div>
      <div className="muted">
        <a href="https://www.met.no/" target="_blank" rel="noreferrer">MET Norway</a>
        {weather && <> · <time dateTime={weather.updated_at}>
          {new Date(weather.updated_at).toLocaleString('ru', {
            day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', timeZone,
          })}
        </time>{weather.stale && ' · данные устарели'}</>}
      </div>
    </div>
  );
}
