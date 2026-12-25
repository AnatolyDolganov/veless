import React, { useEffect, useState } from 'react';
import { errText, get, post, put } from '../api';
import { Btn, Card, Field, Input, Notice, PageHeader } from '../components/ui';

const SETTINGS = '/api/rd/ai-parser-settings';

export default function RdAiParserSettings() {
  const [form, setForm] = useState(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  useEffect(() => {
    let active = true;
    get(SETTINGS).then((settings) => {
      if (active) setForm(settings);
    }).catch((err) => {
      if (active) setError(errText(err));
    });
    return () => { active = false; };
  }, []);

  function change(values) {
    setForm({ ...form, ...values });
    setNotice('');
    setError('');
  }

  function payload() {
    return {
      enabled: form.enabled,
      address: form.address?.trim() || null,
      port: Number(form.port),
      username: form.username.trim(),
      host_key: form.host_key.trim(),
      timeout_seconds: Number(form.timeout_seconds),
    };
  }

  async function run(action, fn) {
    setBusy(action);
    setError('');
    setNotice('');
    try {
      await fn();
    } catch (err) {
      setError(errText(err));
    } finally {
      setBusy('');
    }
  }

  function save(event) {
    event.preventDefault();
    return run('save', async () => {
      setForm(await put(SETTINGS, payload()));
      setNotice('Настройки сохранены.');
    });
  }

  return <div>
    <PageHeader title="ИИ-парсер РД" subtitle="Подключение агента по SSH" />
    {error && <Notice kind="err">{error}</Notice>}
    {!form && !error && <Notice kind="info">Загрузка настроек…</Notice>}
    {form && <Card title="Обработка альбомов">
      <p>Перед отправкой PDF воркер проверяет ключ сервера, входит по ключу приложения и проверяет готовность агента.
        Если агент не готов, обработку выполняет стандартный парсер.</p>
      <form onSubmit={save}>
        <div className="grid cols-2">
          <Field label="IP-адрес агента" hint="IPv4 или IPv6.">
            <Input value={form.address || ''} placeholder="192.0.2.10" disabled={!!busy} required={form.enabled}
              onChange={(e) => change({ address: e.target.value })} />
          </Field>
          <Field label="Порт SSH">
            <Input type="number" min={1} max={65535} value={form.port} disabled={!!busy} required
              onChange={(e) => change({ port: e.target.value })} />
          </Field>
        </div>
        <Field label="Имя пользователя SSH">
          <Input value={form.username} placeholder="rd-agent" disabled={!!busy} required={form.enabled}
            onChange={(e) => change({ username: e.target.value })} />
        </Field>
        <Field label="Открытый SSH-ключ сервера" hint="Вставьте ключ ssh-ed25519, полученный у администратора сервера агента.">
          <Input value={form.host_key} disabled={!!busy} required={form.enabled}
            onChange={(e) => change({ host_key: e.target.value })} />
        </Field>
        {form.public_key ? <Field label="Открытый SSH-ключ приложения" hint="Добавьте его в authorized_keys пользователя на сервере агента.">
          <Input value={form.public_key} readOnly onFocus={(e) => e.target.select()} />
        </Field> : <Btn type="button" busy={busy === 'key'} disabled={!!busy}
          onClick={() => run('key', async () => {
            const { public_key } = await post(`${SETTINGS}/key`, {});
            setForm((current) => ({ ...current, public_key }));
            setNotice('SSH-ключ приложения создан.');
          })}>Создать SSH-ключ приложения</Btn>}
        <Field label="Лимит времени анализа, секунды" hint="От 10 до 600 секунд, включая передачу PDF.">
          <Input type="number" min={10} max={600} required value={form.timeout_seconds} disabled={!!busy}
            onChange={(e) => change({ timeout_seconds: e.target.value })} />
        </Field>
        <p><label><input type="checkbox" checked={form.enabled} disabled={!!busy || (!form.public_key && !form.enabled)}
          onChange={(e) => change({ enabled: e.target.checked })} /> Отправлять PDF ИИ-агенту</label></p>
        <div className="btn-row">
          <Btn type="button" busy={busy === 'check'}
            disabled={!!busy || !form.public_key || !form.address || !form.port || !form.username || !form.host_key}
            onClick={() => run('check', async () => {
              const { ready } = await post(`${SETTINGS}/check`, payload());
              if (ready) setNotice('SSH-связь подтверждена. Агент готов принять PDF.');
              else setError('Агент не готов. Проверьте адрес, порт, ключ сервера и доступ для ключа приложения.');
            })}>Проверить связь</Btn>
          <Btn type="submit" kind="primary" busy={busy === 'save'} disabled={!!busy}>Сохранить</Btn>
        </div>
        {notice && <p role="status">{notice}</p>}
      </form>
    </Card>}
  </div>;
}
