import React, { useEffect, useState } from 'react';
import { auth } from '../api';

const KEY = 'veles.site-weather.v1';
const REFRESH_MS = 30 * 60 * 1000;

function readWeather() {
  try { return JSON.parse(localStorage.getItem(KEY)); } catch { return null; }
}

let latest = null;
let lastRequest = -Infinity;
let pending;

function refreshWeather() {
  if (pending) return pending;
  if (!navigator.onLine || Date.now() - lastRequest < REFRESH_MS) return Promise.resolve(latest);
  lastRequest = Date.now();
  pending = (async () => {
    try {
      // Optional weather failures must not affect report connectivity or session state.
      const response = await fetch('/api/weather', {
        headers: { Authorization: `Bearer ${auth.token}` },
        cache: 'no-store',
        signal: AbortSignal.timeout(15000),
      });
      if (!response.ok) throw new Error('Weather unavailable');
      latest = await response.json();
      if (!latest.stale) {
        try { localStorage.setItem(KEY, JSON.stringify(latest)); } catch { /* Storage is optional. */ }
      }
    } catch {
      const cached = latest || readWeather();
      latest = cached ? { ...cached, stale: true } : null;
    } finally {
      pending = undefined;
    }
    return latest;
  })();
  return pending;
}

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
        const weather = await refreshWeather();
        if (!weather || !active || !navigator.onLine) return;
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

export default function CurrentWeather() {
  const [weather, setWeather] = useState(() => {
    const cached = readWeather();
    return latest || (cached && { ...cached, stale: true });
  });
  const [online, setOnline] = useState(() => navigator.onLine);
  const [now, setNow] = useState(Date.now);

  useEffect(() => {
    let active = true;
    const refresh = async () => {
      const data = await refreshWeather();
      if (active && data) setWeather(data);
    };
    const onConnectionChange = () => {
      setOnline(navigator.onLine);
      if (navigator.onLine) refresh();
    };
    refresh();
    const interval = setInterval(refresh, REFRESH_MS);
    const clock = setInterval(() => setNow(Date.now()), 60000);
    window.addEventListener('offline', onConnectionChange);
    window.addEventListener('online', onConnectionChange);
    return () => {
      active = false;
      clearInterval(interval);
      clearInterval(clock);
      window.removeEventListener('offline', onConnectionChange);
      window.removeEventListener('online', onConnectionChange);
    };
  }, []);

  if (!weather) return null;
  const update = new Date(weather.updated_at);
  const age = Math.max(0, Math.floor((now - update.getTime()) / 60000));
  const stale = !online || weather.stale;
  const number = (value) => new Intl.NumberFormat('ru', { maximumFractionDigits: 1 }).format(value);
  return (
    <div className="report-weather" role="group" aria-label="Погода на стройплощадке">
      <div className="report-weather-main">
        <span aria-hidden="true">{weather.icon}</span>
        <strong>{number(weather.temp_c)} °C</strong>
        <span>{weather.text_ru}</span>
      </div>
      <div>Ощущается как {number(weather.feels_like_c)} °C</div>
      <div className="report-weather-details">
        <span>Ветер {number(weather.wind_ms)} м/с</span>
        <span>Осадки {number(weather.precipitation_mm / (weather.precipitation_period_hours || 1))} мм/ч</span>
        <a href="https://www.met.no/" target="_blank" rel="noreferrer" className="muted">MET Norway</a>
      </div>
      {stale && <div className="muted">Данные {age} мин назад
        {' · '}<time dateTime={weather.updated_at}>{update.toLocaleString('ru', {
          day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Barnaul',
        })}</time>
      </div>}
    </div>
  );
}
