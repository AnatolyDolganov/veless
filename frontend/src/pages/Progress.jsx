import { Translate } from '../i18n';
import React, { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { get, nf, shiftIso, todayIso, errText } from '../api';
import { useLoad } from '../store';
import { Btn, Card, DateInput, Field, Input, Kpi, Loading, Notice, PageHeader, Select, Table, Bar } from '../components/ui';
import GroupedWorkTable from '../components/GroupedWorkTable';
import { normalizeWorkRows, summarizeByCategoryAndUnit } from '../components/groupedWorkRows';

export default function Progress() {
  const [from, setFrom] = useState(shiftIso(-30));
  const [to, setTo] = useState(todayIso());
  const [fSection, setFSection] = useState('');
  const [fCategory, setFCategory] = useState('');
  const [fType, setFType] = useState('');
  const [fAlbum, setFAlbum] = useState('');
  const [fQ, setFQ] = useState('');
  const prog = useLoad(() => get('/api/dashboard/progress', { date_from: from, date_to: to }), [from, to]);

  const rdRows = prog.data?.rd_work || [];
  const normalized = useMemo(() => normalizeWorkRows(rdRows), [rdRows]);

  const options = useMemo(() => {
    const uniq = (arr) => Array.from(new Map(arr.filter(([id]) => id != null && id !== '').map(([id, label]) => [String(id), label])).entries())
      .map(([id, label]) => ({ id, title: label }))
      .sort((a, b) => String(a.title).localeCompare(String(b.title), 'ru'));
    return {
      sections: uniq(normalized.map((r) => [r.sectionId || r.section, r.section])),
      categories: uniq(normalized.map((r) => [r.categoryId || r.categoryName, r.categoryName])),
      types: uniq(normalized.map((r) => [r.typeId || r.typeName, r.typeName])),
      albums: uniq(normalized.map((r) => [r.albumId || r.album, r.album])),
    };
  }, [normalized]);

  const filteredRows = useMemo(() => {
    const needle = fQ.trim().toLowerCase();
    return rdRows.filter((r) => {
      if (fSection && String(r.sectionId || r.section) !== String(fSection)) return false;
      if (fCategory && String(r.work_type_category_id || r.work_type_category) !== String(fCategory)) return false;
      if (fType && String(r.construction_type_id || r.construction_type || 'Без типа') !== String(fType)) return false;
      if (fAlbum && String(r.album_id || r.album) !== String(fAlbum)) return false;
      if (needle) {
        const hay = `${r.album || ''} ${r.work_type || ''} ${r.construction || ''} ${r.location_label || ''} ${r.construction_type || ''}`.toLowerCase();
        if (!hay.includes(needle)) return false;
      }
      return true;
    });
  }, [rdRows, fSection, fCategory, fType, fAlbum, fQ]);

  if (prog.loading) return <Loading />;
  if (prog.error) return <Notice kind="err">{errText(prog.error)}</Notice>;
  const p = prog.data || {};
  const rb = p.rebar || {};
  const sh = p.shop || {};
  const catKpi = summarizeByCategoryAndUnit(filteredRows).slice(0, 12);
  const selectedSectionLabel = fSection ? (options.sections.find((s) => String(s.id) === String(fSection))?.title) : '';
  const albumsBottom = (p.albums || []).filter((a) => !selectedSectionLabel || a.section === selectedSectionLabel);
  const clearFilters = () => { setFSection(''); setFCategory(''); setFType(''); setFAlbum(''); setFQ(''); };
  const hasFilter = !!(fSection || fCategory || fType || fAlbum || fQ);

  return (
    <div>
      <PageHeader title="Прогресс объекта" subtitle="Прогресс по РД и выполненным работам по категориям"
        right={(
          <>
            <Btn kind="ghost" icon="⟳" onClick={prog.reload}><Translate id="common.refresh" /></Btn>
            <Link className="btn" to="/reports-center">Центр отчётов</Link>
          </>
        )} />

      <Card title="Выполнение работ" subtitle="Группировка: категория работ → тип конструкции → семейство марки → марка; работы без марки — по месту"
        right={hasFilter && <Btn sm kind="ghost" onClick={clearFilters}>Сбросить фильтры</Btn>}>
        <div className="filters" style={{ flexWrap: 'wrap', marginBottom: 12 }}>
          <Field label="Секция">
            <Select value={fSection} placeholder="Все секции" onChange={(e) => setFSection(e.target.value)} options={options.sections} />
          </Field>
          <Field label="Категория работ">
            <Select value={fCategory} placeholder="Все категории" onChange={(e) => setFCategory(e.target.value)} options={options.categories} />
          </Field>
          <Field label="Тип конструкции">
            <Select value={fType} placeholder="Все типы" onChange={(e) => setFType(e.target.value)} options={options.types} />
          </Field>
          <Field label="Альбом РД (источник)">
            <Select value={fAlbum} placeholder="Все альбомы" onChange={(e) => setFAlbum(e.target.value)} options={options.albums} />
          </Field>
          <Field label="Поиск (марка, работа, место)" className="grow">
            <Input value={fQ} onChange={(e) => setFQ(e.target.value)} placeholder="Бм2, подготовка, помещение…" />
          </Field>
        </div>

        {catKpi.length > 0 && (
          <div className="grid cols-4" style={{ marginBottom: 14 }}>
            {catKpi.map((k) => (
              <Kpi key={k.key} label={`${k.categoryName}${k.unit ? `, ${k.unit}` : ''}`}
                value={`${nf(k.fact, 1)} / ${nf(k.plan, 1)}`}
                sub={`Остаток ${nf(k.remaining, 1)} · ${k.percent != null ? `${nf(k.percent, 1)} %` : '—'}`}
                kind={k.percent != null && k.percent >= 100 ? 'ok' : undefined} />
            ))}
          </div>
        )}

        <GroupedWorkTable rows={filteredRows} showAlbum showPlace
          empty="В ведомостях РД и журнале нет работ по выбранным фильтрам" />
      </Card>

      <div className="tiny muted" style={{ margin: '8px 0 6px', fontWeight: 650 }}>Специализированные контуры: арматура и цех (за всё время)</div>
      <div className="grid cols-5" style={{ marginBottom: 12 }}>
        <Kpi label="Арматура: объём работ по РД" value={`${nf(rb.planned, 1)} кг`} />
        <Kpi label="Изготовлено" value={`${nf(rb.manufactured, 1)} кг`} kind="info"
          sub={`${nf(rb.manufacture_readiness, 2)} % объёма по РД`} />
        <Kpi label="Смонтировано" value={`${nf(rb.installed, 1)} кг`} kind="ok"
          sub={`${nf(rb.readiness, 2)} % объёма по РД`} />
        <Kpi label="Остаток монтажа по РД" value={`${nf(rb.remaining, 1)} кг`} kind="warn" />
        <Kpi label="Цех" value={`${nf(sh.weight, 1)} кг`} sub={`${sh.records} записей`} />
      </div>

      <Card title="Изготовление в цехе за период">
        <div className="row">
          <label>С <DateInput value={from} onChange={(e) => setFrom(e.target.value)} /></label>
          <label>По <DateInput value={to} onChange={(e) => setTo(e.target.value)} /></label>
          <strong>{nf(sh.period_weight, 1)} кг</strong>
        </div>
      </Card>

      <Card title="Альбомы РД: армирование и бетон"
        subtitle={selectedSectionLabel ? `Фильтр по секции: ${selectedSectionLabel}` : undefined}>
        <Table compact rows={albumsBottom} empty={<Translate id="common.empty" />} columns={[
          { key: 'album', title: 'Альбом' },
          { key: 'name', title: 'Название' },
          { key: 'section', title: 'Секция' },
          { key: 'rebar_planned', title: 'Арматура: объём работ по РД (кг)', num: true, render: (r) => nf(r.rebar_planned, 1) },
          { key: 'rebar_manufactured', title: 'изготовлено', num: true, render: (r) => nf(r.rebar_manufactured, 1) },
          { key: 'rebar_installed', title: 'смонтировано', num: true, render: (r) => nf(r.installed !== undefined ? r.installed : r.rebar_installed, 1) },
          { key: 'rebar_percent', title: '%', num: true, render: (r) => nf(r.rebar_percent, 1) },
          { key: 'concrete_volume', title: 'Бетон: объём работ по РД (м³)', num: true, render: (r) => nf(r.concrete_volume, 1) },
          { key: 'concrete_poured', title: 'уложено, м³', num: true, render: (r) => nf(r.concrete_poured, 1) },
          { key: 'concrete_percent', title: '%', num: true, render: (r) => (
            <div style={{ minWidth: 86 }}>
              <div>{nf(r.concrete_percent, 1)} %</div><Bar value={r.concrete_percent} kind={r.concrete_percent >= 100 ? 'ok' : 'warn'} />
            </div>
          ) },
        ]} />
      </Card>

    </div>
  );
}
