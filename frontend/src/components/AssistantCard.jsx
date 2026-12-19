import { Translate } from '../i18n';
import { ActionSteps, RecordPages } from './mobileWorkflow';
/* Виртуальный помощник (этап 1): карточка персонального брифинга.
 * Детерминированные подсказки сценария роли (см. docs/AI_ASSISTANT.md):
 * напоминания, сверки отчёта, несоответствия цеха, приоритеты очереди,
 * дайджесты. Действия — переход/вкладка/примечание записи цеха;
 * обратная связь «полезно/не полезно» уходит в assistant_events. */
import React, { useCallback, useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { get, patch, post, errText } from '../api';
import { useApp } from '../store';
import { Btn, Card, Modal, Area, Notice } from './ui';

const SEV_COLOR = { err: 'var(--err)', warn: 'var(--warn)', ok: 'var(--ok)', info: 'var(--info)' };
export default function AssistantCard({ onNavigate }) {
  const app = useApp();
  const nav = useNavigate();
  const loc = useLocation();
  const [data, setData] = useState(null);
  const [rating, setRating] = useState(null);
  const [ratingErr, setRatingErr] = useState(null);
  const [noteFor, setNoteFor] = useState(null);
  const [noteText, setNoteText] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const [qa, setQa] = useState([]);
  const [q, setQ] = useState('');
  const [asking, setAsking] = useState(false);
  const [askErr, setAskErr] = useState(null);

  const load = useCallback(() => {
    get('/api/assistant/briefing')
      .then((d) => { setData(d); setErr(null); })
      .catch(() => setData(null));   // помощник деградирует молча
    // eslint-disable-next-line
  }, [app.user && app.user.id, app.actionRole]);

  useEffect(() => { load(); }, [load, loc.pathname]);

  const askAvailable = !!(data && data.ask_available);
  useEffect(() => {
    if (!askAvailable) { setQa([]); return; }
    get('/api/assistant/chat?limit=4')
      .then((d) => setQa(d.items || []))
      .catch(() => setQa([]));   // деградация молча, как и вся карточка
    // eslint-disable-next-line
  }, [askAvailable]);

  const askQ = () => {
    const question = q.trim();
    if (!question || asking) return;
    setAsking(true); setAskErr(null);
    post('/api/assistant/ask', { question })
      .then((d) => {
        setQa((p) => [{ id: d.id, question, answer: d.answer, ok: true }, ...p].slice(0, 4));
        setQ('');
      })
      .catch((e) => setAskErr(/llm|503/i.test(errText(e))
        ? 'Вопросы к данным сейчас недоступны (модель не подключена или офлайн).'
        : errText(e)))
      .finally(() => setAsking(false));
  };

  if (!app.user || !data || !data.items) return null;

  if (!data.items.length && !askAvailable) return null;

  const rate = async (item, accepted) => {
    setRating(item.key);
    setRatingErr(null);
    try {
      await post('/api/assistant/feedback', {
        item_key: item.key, accepted, version: item.version,
        target: item.action && item.action.record_id ? String(item.action.record_id) : null,
      });
      setData((current) => current?.scenario === data.scenario
        ? { ...current, items: current.items.filter((hint) =>
          hint.key !== item.key || hint.version !== item.version) }
        : current);
    } catch {
      setRatingErr('Не удалось сохранить оценку. Попробуйте ещё раз.');
    } finally {
      setRating(null);
    }
  };

  const act = (item) => {
    const a = item.action;
    if (!a) return;
    if (a.type === 'note_record') { setNoteFor(item); setNoteText(''); return; }
    onNavigate?.();
    if (a.type === 'goto_tab') { nav(`${a.to}?tab=${a.tab}`); return; }
    nav(a.to);
  };

  const saveNote = async () => {
    if (!noteFor) return;
    setBusy(true);
    try {
      await patch(`/api/shop/records/${noteFor.action.record_id}`, { note: noteText.trim() || null });
      setNoteFor(null);
      load();
    } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };

  return (
    <div style={{ marginBottom: 12 }}>
    <Card title={`Помощник · ${data.title}`} subtitle="Подсказки по вашим данным — детерминированные проверки">
      <ActionSteps>
      {ratingErr && <Notice kind="err">{ratingErr}</Notice>}
      <div className="stack">
        <RecordPages items={data.items} itemKey={(x) => x.key} render={(x) => (
          <div key={x.key} style={{ display: 'flex', gap: 10, alignItems: 'flex-start' }}>
            <span aria-hidden="true" style={{
              width: 10, height: 10, borderRadius: '50%', marginTop: 5, flex: '0 0 auto',
              background: SEV_COLOR[x.severity] || SEV_COLOR.info,
            }} />
            <div style={{ flex: 1 }}>
              <b>{x.title}</b>
              <div className="small muted">{x.detail}</div>
            </div>
            <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', justifyContent: 'flex-end' }}>
              <button type="button" className="btn sm ghost" title="Подсказка полезна"
                disabled={rating !== null} onClick={() => rate(x, true)}>✓</button>
              <button type="button" className="btn sm ghost" title="Подсказка не нужна"
                disabled={rating !== null} onClick={() => rate(x, false)}>✕</button>
              {x.action && (
                <Btn sm kind={x.severity === 'err' ? 'primary' : 'ghost'} onClick={() => act(x)}>
                  {x.action.type === 'note_record' ? 'Причина' : 'Перейти'}
                </Btn>
              )}
            </div>
          </div>
        )} />
      </div>
      {askAvailable && (
        <div style={{ marginTop: 12, paddingTop: 10, borderTop: '1px solid var(--line, rgba(127,127,127,.35))' }}>
          <b>Вопросы к данным</b>
          <div className="small muted" style={{ margin: '4px 0 8px' }}>
            Помощник отвечает по агрегатам в ваших правах; персональные данные
            в контекст не попадают. Модель не подписывает и не отправляет отчёты.
          </div>
          <RecordPages items={qa} render={(x) => (
            <div key={x.id} style={{ marginBottom: 8 }}>
              <div className="small"><b>В:</b> {x.question}</div>
              <div className="small muted">
                {x.ok ? x.answer : 'Модель недоступна — попробуйте позже.'}
              </div>
            </div>
          )} />
          <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
            <div style={{ flex: 1 }}>
              <Area value={q} onChange={(e) => setQ(e.target.value)}
                placeholder="Например: сколько отчётов в очереди и что по арматуре?" />
            </div>
            <Btn kind="primary" busy={asking} onClick={askQ}>
              {asking ? 'Думает…' : 'Спросить'}
            </Btn>
          </div>
          {askErr && <div className="small muted" style={{ marginTop: 6 }}>{askErr}</div>}
        </div>
      )}
      </ActionSteps>
      <Modal steps open={!!noteFor} title="Причина несоответствия" onClose={() => setNoteFor(null)}
          footer={<>
            <Btn kind="ghost" onClick={() => setNoteFor(null)}><Translate id="common.cancel" /></Btn>
            <Btn kind="primary" busy={busy} onClick={saveNote}>Сохранить причину</Btn>
          </>}>
          {noteFor && (
            <div>
              {err && <Notice kind="err">{err}</Notice>}
              <div className="small muted" style={{ marginBottom: 8 }}>{noteFor.title}: {noteFor.detail}</div>
              <Area value={noteText} onChange={(e) => setNoteText(e.target.value)}
                placeholder="Например: обрезь/замена диаметра/ошибка РД — поясните расхождение" />
            </div>
          )}
      </Modal>
    </Card>
    </div>
  );
}
