import { useEffect, useState } from 'react';
import { api } from '../api.js';
import DataGrid from '../components/DataGrid.jsx';
import Badge from '../components/Badge.jsx';

export default function Brains() {
  const [rows, setRows] = useState([]);
  const [err, setErr] = useState('');
  useEffect(() => {
    api.brains().then((d) => setRows(d.checkpoints.map((c) => ({
      brain: c.brain, exchange: c.exchange, status: c.status, live: c.live_trading ? 'ON' : 'OFF',
      threshold: c.threshold, oos_trades: c.oos.trades, oos_mean: c.oos.mean_net_pct,
      oos_base: c.oos.baseline_always_long_mean_net_pct, oos_win: c.oos.win_rate,
      sha: c.data_sha256.slice(0, 12), format: c.format, created: c.created_at,
    })))).catch((e) => setErr(e.message));
  }, []);
  const cols = [
    { key: 'brain', label: 'مغز' }, { key: 'exchange', label: 'صرافی' },
    { key: 'status', label: 'وضعیت', render: (v) => <Badge tone="muted">{v}</Badge> },
    { key: 'live', label: 'live' },
    { key: 'threshold', label: 'آستانه', type: 'num' },
    { key: 'oos_trades', label: 'OOS معاملات', type: 'num' },
    { key: 'oos_mean', label: 'OOS میانگین خالص٪', type: 'num' },
    { key: 'oos_base', label: 'baseline٪', type: 'num' },
    { key: 'oos_win', label: 'OOS برد', type: 'num' },
    { key: 'sha', label: 'hash داده' }, { key: 'format', label: 'قالب' }, { key: 'created', label: 'ساخت' },
  ];
  return (
    <section className="card">
      <div className="card-head"><h2>مغزها (checkpoint)</h2><Badge tone="muted">قالب JSON · بارگذاری فقط با hash</Badge></div>
      {err && <div className="alert">{err}</div>}
      <DataGrid columns={cols} rows={rows} rowKey={(r) => r.brain} />
      <p className="note">
        هر checkpoint فقط با hash داده‌ی منبع و hash کانفیگ بارگذاری می‌شود. وضعیت PAPER_ONLY است و live روشن نیست.
      </p>
    </section>
  );
}
