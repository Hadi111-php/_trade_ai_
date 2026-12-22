import { useEffect, useMemo, useState } from 'react';
import { api } from '../api.js';
import DataGrid from '../components/DataGrid.jsx';
import Badge from '../components/Badge.jsx';

export default function Trades() {
  const [rows, setRows] = useState([]);
  const [err, setErr] = useState('');
  useEffect(() => {
    Promise.all([api.trades('brain1_bybit'), api.trades('brain2_bitunix')])
      .then(([a, b]) => setRows([...a.trades.map((t) => ({ ...t, brain: 'مغز ۱ Bybit' })),
                                 ...b.trades.map((t) => ({ ...t, brain: 'مغز ۲ Bitunix' }))]))
      .catch((e) => setErr(e.message));
  }, []);
  const data = useMemo(() => rows.map((t) => ({
    ...t, id: t.id, entry_iso: new Date(t.entry_ts).toISOString().slice(0, 16).replace('T', ' '),
    exit_iso: new Date(t.exit_ts).toISOString().slice(0, 16).replace('T', ' '),
  })), [rows]);
  const cols = [
    { key: 'brain', label: 'مغز' },
    { key: 'side', label: 'جهت', render: (v) => <Badge tone={v === 'LONG' ? 'buy' : 'sell'}>{v}</Badge> },
    { key: 'entry_iso', label: 'ورود (UTC)' }, { key: 'exit_iso', label: 'خروج (UTC)' },
    { key: 'entry_price', label: 'ورود', type: 'num' }, { key: 'exit_price', label: 'خروج', type: 'num' },
    { key: 'qty', label: 'مقدار', type: 'num', render: (v) => Number(v).toFixed(4) },
    { key: 'gross_pnl', label: 'ناخالص', type: 'num', render: (v) => Number(v).toFixed(2) },
    { key: 'fees', label: 'کارمزد', type: 'num', render: (v) => Number(v).toFixed(2) },
    { key: 'net_pnl', label: 'خالص', type: 'num', render: (v) => <span className={v >= 0 ? 'pos' : 'neg'}>{Number(v).toFixed(2)}</span> },
    { key: 'reason', label: 'دلیل خروج' },
  ];
  return (
    <section className="card">
      <div className="card-head"><h2>معاملات مجازی (PAPER)</h2><Badge tone="muted">virtual · نه معامله‌ی واقعی</Badge></div>
      {err && <div className="alert">{err}</div>}
      <DataGrid columns={cols} rows={data} pageSize={30} rowKey={(r) => r.id} />
    </section>
  );
}
