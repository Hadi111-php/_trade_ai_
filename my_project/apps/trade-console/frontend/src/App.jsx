import { useEffect, useState } from 'react';
import { api } from './api.js';
import Badge from './components/Badge.jsx';
import Dashboard from './pages/Dashboard.jsx';
import ChartPage from './pages/ChartPage.jsx';
import Trades from './pages/Trades.jsx';
import Brains from './pages/Brains.jsx';
import Datasets from './pages/Datasets.jsx';
import Settings from './pages/Settings.jsx';
import ManualTrade from './pages/ManualTrade.jsx';

const TABS = [
  { id: 'dashboard', label: 'داشبورد', icon: '◎', C: Dashboard },
  { id: 'chart', label: 'نمودار', icon: '▮', C: ChartPage },
  { id: 'trades', label: 'معاملات مجازی', icon: '≡', C: Trades },
  { id: 'manual', label: 'معامله‌ی دستی', icon: '✎', C: ManualTrade },
  { id: 'brains', label: 'مغزها', icon: '✦', C: Brains },
  { id: 'datasets', label: 'داده‌ها', icon: '⛁', C: Datasets },
  { id: 'settings', label: 'تنظیمات', icon: '⚙', C: Settings },
];

export default function App() {
  const [tab, setTab] = useState('dashboard');
  const [theme, setTheme] = useState(() => localStorage.getItem('tc-theme') || 'dark');
  const [status, setStatus] = useState(null);
  const [err, setErr] = useState('');

  useEffect(() => { document.documentElement.dataset.theme = theme; localStorage.setItem('tc-theme', theme); }, [theme]);

  useEffect(() => {
    api.settings().then((s) => setTheme(s.theme)).catch(() => {});
    const load = () => api.dashboard().then((d) => { setStatus(d); setErr(''); }).catch((e) => setErr(e.message));
    load();
    const t = setInterval(load, 15000);
    return () => clearInterval(t);
  }, []);

  const Current = TABS.find((t) => t.id === tab).C;
  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">کنسول معاملاتی<small>سه مغز · Bybit / Bitunix</small></div>
        <nav>
          {TABS.map((t) => (
            <button key={t.id} className={`nav-item ${tab === t.id ? 'on' : ''}`} onClick={() => setTab(t.id)}>
              <span className="nav-icon">{t.icon}</span>{t.label}
            </button>
          ))}
        </nav>
        <div className="sidebar-foot muted">فقط داده‌ی واقعی · بدون معامله‌ی واقعی</div>
      </aside>
      <div className="main">
        <header className="topbar">
          <h1>{TABS.find((t) => t.id === tab).label}</h1>
          <div className="badges">
            <Badge tone="ok">PAPER ACTIVE</Badge>
            <Badge tone="off">LIVE DISABLED</Badge>
            {status && <Badge tone={status.kill_switch ? 'warn' : 'muted'}>KILL SWITCH {status.kill_switch ? 'ON' : 'OFF'}</Badge>}
          </div>
        </header>
        {err && <div className="alert">خطا در ارتباط با سرور: {err}</div>}
        <main className="content">
          <Current status={status} setTheme={setTheme} theme={theme} />
        </main>
      </div>
    </div>
  );
}
