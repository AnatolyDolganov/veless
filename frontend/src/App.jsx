/* Маршрутизация и защита по ролям.
 *
 * Прораб не видит дашборд: после входа попадает сразу в «Ежедневный отчёт».
 * Офисные экраны закрыты прорабу (403), администрирование — только admin.
 */
import React, { useState } from 'react';
import { BrowserRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import { AppProvider, useApp, useToast } from './store';
import { I18nProvider, useI18n } from './i18n';
import Layout from './components/Layout';
import { useMobileWorkflow } from './components/mobileWorkflow';
import { Btn, Field, Input, Modal, Notice, Toasts } from './components/ui';
import { post, errText } from './api';

import Login from './pages/Login';
import DailyReport from './pages/DailyReport';
import ReportsList from './pages/ReportsList';
import ReportDetail from './pages/ReportDetail';
import FactsJournal from './pages/FactsJournal';
import FactDetail from './pages/FactDetail';
import Headcount from './pages/Headcount';
import DailyHeadcount from './pages/DailyHeadcount';
import WorkersTimesheet from './pages/WorkersTimesheet';
import Structure, { AlbumPage } from './pages/Structure';
import Concrete from './pages/Concrete';
import Rebar from './pages/Rebar';
import ShopMyDay from './pages/ShopMyDay';
import Dashboard from './pages/Dashboard';
import Progress from './pages/Progress';
import ReportsCenter from './pages/ReportsCenter';
import Refs from './pages/Refs';
import ImportExcel from './pages/ImportExcel';
import RdReview from './pages/RdReview';
import Users from './pages/Users';
import Audit from './pages/Audit';
import Phase2 from './pages/Phase2';
import Profile from './pages/Profile';
import NotFound from './pages/NotFound';
import AccessRoles from './pages/AccessRoles';
import Branding from './pages/Branding';
import RdAiParserSettings from './pages/RdAiParserSettings';
import { BuiltinPageView, CustomPageIndex, CustomPageView, PageBuilder } from './pages/CustomPages';
import { canOpenPage, normalizePagePath } from './pageAccess';

export function Require({ admin, configurable, children }) {
  const app = useApp();
  const { t } = useI18n();
  const loc = useLocation();
  if (!app.user) return <Navigate to="/login" replace state={{ from: loc.pathname }} />;
  const path = normalizePagePath(loc.pathname);
  const rules = app.access?.page_modes;
  if (admin ? app.actionRole !== "admin" : !configurable && !canOpenPage(app.role, rules, path)) {
    return (
      <Notice kind="err" title={t('access.denied')}>{t('access.roleDenied')}</Notice>
    );
  }
  if (!admin && !configurable && app.access?.layouts?.[path]) {
    return <BuiltinPageView path={path}>{children}</BuiltinPageView>;
  }
  return children;
}

/* Принудительная смена пароля при первом входе (bootstrap-админ DEMO_USERS=0):
 * модальное окно нельзя закрыть, пока пароль не изменён. */
function ForcePassword() {
  const app = useApp();
  const { t } = useI18n();
  const { toast } = useToast();
  const [cur, setCur] = useState('');
  const [np, setNp] = useState('');
  const [np2, setNp2] = useState('');
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    if (np.length < 6) { toast(t('password.tooShort'), 'err'); return; }
    if (np !== np2) { toast(t('password.mismatch'), 'err'); return; }
    setBusy(true);
    try {
      await post('/api/auth/change-password', { current_password: cur, new_password: np });
      app.endSession();
      toast(t('password.changed'), 'ok');
    } catch (e) { toast(errText(e), 'err', 8000); } finally { setBusy(false); }
  };
  return (
    <Modal open onClose={() => {}} narrow title={t('password.required')}>
      <Notice kind="warn">{t('password.temporaryNotice')}</Notice>
      <Field label={t('password.currentTemporary')}>
        <Input type="password" value={cur} autoComplete="current-password"
          onChange={(e) => setCur(e.target.value)} />
      </Field>
      <Field label={t('password.newMin')}>
        <Input type="password" value={np} autoComplete="new-password"
          onChange={(e) => setNp(e.target.value)} />
      </Field>
      <Field label={t('password.repeat')}>
        <Input type="password" value={np2} autoComplete="new-password"
          onChange={(e) => setNp2(e.target.value)} />
      </Field>
      <div className="btn-row" style={{ justifyContent: 'flex-end' }}>
        <Btn kind="primary" busy={busy} disabled={!np || !np2} onClick={submit}>
          {t('password.change')}
        </Btn>
      </div>
    </Modal>
  );
}

function BootMessage() {
  const { t } = useI18n();
  return <div className="boot"><span className="spinner" /> {t('profile.loading')}</div>;
}

function Shell() {
  const app = useApp();
  const mobile = useMobileWorkflow();
  if (app.booting) {
    return <I18nProvider lang={app.lang}><BootMessage /></I18nProvider>;
  }
  const shopForeman = app.role === 'reinforcement' || (mobile && (app.user?.is_shop_foreman ?? String(app.user?.code || '').startsWith('ЦЕХ')));
  const shopWorkflow = shopForeman && app.can.foreman
    && ['/daily-report', '/shop/my-day'].every((path) => canOpenPage(app.role, app.access?.page_modes, path));
  const preferred = app.user?.landing || (app.can.foreman ? '/daily-report' : '/dashboard');
  const hasPages = !!app.access?.pages?.length;
  const landing = app.access?.landing || (canOpenPage(app.role, app.access?.page_modes, preferred) ? preferred
      : hasPages ? '/pages' : '/profile');
  return (
    <I18nProvider lang={app.lang} onLangChange={app.setLang}>
      <Routes>
        <Route path="/login" element={(app.token
          ? <Navigate to={landing} replace />
          : <Login />)} />
        <Route element={app.token ? <Layout /> : <Navigate to="/login" replace />}>
          <Route path="/" element={<Navigate to={landing} replace />} />
          <Route path="/daily-report" element={<Require><DailyReport shopWorkflow={shopWorkflow} /></Require>} />
          <Route path="/reports" element={<Require><ReportsList /></Require>} />
          <Route path="/reports/:rid" element={<Require><ReportDetail /></Require>} />
          <Route path="/facts" element={<Require><FactsJournal /></Require>} />
          <Route path="/facts/:fid" element={<Require><FactDetail /></Require>} />
          <Route path="/shop/my-day" element={<Require>{shopWorkflow ? <DailyReport shopWorkflow /> : <ShopMyDay />}</Require>} />
          <Route path="/dashboard" element={<Require><Dashboard /></Require>} />
          <Route path="/progress" element={<Require><Progress /></Require>} />
          <Route path="/headcount" element={<Require><Headcount /></Require>} />
          <Route path="/daily-headcount" element={<Require><DailyHeadcount /></Require>} />
          <Route path="/timesheet" element={<Require><WorkersTimesheet /></Require>} />
          <Route path="/structure" element={<Require><Structure /></Require>} />
          <Route path="/structure/albums/:albumId/:section?" element={<Require><AlbumPage /></Require>} />
          <Route path="/work-places" element={<Navigate to="/structure" replace />} />
          <Route path="/concrete" element={<Require><Concrete /></Require>} />
          <Route path="/rebar" element={<Require><Rebar /></Require>} />
          <Route path="/reports-center" element={<Require><ReportsCenter /></Require>} />
          <Route path="/refs" element={<Require><Refs /></Require>} />
          <Route path="/rd" element={<Require><RdReview /></Require>} />
          <Route path="/import" element={<Require><ImportExcel /></Require>} />
          <Route path="/users" element={<Require><Users /></Require>} />
          <Route path="/audit" element={<Require><Audit /></Require>} />
          <Route path="/phase2" element={<Require><Phase2 /></Require>} />
          <Route path="/admin/access" element={<Require admin><AccessRoles /></Require>} />
          <Route path="/admin/pages" element={<Require admin><PageBuilder /></Require>} />
          <Route path="/admin/branding" element={<Require admin><Branding /></Require>} />
          <Route path="/admin/rd-ai-parser" element={<Require admin><RdAiParserSettings /></Require>} />
          <Route path="/pages" element={<Require configurable><CustomPageIndex /></Require>} />
          <Route path="/pages/:slug" element={<Require configurable><CustomPageView /></Require>} />
          <Route path="/profile" element={<Require><Profile /></Require>} />
          <Route path="*" element={<NotFound />} />
        </Route>
      </Routes>
      {app.user && app.user.must_change_password && <ForcePassword />}
      <Toasts />
    </I18nProvider>
  );
}

export default function App() {
  return (
    <BrowserRouter>
      <AppProvider>
        <Shell />
      </AppProvider>
    </BrowserRouter>
  );
}
