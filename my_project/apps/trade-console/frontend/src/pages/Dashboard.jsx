import Badge from '../components/Badge.jsx';

const fmt = (v, d = 2) => (v == null ? '—' : Number(v).toLocaleString('en-US', { maximumFractionDigits: d, minimumFractionDigits: d }));
const sign = (v) => (v > 0 ? 'pos' : v < 0 ? 'neg' : '');

function WalletCard({ id, w }) {
  if (!w) return null;
  const r = w.result, c = w.config;
  return (
    <section className="card">
      <div className="card-head">
        <h2>{id === 'brain1_bybit' ? 'مغز ۱ — Bybit' : 'مغز ۲ — Bitunix'}</h2>
        <Badge tone={c.role === 'target' ? 'accent' : 'muted'}>{c.role === 'target' ? 'هدف' : 'کمکی'}</Badge>
      </div>
      <div className="kpis">
        <div><span className="muted">سرمایه‌ی پایانی (USDT)</span><b>{fmt(r.final_equity)}</b></div>
        <div><span className="muted">سود/زیان خالص</span><b className={sign(r.net_pnl)}>{fmt(r.net_pnl)}</b></div>
        <div><span className="muted">بازده</span><b className={sign(r.return_pct)}>{fmt(r.return_pct)}٪</b></div>
        <div><span className="muted">معاملات</span><b>{r.trades}</b></div>
        <div><span className="muted">نرخ برد</span><b>{r.win_rate == null ? '—' : fmt(r.win_rate * 100, 1) + '٪'}</b></div>
        <div><span className="muted">کارمزد کل</span><b>{fmt(r.fees_total)}</b></div>
        <div><span className="muted">بیشترین افت</span><b className="neg">{fmt(r.max_drawdown_pct)}٪</b></div>
        <div><span className="muted">اهرم / حاشیه</span><b>{c.leverage}x · {c.margin_mode === 'isolated' ? 'ایزوله' : 'کراس'}</b></div>
      </div>
      <p className="note">کیف‌پول مجازی (PAPER). نتیجه‌ی کل نمونه و در-نمونه است، نه OOS.</p>
    </section>
  );
}

export default function Dashboard({ status }) {
  if (!status) return <p className="muted">در حال بارگذاری…</p>;
  const { wallets } = status;
  return (
    <div className="stack">
      <div className="alert warn-soft">
        نتیجه‌ی آموزش فعلی هر دو مغز در نمونه‌ی OOS زیان‌ده است و از baseline بهتر نیست.
        مدل‌ها آماده‌ی معامله‌ی واقعی نیستند. فعال‌سازی زنده فقط با تیکت مجوز ثبت‌شده ممکن است.
      </div>
      <div className="grid-2">
        <WalletCard id="brain1_bybit" w={wallets.brain1_bybit} />
        <WalletCard id="brain2_bitunix" w={wallets.brain2_bitunix} />
      </div>
      <section className="card">
        <div className="card-head"><h2>وضعیت checkpointها</h2><Badge tone="muted">JSON · hash تأییدشده</Badge></div>
        <div className="table-scroll">
          <table className="grid">
            <thead><tr><th>مغز</th><th>صرافی</th><th>وضعیت</th><th>live</th><th className="num">آستانه</th>
              <th className="num">OOS معاملات</th><th className="num">OOS میانگین خالص٪</th><th className="num">OOS برد</th></tr></thead>
            <tbody>
              {status.checkpoints.map((c) => (
                <tr key={c.brain}><td>{c.brain}</td><td>{c.exchange}</td><td>{c.status}</td>
                  <td>{c.live_trading ? 'ON' : 'OFF'}</td><td className="num">{c.threshold}</td>
                  <td className="num">{c.oos.trades}</td><td className={`num ${sign(c.oos.mean_net_pct)}`}>{c.oos.mean_net_pct}</td>
                  <td className="num">{c.oos.win_rate}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
