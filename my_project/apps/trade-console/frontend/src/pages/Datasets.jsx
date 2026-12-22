import { useEffect, useState } from 'react';
import { api } from '../api.js';
import DataGrid from '../components/DataGrid.jsx';
import Badge from '../components/Badge.jsx';

export default function Datasets() {
  const [rows, setRows] = useState([]);
  const [err, setErr] = useState('');
  useEffect(() => {
    api.datasets().then((d) => setRows(d.datasets)).catch((e) => setErr(e.message));
  }, []);
  const cols = [
    { key: 'exchange', label: 'صرافی' }, { key: 'symbol', label: 'نماد' },
    { key: 'file', label: 'فایل' },
    { key: 'provenance', label: 'منشأ', render: (v) => <Badge tone={v === 'VERIFIED' ? 'ok' : 'warn'}>{v}</Badge> },
    { key: 'rows_accepted', label: 'پذیرفته', type: 'num' },
    { key: 'rows_rejected', label: 'رد‌شده', type: 'num' },
    { key: 'gap_count', label: 'شکاف', type: 'num' },
    { key: 'first_iso', label: 'از' }, { key: 'last_iso', label: 'تا' },
  ];
  return (
    <section className="card">
      <div className="card-head"><h2>داده‌های validated</h2></div>
      {err && <div className="alert">{err}</div>}
      <DataGrid columns={cols} rows={rows} rowKey={(r) => r.file} />
      <p className="note">
        در حال حاضر فقط BTCUSDT 1h از Termux (UNVERIFIED) موجود است. ETHUSDT و 1m پس از دانلود و ingest اضافه می‌شوند.
      </p>
    </section>
  );
}
