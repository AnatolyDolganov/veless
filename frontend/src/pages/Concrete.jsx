/* Свод по бетону (п. 8): конструкции и объёмы по альбомам/секциям, уложено
 * (считается из фактов по «бетонным» видам работ), остаток, процент. */
import { Translate } from '../i18n';
import React, { useState } from 'react';
import { download, get, nf, post, errText } from '../api';
import { useApp, useLoad, useToast } from '../store';
import SpecialtyPlanForm from '../components/SpecialtyPlanForm';
import { WorkLocation, placeValue } from '../components/WorkLocation';
import {
  Badge, Bar, Btn, Card, Check, Field, Input, Kpi, Loading, Notice, PageHeader,
  Select, Table,
} from '../components/ui';

export default function Concrete() {
  const app = useApp();
  const { toast } = useToast();
  const [by, setBy] = useState('album');
  const [place, setPlace] = useState({});
  const [search, setSearch] = useState('');
  const [onlyIncomplete, setOnlyIncomplete] = useState(false);
  const [busy, setBusy] = useState(false);
  const [planForm, setPlanForm] = useState(false);

  const summary = useLoad(() => get('/api/concrete/summary', { by }), [by]);
  const list = useLoad(() => get('/api/concrete', {
    ...place, search, only_incomplete: onlyIncomplete || undefined,
    limit: 2000,
  }), [place, search, onlyIncomplete]);

  const run = async (path, okText) => {
    setBusy(true);
    try {
      const r = await post(path, {});
      toast(`${okText}: ${JSON.stringify(r).slice(0, 180)}`, 'ok', 7000);
      summary.reload(); list.reload();
    } catch (e) { toast(errText(e), 'err', 8000); } finally { setBusy(false); }
  };

  const exportXlsx = () => download('/api/concrete/export', { ...place, search, only_incomplete: onlyIncomplete || undefined }, 'svod-beton.xlsx')
    .then((n) => toast(`Сохранено: ${n}`, 'ok')).catch((e) => toast(errText(e), 'err'));

  const s = summary.data;
  const l = list.data;
  const items = (l && l.items) || [];

  return (
    <div>
      <PageHeader title="Свод по бетону"
        subtitle={s ? `${s.totals.structures} конструкций · ${s.totals.works} работ · ${nf(s.totals.volume, 2)} м³ по РД` : ''}
        right={(
          <>
            <Btn kind="ghost" icon="⟳" onClick={() => { summary.reload(); list.reload(); }}><Translate id="common.refresh" /></Btn>
            <Btn icon="⬇" onClick={exportXlsx}>Выгрузить Excel</Btn>
            {app.can.editRefs && <Btn kind="ghost" busy={busy} onClick={() => run('/api/concrete/recalc', 'Пересчёт выполнен')}>Пересчитать</Btn>}
            {app.can.admin && <Btn kind="ghost" busy={busy} onClick={() => run('/api/concrete/reload', 'Свод перезагружен из файла')}>Перезагрузить из XLSX</Btn>}
          </>
        )} />

      {s && (
        <div className="grid cols-4" style={{ marginBottom: 12 }}>
          <Kpi label="Объём работ по РД" value={`${nf(s.totals.volume, 1)} м³`} sub={`${s.totals.structures} конструкций`} />
          <Kpi label="Уложено" value={`${nf(s.totals.poured, 1)} м³`} kind={s.totals.poured ? 'ok' : 'warn'}
            sub="подтверждённый Excel и веб-факты" />
          <Kpi label="Остаток" value={s.totals.remaining == null ? '—' : `${nf(s.totals.remaining, 1)} м³`} />
          <Kpi label="Готовность" value={s.totals.percent == null ? '—' : `${nf(s.totals.percent, 1)} %`}
            kind={s.totals.percent >= 100 ? 'ok' : (s.totals.percent > 0 ? 'warn' : undefined)} />
        </div>
      )}

      {s?.unallocated > 0 && (
        <Notice kind="warn" title="Бетон без распределения по конструкциям">
          {nf(s.unallocated, 2)} м³ веб-факта нельзя однозначно отнести к конструкциям свода.
        </Notice>
      )}
      <Card title="Разбивка по всему проекту" flat
        right={(
          <Select value={by} style={{ width: 190 }} onChange={(e) => setBy(e.target.value)}
            options={[{ id: 'album', title: 'По альбомам РД' }, { id: 'section', title: 'По секциям' }]} />
        )}>
        {summary.loading ? <Loading /> : (
          <Table compact rows={(s && s.items) || []} empty={<Translate id="common.empty" />} columns={[
            { key: 'title', title: by === 'album' ? 'Альбом РД' : 'Секция' },
            { key: 'structures', title: 'Конструкций', num: true },
            { key: 'works', title: 'Работ', num: true },
            { key: 'volume', title: 'Объём работ по РД (м³)', num: true, render: (r) => nf(r.volume, 2) },
            { key: 'poured', title: 'Уложено, м³', num: true, render: (r) => nf(r.poured, 2) },
            { key: 'remaining', title: 'Остаток, м³', num: true, render: (r) => r.remaining == null ? '—' : nf(r.remaining, 2) },
            { key: 'percent', title: '%', num: true, render: (r) => r.percent == null ? '—' : (
              <div style={{ minWidth: 90 }}>
                <div>{nf(r.percent, 1)} %</div>
                <Bar value={r.percent} kind={r.percent >= 100 ? 'ok' : 'warn'} />
              </div>
            ) },
          ]} total={{ title: 'Итого', structures: s && s.totals.structures, works: s && s.totals.works,
            volume: s && nf(s.totals.volume, 2), poured: s && nf(s.totals.poured, 2),
            remaining: s?.totals.remaining == null ? '—' : nf(s.totals.remaining, 2),
            percent: s?.totals.percent == null ? '—' : `${nf(s.totals.percent, 1)} %` }} />
        )}
      </Card>

      <Card title="Конструкции" subtitle="Марки бетона, объёмы и прогресс по каждой конструкции"
        right={app.can.editRefs && <Btn icon="+" onClick={() => setPlanForm(true)}>Добавить конструкцию или бетон</Btn>}>
        <div className="filters">
          <Field label="Ветка древа объекта">
            <WorkLocation filter value={placeValue(place)} onChange={setPlace} />
          </Field>
          <Field label={<Translate id="common.search" />} className="grow">
            <Input value={search} placeholder="Название, элемент, марка, шифр (в т.ч. прежний)"
              onChange={(e) => { setSearch(e.target.value); }} />
          </Field>
          <Field label=" ">
            <Check label="Только незавершённые" checked={onlyIncomplete}
              onChange={(e) => { setOnlyIncomplete(e.target.checked); }} />
          </Field>
        </div>

        {list.loading ? <Loading /> : (
          <>
            <Table compact rows={items} empty="Конструкций по фильтрам нет" columns={[
              { key: 'work_place_path', title: 'Место работ', render: (r) => r.work_place_path || r.album_code || '—' },
              { key: 'name', title: 'Конструкция' },
              { key: 'element', title: 'Элемент', render: (r) => r.element || '—' },
              { key: 'mark', title: 'Марка бетона', render: (r) => r.mark || '—' },
              { key: 'volume', title: 'Объём работ по РД (м³)', num: true, render: (r) => r.volume == null ? '—' : nf(r.volume, 2) },
              { key: 'works_count', title: 'Работ', num: true },
              { key: 'poured_volume', title: 'Уложено, м³', num: true, render: (r) => nf(r.poured_volume, 2) },
              { key: 'remaining', title: 'Остаток, м³', num: true, render: (r) =>
                r.overlap ? 'Пересечение с вебом' : r.remaining == null ? '—' : nf(r.remaining, 2) },
              { key: 'percent', title: '%', num: true, render: (r) => r.percent == null ? '—' : (
                <div style={{ minWidth: 84 }}>
                  <div>{nf(r.percent, 1)} %</div>
                  <Bar value={r.percent} kind={r.percent >= 100 ? 'ok' : 'warn'} />
                </div>
              ) },
              { key: 'source', title: 'Источник', cls: 'detailed', render: (r) => <Badge>{r.source}</Badge> },
            ]} />
            <div className="muted tiny" style={{ marginTop: 6 }}>Показано конструкций: {items.length}</div>
            {l && l.totals && (
              <div className="muted small" style={{ marginTop: 6 }}>
                По выборке: {nf(l.totals.volume, 2)} м³ · уложено {nf(l.totals.poured, 2)} м³ · работ {l.totals.works}
              </div>
            )}
          </>
        )}
      </Card>
      {planForm && <SpecialtyPlanForm specialty="concrete" initialPlace={place} onClose={() => setPlanForm(false)}
        onSaved={(aid, material) => {
          setPlanForm(false);
          if (material) { setPlace({ album_id: aid }); setSearch(''); setOnlyIncomplete(false); }
          summary.reload(); list.reload();
          toast(material ? 'Объём работ по РД сохранён' : 'Конструкция добавлена в альбом РД', 'ok');
        }} />}
    </div>
  );
}
