import React, { useEffect, useState } from 'react';
import { put, errText } from '../api';
import { useApp, useToast } from '../store';
import { Btn, Card, Field, Input, Notice, PageHeader } from '../components/ui';

export default function Branding() {
  const app = useApp();
  const { toast } = useToast();
  const [form, setForm] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (app.branding) setForm((current) => current || { ...app.branding });
  }, [app.branding]);

  const save = async (event) => {
    event.preventDefault();
    setBusy(true);
    try {
      const result = await put('/api/admin/branding', {
        title: form.title, short_title: form.short_title, revision: form.revision,
      });
      app.applyBranding(result);
      setForm({ ...result });
      toast('Названия сохранены', 'ok');
    } catch (error) { toast(errText(error), 'err', 8000); }
    finally { setBusy(false); }
  };

  return <div>
    <PageHeader title="Название объекта" subtitle="Названия в оформлении приложения" />
    {!form ? <Notice kind="info">Загрузка названий. При отсутствии связи настройки недоступны.</Notice> :
      <Card title="Названия для пользователей">
        <form onSubmit={save}>
          <Field label="Название на странице входа" hint="Отображается до входа в систему.">
            <Input value={form.title} maxLength={255} required onChange={(e) => setForm({ ...form, title: e.target.value })} />
          </Field>
          <Field label="Название в боковом меню" hint="Отображается на страницах приложения после входа.">
            <Input value={form.short_title} maxLength={255} required onChange={(e) => setForm({ ...form, short_title: e.target.value })} />
          </Field>
          <p className="muted small">Названия отображаются одинаково на всех языках. Данные объекта и отчётов не изменяются.</p>
          <Btn type="submit" kind="primary" busy={busy} disabled={!form.title.trim() || !form.short_title.trim()}>Сохранить</Btn>
        </form>
      </Card>}
  </div>;
}
