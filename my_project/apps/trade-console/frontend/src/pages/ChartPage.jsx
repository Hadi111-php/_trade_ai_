import { useEffect, useMemo, useRef, useState } from 'react';
import { createChart, CrosshairMode } from 'lightweight-charts';
import { api } from '../api.js';
import DataGrid from '../components/DataGrid.jsx';
import Badge from '../components/Badge.jsx';

const BRAIN_EX = { brain1_bybit: 'bybit', brain2_bitunix: 'bitunix' };
const BRAIN_LABEL = { brain1_bybit: 'مغز ۱ (Bybit)', brain2_bitunix: 'مغز ۲ (Bitunix)' };

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

export default function ChartPage() {
  const [exchange, setExchange] = useState('bitunix');
  const [symbol, setSymbol] = useState('BTCUSDT');
  const [interval, setIntervalTf] = useState('1h');
  const [brain, setBrain] = useState('brain2_bitunix');
  const [showMarkers, setShowMarkers] = useState(true);
  const [datasets, setDatasets] = useState([]);
  const [candles, setCandles] = useState(null);
  const [trades, setTrades] = useState([]);
  const [err, setErr] = useState('');
  const [activeId, setActiveId] = useState(null);
  const hostRef = useRef(null);
  const chartRef = useRef(null);
  const seriesRef = useRef(null);

  useEffect(() => {
    api.datasets().then((d) => setDatasets(d.datasets)).catch((e) => setErr(e.message));
  }, []);

  const symbols = useMemo(() => [...new Set(datasets.filter((d) => d.exchange === exchange).map((d) => d.symbol))], [datasets, exchange]);
  useEffect(() => { if (symbols.length && !symbols.includes(symbol)) setSymbol(symbols[0]); }, [symbols]);

  useEffect(() => {
    setErr('');
    api.candles({ exchange, symbol, interval, limit: 5000 })
      .then(setCandles).catch((e) => { setCandles(null); setErr(e.message); });
  }, [exchange, symbol, interval]);

  useEffect(() => {
    api.trades(brain).then((d) => setTrades(d.trades)).catch((e) => setErr(e.message));
  }, [brain]);

  // ساخت نمودار یک‌بار (TradingView lightweight-charts): زوم با چرخ ماوس/لمس و کشیدن.
  useEffect(() => {
    const chart = createChart(hostRef.current, {
      autoSize: true,
      layout: { background: { color: css('--chart-bg') }, textColor: css('--muted'), fontSize: 13 },
      grid: { vertLines: { color: css('--grid') }, horzLines: { color: css('--grid') } },
      crosshair: { mode: CrosshairMode.Normal },
      rightPriceScale: { borderColor: css('--border') },
      timeScale: { borderColor: css('--border'), timeVisible: true, secondsVisible: false },
    });
    const series = chart.addCandlestickSeries({
      upColor: css('--buy'), downColor: css('--sell'), borderVisible: false,
      wickUpColor: css('--buy'), wickDownColor: css('--sell'),
    });
    chartRef.current = chart;
    seriesRef.current = series;
    return () => chart.remove();
  }, []);

  useEffect(() => {
    if (!candles || !seriesRef.current) return;
    seriesRef.current.setData(candles.candles);
    chartRef.current.timeScale().fitContent();
  }, [candles]);

  const sameExchange = BRAIN_EX[brain] === exchange;
  const markers = useMemo(() => {
    if (!showMarkers || !candles || !sameExchange) return [];
    const lo = candles.candles[0]?.time, hi = candles.candles.at(-1)?.time;
    const m = [];
    for (const t of trades) {
      const e = Math.floor(t.entry_ts / 1000), x = Math.floor(t.exit_ts / 1000);
      if (e < lo || e > hi) continue;
      const long = t.side === 'LONG';
      m.push({ time: e, position: long ? 'belowBar' : 'aboveBar', color: long ? css('--buy') : css('--sell'),
               shape: long ? 'arrowUp' : 'arrowDown', text: long ? 'BUY' : 'SELL', id: t.id });
      if (x >= lo && x <= hi) {
        m.push({ time: x, position: long ? 'aboveBar' : 'belowBar', color: css('--muted'), shape: 'circle',
                 text: t.reason, id: t.id + '-x' });
      }
    }
    return m.sort((a, b) => a.time - b.time);
  }, [trades, candles, showMarkers, sameExchange]);

  useEffect(() => {
    if (seriesRef.current) seriesRef.current.setMarkers(markers);
  }, [markers]);

  const focusTrade = (t) => {
    setActiveId(t.id);
    const e = Math.floor(t.entry_ts / 1000), x = Math.floor(t.exit_ts / 1000);
    const pad = 3600 * 24 * 2;
    chartRef.current?.timeScale().setVisibleRange({ from: e - pad, to: Math.max(x, e) + pad });
  };

  const cols = [
    { key: 'side', label: 'جهت', render: (v) => <Badge tone={v === 'LONG' ? 'buy' : 'sell'}>{v === 'LONG' ? 'BUY' : 'SELL'}</Badge> },
    { key: 'entry_iso', label: 'ورود' },
    { key: 'entry_price', label: 'قیمت ورود', type: 'num' },
    { key: 'exit_price', label: 'قیمت خروج', type: 'num' },
    { key: 'reason', label: 'خروج' },
    { key: 'net_pnl', label: 'خالص', type: 'num', render: (v) => Number(v).toFixed(2) },
  ];
  const rows = useMemo(() => trades.map((t) => ({
    ...t, entry_iso: new Date(t.entry_ts).toISOString().slice(0, 16).replace('T', ' '),
  })), [trades]);

  return (
    <div className="chart-page">
      <div className="toolbar card">
        <label>صرافی
          <select className="input" value={exchange} onChange={(e) => setExchange(e.target.value)}>
            <option value="bitunix">Bitunix (هدف)</option><option value="bybit">Bybit (کمکی)</option>
          </select></label>
        <label>نماد
          <select className="input" value={symbol} onChange={(e) => setSymbol(e.target.value)}>
            {symbols.map((s) => <option key={s} value={s}>{s}</option>)}
          </select></label>
        <label>تایم‌فریم
          <select className="input" value={interval} onChange={(e) => setIntervalTf(e.target.value)}>
            <option value="1h">1h</option>
          </select></label>
        <label>معاملات مجازی
          <select className="input" value={brain} onChange={(e) => setBrain(e.target.value)}>
            <option value="brain2_bitunix">{BRAIN_LABEL.brain2_bitunix}</option>
            <option value="brain1_bybit">{BRAIN_LABEL.brain1_bybit}</option>
          </select></label>
        <label className="check"><input type="checkbox" checked={showMarkers} onChange={(e) => setShowMarkers(e.target.checked)} /> نشانه‌ها</label>
        {candles && <Badge tone="warn">{candles.provenance}</Badge>}
        <Badge tone="muted">PAPER · مجازی</Badge>
      </div>
      {err && <div className="alert">{err}</div>}
      {!sameExchange && <div className="alert warn-soft">معاملات این مغز روی صرافی {BRAIN_EX[brain]} است؛ برای نمایش نشانه‌ها صرافی را همان بگذارید.</div>}
      <div className="chart-layout">
        <section className="card chart-card">
          <div className="chart-host" ref={hostRef} />
          <p className="note">زوم: چرخ ماوس یا دو انگشت · جابه‌جایی: کشیدن · BUY/SELL: ورود و خروج مجازی</p>
        </section>
        <section className="card trades-side">
          <div className="card-head"><h2>معاملات مجازی ({trades.length})</h2></div>
          <DataGrid columns={cols} rows={rows} pageSize={12} rowKey={(r) => r.id} onRowClick={focusTrade} activeKey={activeId}
            emptyText="معامله‌ای نیست" />
        </section>
      </div>
    </div>
  );
}
