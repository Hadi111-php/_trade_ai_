import { useEffect, useState } from 'react';
import { api } from '../api.js';
import Badge from '../components/Badge.jsx';

const THEMES = [
  { id: 'dark', label: 'سیاه' }, { id: 'ivory', label: 'شیری' }, { id: 'gray', label: 'خاکستری' },
];
const LIMITS = { leverage: 5, max_risk_pct: 2, max_daily_loss_pct: 5 };

export default function Settings({ setTheme }) {
  const [s, setS] = useState(null);
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');

  useEffect(() => { api.settings().then(setS).catch((e) => setErr(e.message)); }, []);
  if (!s) return <p className="muted">{err || 'در حال بارگذاری…'}</p>;

  const setW = (b, k, v) => setS({ ...s, wallets: { ...s.wallets, [b]: { ...s.wallets[b], [k]: v } } });
  const save = async () => {
    setMsg(''); setErr('');
    try {
      const saved = await api.saveSettings({ theme: s.theme, wallets: s.wallets, data: s.data });
      setS(saved); setTheme(saved.theme); setMsg('تنظیمات ذخیره شد.');
    } catch (e) { setErr(e.message); }
  };

  return (
    <div className="stack">
      {msg && <div className="alert ok-soft">{msg}</div>}
      {err && <div className="alert">{err}</div>}

      <section className="card">
        <div className="card-head"><h2>ظاهر</h2></div>
        <div className="theme-row">
          {THEMES.map((t) => (
            <button key={t.id} className={`theme-btn theme-${t.id} ${s.theme === t.id ? 'on' : ''}`}
              onClick={() => { setS({ ...s, theme: t.id }); setTheme(t.id); }}>{t.label}</button>
          ))}
        </div>
      </section>

      <section className="card">
        <div className="card-head"><h2>کیف‌پول‌های مجازی</h2><Badge tone="muted">هر کیف‌پول مستقل</Badge></div>
        <div className="grid-2">
          {Object.entries(s.wallets).map(([b, w]) => (
            <div key={b} className="wallet-form">
              <h3>{b === 'brain1_bybit' ? 'مغز ۱ — Bybit' : 'مغز ۲ — Bitunix'}</h3>
              <Field label="سرمایه‌ی اولیه (USDT)" type="number" value={w.initial_equity}
                onChange={(v) => setW(b, 'initial_equity', Number(v))} />
              <Field label={`اهرم (حداکثر ${LIMITS.leverage})`} type="number" value={w.leverage}
                onChange={(v) => setW(b, 'leverage', Number(v))} />
              <label>حاشیه
                <select className="input" value={w.margin_mode} onChange={(e) => setW(b, 'margin_mode', e.target.value)}>
                  <option value="isolated">ایزوله</option><option value="cross">کراس</option>
                </select></label>
              <Field label={`ریسک هر معامله٪ (حداکثر ${LIMITS.max_risk_pct})`} type="number" value={w.max_risk_pct}
                onChange={(v) => setW(b, 'max_risk_pct', Number(v))} />
              <Field label={`زیان روزانه٪ (حداکثر ${LIMITS.max_daily_loss_pct})`} type="number" value={w.max_daily_loss_pct}
                onChange={(v) => setW(b, 'max_daily_loss_pct', Number(v))} />
            </div>
          ))}
        </div>
      </section>

      <section className="card">
        <div className="card-head"><h2>داده</h2></div>
        <Field label="حداکثر کندل نمودار" type="number" value={s.data.chart_max_candles}
          onChange={(v) => setS({ ...s, data: { ...s.data, chart_max_candles: Number(v) } })} />
        <p className="note">ریشه‌ی داده (فقط خواندنی): {s.data.research_root}</p>
      </section>

      <section className="card danger-card">
        <div className="card-head"><h2>معاملات زنده</h2><Badge tone="off">LIVE DISABLED</Badge></div>
        <p>فعال‌سازی زنده فقط با تیکت مجوز ثبت‌شده و ممیزی‌شده ممکن است. تغییر این بخش از این صفحه امکان‌پذیر نیست.</p>
        <p className="muted">کلید توقف اضطراری: {s.live.kill_switch ? 'روشن (فعال)' : 'خاموش'} · تیکت: {s.live.authorization_ticket || '—'}</p>
      </section>

      <div className="savebar">
        <button className="btn primary" onClick={save}>ذخیره تنظیمات</button>
      </div>
    </div>
  );
}

function Field({ label, value, onChange, type = 'text' }) {
  return (
    <label>{label}
      <input className="input" type={type} step="any" value={value} onChange={(e) => onChange(e.target.value)} />
    </label>
  );
}
