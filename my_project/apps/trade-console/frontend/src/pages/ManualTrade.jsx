import { useEffect, useMemo, useState } from 'react';
import { api } from '../api.js';
import DataGrid from '../components/DataGrid.jsx';
import Badge from '../components/Badge.jsx';

const EMPTY = { brain: 'brain2_bitunix', symbol: 'BTCUSDT', side: 'BUY', order_type: 'LIMIT', qty: '',
  price: '', sl: '', tp: '', leverage: 5, margin_mode: 'isolated', effect: 'GTC' };
const CONFIRM = 'SEND LIVE ORDER';

async function jsonFetch(url, opts) {
  const r = await fetch(url, { headers: { 'Content-Type': 'application/json' }, ...opts });
  const b = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof b.detail === 'string' ? b.detail : r.statusText);
  return b;
}

export default function ManualTrade() {
  const [f, setF] = useState(EMPTY);
  const [preview, setPreview] = useState(null);
  const [paper, setPaper] = useState([]);
  const [live, setLive] = useState(null);
  const [audit, setAudit] = useState(null);
  const [confirm, setConfirm] = useState('');
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');

  const set = (k, v) => setF((s) => ({ ...s, [k]: v }));
  const refresh = () => {
    api.paperOrders().then((d) => setPaper(d.orders)).catch((e) => setErr(e.message));
    api.liveStatus().then(setLive).catch((e) => setErr(e.message));
    api.audit().then(setAudit).catch(() => {});
  };
  useEffect(refresh, []);

  // پیش‌نمایش ریسک با تأخیر کوتاه (debounce)
  useEffect(() => {
    const t = setTimeout(() => {
      const ready = f.qty && f.price;
      if (!ready) { setPreview(null); return; }
      api.preview(payload(f)).then(setPreview).catch((e) => setPreview({ ok: false, errors: [e.message] }));
    }, 250);
    return () => clearTimeout(t);
  }, [f]);

  const submitPaper = async () => {
    setMsg(''); setErr('');
    try {
      const r = await api.paperOrder(payload(f));
      setMsg(`سفارش مجازی ثبت شد (PAPER — اجرا نشده). شناسه: ${r.id}`);
      refresh();
    } catch (e) { setErr(e.message); }
  };

  const submitLive = async () => {
    setMsg(''); setErr('');
    try {
      await api.liveOrder({ ...payload(f), confirm });
      setMsg('ارسال شد.');
    } catch (e) { setErr(e.message); refresh(); }
  };

  const killSwitch = async () => {
    setErr('');
    try { await api.killSwitch(); setMsg('توقف اضطراری روشن شد.'); refresh(); } catch (e) { setErr(e.message); }
  };

  const liveReady = live?.allowed && confirm === CONFIRM && preview?.ok;
  const cols = [
    { key: 'id', label: 'شناسه' },
    { key: 'mode', label: 'حالت', render: () => <Badge tone="muted">PAPER · مجازی</Badge> },
    { key: 'side', label: 'جهت', render: (v) => <Badge tone={v === 'BUY' ? 'buy' : 'sell'}>{v}</Badge> },
    { key: 'symbol', label: 'نماد' }, { key: 'order_type', label: 'نوع' },
    { key: 'price', label: 'قیمت', type: 'num' }, { key: 'qty', label: 'مقدار', type: 'num' },
    { key: 'sl', label: 'SL', type: 'num' }, { key: 'tp', label: 'TP', type: 'num' },
    { key: 'risk_amount', label: 'ریسک USDT', type: 'num', render: (v) => Number(v).toFixed(2) },
    { key: 'status', label: 'وضعیت', render: (v) => <Badge tone="muted">{v}</Badge> },
    { key: 'ts', label: 'ثبت' },
  ];
  const rows = useMemo(() => paper.map((o) => ({ ...o, id: o.id })), [paper]);

  return (
    <div className="stack">
      {msg && <div className="alert ok-soft">{msg}</div>}
      {err && <div className="alert">{err}</div>}

      <div className="grid-2 manual-top">
        <section className="card">
          <div className="card-head"><h2>تیکت سفارش</h2>
            <Badge tone="accent">Bitunix (هدف)</Badge></div>
          <div className="ticket">
            <div className="seg">
              {['BUY', 'SELL'].map((s) => (
                <button key={s} className={`seg-btn ${f.side === s ? 'on ' + s.toLowerCase() : ''}`} onClick={() => set('side', s)}>{s}</button>
              ))}
            </div>
            <label>نماد
              <select className="input" value={f.symbol} onChange={(e) => set('symbol', e.target.value)}>
                <option>BTCUSDT</option><option>ETHUSDT</option></select></label>
            <label>نوع سفارش
              <select className="input" value={f.order_type} onChange={(e) => set('order_type', e.target.value)}>
                <option value="LIMIT">LIMIT</option><option value="MARKET">MARKET</option></select></label>
            <label>{f.order_type === 'MARKET' ? 'قیمت مرجع (از نمودار)' : 'قیمت'}
              <input className="input" type="number" step="any" value={f.price} onChange={(e) => set('price', e.target.value)} /></label>
            <label>مقدار (BTC/ETH)
              <input className="input" type="number" step="any" value={f.qty} onChange={(e) => set('qty', e.target.value)} /></label>
            <div className="two">
              <label>حد ضرر SL
                <input className="input" type="number" step="any" value={f.sl} onChange={(e) => set('sl', e.target.value)} /></label>
              <label>حد سود TP
                <input className="input" type="number" step="any" value={f.tp} onChange={(e) => set('tp', e.target.value)} /></label>
            </div>
            <div className="two">
              <label>اهرم (حداکثر ۵)
                <input className="input" type="number" step="any" value={f.leverage} onChange={(e) => set('leverage', Number(e.target.value))} /></label>
              <label>حاشیه
                <select className="input" value={f.margin_mode} onChange={(e) => set('margin_mode', e.target.value)}>
                  <option value="isolated">ایزوله</option><option value="cross">کراس</option></select></label>
            </div>
            {f.order_type === 'LIMIT' && (
              <label>effect
                <select className="input" value={f.effect} onChange={(e) => set('effect', e.target.value)}>
                  {['GTC', 'IOC', 'FOK', 'POST_ONLY'].map((x) => <option key={x}>{x}</option>)}</select></label>
            )}
          </div>
        </section>

        <section className="card">
          <div className="card-head"><h2>پیش‌نمایش ریسک</h2><Badge tone="muted">بدون ارسال</Badge></div>
          {!preview && <p className="muted">قیمت و مقدار را وارد کنید.</p>}
          {preview && (
            <>
              <div className="kpis">
                <div><span className="muted">ارزش پوزیشن</span><b>{preview.notional}</b></div>
                <div><span className="muted">مارجین</span><b>{preview.margin}</b></div>
                <div><span className="muted">ریسک (USDT)</span><b className={preview.ok ? '' : 'neg'}>{preview.risk_amount}</b></div>
                <div><span className="muted">سقف ریسک</span><b>{preview.max_risk_amount}</b></div>
              </div>
              {preview.errors?.length > 0 && (
                <ul className="errors">{preview.errors.map((e) => <li key={e}>{e}</li>)}</ul>
              )}
              {preview.ok && <p className="ok-text">تیکت از نظر ریسک معتبر است.</p>}
            </>
          )}
          <button className="btn primary wide" disabled={!preview?.ok} onClick={submitPaper}>
            ثبت سفارش مجازی (PAPER)
          </button>
          <p className="note">سفارش مجازی فقط ثبت و ممیزی می‌شود؛ روی کیف‌پول اجرا نمی‌شود و با معامله‌ی واقعی یکی نیست.</p>
        </section>
      </div>

      <section className="card danger-card">
        <div className="card-head"><h2>ترید واقعی</h2><Badge tone="off">LIVE DISABLED</Badge></div>
        <p>برای ارسال واقعی همه‌ی شرط‌ها باید برقرار باشند. هیچ‌کدام از این‌ها از این صفحه تغییر نمی‌کند.</p>
        <ul className="gate">
          {(live?.reasons || ['در حال بررسی…']).map((r) => <li key={r}>✕ {r}</li>)}
        </ul>
        <div className="confirm-row">
          <label>تأیید صریح (عبارت {CONFIRM} را دقیق بنویسید)
            <input className="input" value={confirm} onChange={(e) => setConfirm(e.target.value)} disabled={!live?.allowed} /></label>
          <button className="btn danger" disabled={!liveReady} onClick={submitLive}>ارسال سفارش واقعی</button>
          <button className="btn stop" onClick={killSwitch}>توقف اضطراری (Kill Switch)</button>
        </div>
      </section>

      <section className="card">
        <div className="card-head"><h2>سفارش‌های مجازی ({paper.length})</h2><Badge tone="muted">PAPER · virtual</Badge></div>
        <DataGrid columns={cols} rows={rows} pageSize={15} rowKey={(r) => r.id} emptyText="سفارش مجازی‌ای ثبت نشده" />
      </section>

      <section className="card">
        <div className="card-head"><h2>ممیزی</h2>
          <Badge tone={audit?.verify?.ok ? 'ok' : 'off'}>زنجیره: {audit?.verify?.ok ? `سالم (${audit.verify.count})` : 'خراب'}</Badge></div>
        <DataGrid
          columns={[{ key: 'ts', label: 'زمان' }, { key: 'event', label: 'رویداد' }, { key: 'mode', label: 'حالت' },
            { key: 'hash', label: 'hash', render: (v) => String(v).slice(0, 14) }]}
          rows={(audit?.events || []).map((e) => ({ ts: e.body.ts, event: e.body.event, mode: e.body.mode, hash: e.hash }))
            .reverse()}
          pageSize={10} rowKey={(r) => r.hash} emptyText="رویدادی نیست" />
      </section>
    </div>
  );
}

function payload(f) {
  return {
    brain: f.brain, symbol: f.symbol, side: f.side, order_type: f.order_type,
    qty: Number(f.qty) || 0, price: Number(f.price) || 0,
    sl: f.sl === '' ? null : Number(f.sl), tp: f.tp === '' ? null : Number(f.tp),
    leverage: Number(f.leverage), margin_mode: f.margin_mode, effect: f.effect,
  };
}
