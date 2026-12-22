import React, { useState } from 'react';
import { errText, request, saveBlob } from '../api';
import { useI18n } from '../i18n';
import { Btn } from './ui';

export default function RollcallPdf({ reportId, reportDate, shift }) {
  const { t } = useI18n();
  const [pdf, setPdf] = useState(null);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState('');
  const name = `tabel_nachalo_smeny_${reportDate}_${shift}.pdf`;

  const prepare = async () => {
    setBusy(true);
    setPdf(null);
    setStatus('');
    try {
      const { blob } = await request(`/api/reports/${reportId}/rollcall.pdf`, { raw: true });
      setPdf(blob);
    } catch (error) {
      setStatus(error.status === 0 ? t('rollcall.pdfOffline') : errText(error));
    } finally {
      setBusy(false);
    }
  };

  const share = async () => {
    try {
      const file = new File([pdf], name, { type: 'application/pdf' });
      if (!navigator.share || !navigator.canShare?.({ files: [file] })) {
        setStatus(t('rollcall.pdfUnsupported'));
        return;
      }
      await navigator.share({ files: [file], title: t('rollcall.pdfTitle') });
      setStatus('');
    } catch (error) {
      if (error.name !== 'AbortError') setStatus(t('rollcall.pdfShareError'));
    }
  };

  return <div>
    <div className="btn-row">
      <Btn busy={busy} onClick={prepare}>{t(pdf ? 'rollcall.pdfRefresh' : 'rollcall.pdfPrepare')}</Btn>
      {pdf && <>
        <Btn onClick={share}>{t('rollcall.pdfShare')}</Btn>
        <Btn onClick={() => saveBlob(pdf, name)}>{t('rollcall.pdfDownload')}</Btn>
      </>}
    </div>
    {pdf && <p className="small muted">{t('rollcall.pdfReady')}</p>}
    {status && <p className="small" role="status">{status}</p>}
  </div>;
}
