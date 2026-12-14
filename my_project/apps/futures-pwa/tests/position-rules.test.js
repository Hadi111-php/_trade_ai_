// Position-management rules: fee-aware trailing, min hold, trend-reversal exit,
// one-position-per-symbol + cooldown, manual trades, and forensic trade records.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { PaperBroker } from '../src/js/services/paper-broker.js';
import { MomentumScalpStrategy } from '../src/js/services/strategy.js';

const BASE_VALUE = {
  algoMode: 'consensus',
  minScore: 70,
  minMovePct: 0.1,
  volumeSpikeX: 1.5,
  atrStopMult: 1.5,
  takeProfitR: 2.0,
  paperInitialEquity: 1000,
  orderMargin: 40,
  leverage: 5,
  feeOpenPct: 0.055,
  feeClosePct: 0.055,
  slippagePct: 0.02,
  maxOpenPositions: 3,
  dailyLossLimitPct: 50,
  cooldownSec: 150,
  riskProfile: 'medium',
  minNetProfitPct: 0.10,
  trailMinHoldSec: 180,
  trailAtrMult: 0.5
};

const makeSettings = (overrides = {}) => ({ value: { ...BASE_VALUE, ...overrides } });
const silentLog = { info() {}, warn() {}, error() {} };

// Notional = 40 * 5 = 200 USDT, entry 100 => qty 2.
// openFee 0.11, slippage 0.04, minNet 0.20 => fee hurdle is gross > 0.35 + closeFee.
const makeSignal = (side = 'LONG', overrides = {}) => ({
  symbol: 'BTCUSDT',
  side,
  score: 85,
  entry: 100,
  stop: side === 'LONG' ? 98 : 102,
  take: side === 'LONG' ? 110 : 90,
  notional: 200,
  qty: 2,
  atr: 1,
  why: 'test entry',
  signalId: `BTCUSDT:${Math.random()}:${side}`,
  candleTs: Date.now(),
  source: 'BYBIT LIVE',
  indicators: { rsi: 55, atr: 1, atrPct: 1, volX: 2.1, movePct: 0.42, oneCandlePct: 0.1, emaFast: 101, emaSlow: 100, macdHist: 0.2 },
  ...overrides
});

const market = (price, symbol = 'BTCUSDT', candle = {}) => ({
  symbol,
  price,
  source: 'BYBIT LIVE',
  lastCandle: { high: price, low: price, ...candle }
});

const signalFor = (side, extra = {}) => ({ symbol: 'BTCUSDT', side, atr: 1, rsi: 50, movePct: 0, volX: 1, emaFast: 1, emaSlow: 1, ...extra });

// Opens a position and backdates it so hold-time rules can be exercised deterministically.
function openAt(broker, ageSec, signal = makeSignal()) {
  assert.equal(broker.open(signal, 'auto'), true, `open rejected: ${broker.lastRejection}`);
  const position = broker.state.paperPositions.at(-1);
  position.openedAt = Date.now() - ageSec * 1000;
  return position;
}

test('fee-aware lock price: exit there nets exactly slippage + minimum net profit', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  const position = openAt(broker, 0);
  const lock = broker.lockPrice(position);
  assert.ok(Math.abs(lock - 100.2305) < 1e-3, `lock=${lock}`);
  const netAtLock = broker.netPnl(position, lock);
  assert.ok(Math.abs(netAtLock - 0.24) < 1e-6, `net at lock=${netAtLock}`);
  assert.ok(netAtLock >= broker.minNetProfitUsd(position));
});

test('no trail or breakeven before gross passes fees + slippage + 0.10% (tiny gain, old 20s exit case)', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  const position = openAt(broker, 300);
  // Gross 0.30 USDT: above the old `openFee * 1.5` gate, below the fee-aware hurdle.
  broker.updateStops(new Map([['BTCUSDT', market(100.15)]]), new Map([['BTCUSDT', signalFor('LONG')]]), Date.now());
  assert.equal(broker.state.paperPositions.length, 1);
  assert.equal(position.trailActive, false);
  assert.equal(position.stopKind, 'INITIAL_SL');
  assert.equal(position.stop, 98);
});

test('min hold: passing the fee hurdle at 20s moves stop to fee-aware breakeven, never to PROFIT_TRAIL_REVERSED', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  const position = openAt(broker, 20);
  const signals = new Map([['BTCUSDT', signalFor('LONG')]]);
  broker.updateStops(new Map([['BTCUSDT', market(101)]]), signals, Date.now());
  assert.equal(position.trailActive, false, 'trail must wait for min hold');
  assert.equal(position.stopKind, 'BREAKEVEN');
  assert.ok(Math.abs(position.stop - broker.lockPrice(position)) < 1e-9);

  broker.updateStops(new Map([['BTCUSDT', market(100.2)]]), signals, Date.now());
  const trade = broker.state.paperTrades[0];
  assert.ok(trade, 'position should be closed at the breakeven stop');
  assert.equal(trade.reason, 'BREAKEVEN_STOP');
  assert.ok(trade.pnl >= 0.2 - 1e-9, `net=${trade.pnl}`);
});

test('trail activates only after fee hurdle AND min hold, and trails by 0.5 x signal ATR', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  const position = openAt(broker, 200);
  const signals = new Map([['BTCUSDT', signalFor('LONG', { atr: 1 })]]);
  broker.updateStops(new Map([['BTCUSDT', market(101, 'BTCUSDT', { high: 101, low: 101 })]]), signals, Date.now());
  assert.equal(position.trailActive, true);
  assert.equal(position.stopKind, 'TRAIL');
  assert.ok(Math.abs(position.stop - 100.5) < 1e-9, `stop=${position.stop}`);

  broker.updateStops(new Map([['BTCUSDT', market(100.45)]]), signals, Date.now());
  const trade = broker.state.paperTrades[0];
  assert.equal(trade.reason, 'PROFIT_TRAIL_REVERSED');
  assert.equal(trade.exit, 100.5);
  assert.ok(trade.pnl >= 0.2, `net=${trade.pnl}`);
});

test('a stale candle low cannot fire a trail exit (tick-only check for moved stops)', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  const position = openAt(broker, 200);
  const signals = new Map([['BTCUSDT', signalFor('LONG', { atr: 1 })]]);
  broker.updateStops(new Map([['BTCUSDT', market(101, 'BTCUSDT', { high: 101, low: 101 })]]), signals, Date.now());
  // Old closed candle with a deep low, current tick still above the trail stop.
  broker.updateStops(new Map([['BTCUSDT', market(100.9, 'BTCUSDT', { high: 100.9, low: 99 })]]), signals, Date.now());
  assert.equal(broker.state.paperTrades.length, 0);
  assert.equal(position.stopKind, 'TRAIL');
});

test('take profit closes immediately, bypassing the min hold', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  openAt(broker, 10);
  broker.updateStops(new Map([['BTCUSDT', market(110)]]), new Map([['BTCUSDT', signalFor('LONG')]]), Date.now());
  assert.equal(broker.state.paperTrades[0]?.reason, 'TAKE_PROFIT');
});

test('initial stop loss still fires during the min hold', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  openAt(broker, 5);
  broker.updateStops(new Map([['BTCUSDT', market(97.5)]]), new Map([['BTCUSDT', signalFor('LONG')]]), Date.now());
  const trade = broker.state.paperTrades[0];
  assert.equal(trade?.reason, 'SL_HARD_STOP');
  assert.equal(trade.exit, 98);
});

test('strong opposite signal closes at once with TREND_REVERSED_EXIT (no hold, no trail wait)', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  openAt(broker, 5);
  broker.updateStops(new Map([['BTCUSDT', market(100.05)]]), new Map([['BTCUSDT', signalFor('SHORT', { score: 90 })]]), Date.now());
  const trade = broker.state.paperTrades[0];
  assert.equal(trade?.reason, 'TREND_REVERSED_EXIT');
  assert.equal(broker.state.paperPositions.length, 0);
});

test('WAIT signal never triggers TREND_REVERSED_EXIT', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  openAt(broker, 5);
  broker.updateStops(new Map([['BTCUSDT', market(100.05)]]), new Map([['BTCUSDT', signalFor('WAIT')]]), Date.now());
  assert.equal(broker.state.paperPositions.length, 1);
});

test('one open position per symbol, for auto and manual alike', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  assert.equal(broker.open(makeSignal('LONG'), 'auto'), true);
  assert.equal(broker.open(makeSignal('SHORT'), 'auto'), false);
  assert.equal(broker.lastRejection, 'DUPLICATE_SYMBOL');
  assert.equal(broker.open(makeSignal('LONG'), 'manual'), false);
  assert.equal(broker.lastRejection, 'DUPLICATE_SYMBOL');
  assert.equal(broker.state.paperPositions.length, 1);
});

test('cooldown runs from the CLOSE of the previous position on that symbol', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  openAt(broker, 5);
  broker.close(broker.state.paperPositions[0], 100, 'USER_CLOSE');
  assert.equal(broker.open(makeSignal('LONG'), 'auto'), false);
  assert.equal(broker.lastRejection, 'COOLDOWN');
  broker.state.lastCooldown.BTCUSDT = Date.now() - 151_000;
  assert.equal(broker.open(makeSignal('LONG'), 'manual'), true);
});

test('manual and automatic trades carry source tags MANUAL / AUTO', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  broker.open(makeSignal('LONG', { symbol: 'ETHUSDT' }), 'manual');
  broker.open(makeSignal('LONG', { symbol: 'SOLUSDT' }), 'auto');
  const [ethPos, solPos] = broker.state.paperPositions; // pushed in order: ETH (manual) first
  assert.equal(ethPos.source, 'MANUAL');
  assert.equal(solPos.source, 'AUTO');
  broker.close(ethPos, 101, 'USER_CLOSE');
  assert.equal(broker.state.paperTrades[0].source, 'MANUAL');
});

test('closed trade stores full forensics: indicators, score, entry/exit reason, max unrealized PnL', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  const position = openAt(broker, 200);
  const signals = new Map([['BTCUSDT', signalFor('LONG', { atr: 1 })]]);
  broker.updateStops(new Map([['BTCUSDT', market(103, 'BTCUSDT', { high: 103, low: 103 })]]), signals, Date.now());
  broker.updateStops(new Map([['BTCUSDT', market(101.1)]]), signals, Date.now());
  const trade = broker.state.paperTrades[0];
  assert.ok(trade, 'expected trail exit');
  assert.equal(trade.reason, 'PROFIT_TRAIL_REVERSED');
  assert.equal(trade.exitReason, 'PROFIT_TRAIL_REVERSED');
  assert.equal(trade.score, 85);
  assert.equal(trade.entryReason, 'test entry');
  assert.equal(trade.entryIndicators.rsi, 55);
  assert.equal(trade.entryIndicators.volX, 2.1);
  assert.equal(trade.entryIndicators.movePct, 0.42);
  assert.equal(trade.entryIndicators.atr, 1);
  assert.ok(trade.exitIndicators === null || typeof trade.exitIndicators === 'object');
  assert.ok(trade.maxUnrealizedPnl >= 2 * 3 - 0.5, `max=${trade.maxUnrealizedPnl}`);
  assert.ok(trade.maxUnrealizedPnl >= trade.pnl);
  assert.equal(trade.trailActive, true);
  assert.equal(trade.stopKind, 'TRAIL');
  assert.equal(position.id, trade.id);
  assert.equal(typeof trade.durationSec, 'number');
});

test('legacy records (source = data feed name) migrate to AUTO + dataSource', () => {
  const legacy = {
    paperPositions: [],
    paperTrades: [{ symbol: 'BTCUSDT', side: 'LONG', source: 'BYBIT LIVE', pnl: 1, grossPnl: 1.2, fees: 0.2 }]
  };
  localStorage_stub(legacy);
  try {
    const broker = new PaperBroker(makeSettings(), silentLog);
    const trade = broker.state.paperTrades[0];
    assert.equal(trade.source, 'AUTO');
    assert.equal(trade.dataSource, 'BYBIT LIVE');
  } finally {
    delete globalThis.localStorage;
  }
});

test('randomized invariant: no PROFIT_TRAIL_REVERSED or BREAKEVEN_STOP exit below fees + minimum net', () => {
  // Deterministic LCG so failures are reproducible.
  let seed = 20261214;
  const rand = () => {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    return seed / 4294967296;
  };
  const baseTime = 1_800_000_000_000;
  const checked = { trail: 0, breakeven: 0, other: 0 };

  for (let path = 0; path < 400; path += 1) {
    const broker = new PaperBroker(makeSettings(), silentLog);
    const side = rand() > 0.5 ? 'LONG' : 'SHORT';
    const atr = 0.4 + rand() * 1.6;
    const sig = makeSignal(side, { atr, stop: side === 'LONG' ? 100 - atr * 1.5 : 100 + atr * 1.5, take: side === 'LONG' ? 100 + atr * 3 : 100 - atr * 3 });
    assert.equal(broker.open(sig, 'auto'), true);
    const position = broker.state.paperPositions[0];
    position.openedAt = baseTime;
    let price = 100;
    for (let tick = 1; tick <= 300 && broker.state.paperPositions.length; tick += 1) {
      price += (rand() - 0.5) * 1.2 + (side === 'LONG' ? 0.02 : -0.02);
      const high = price + rand() * 0.3;
      const low = price - rand() * 0.3;
      const now = baseTime + tick * 5000;
      const signals = new Map([['BTCUSDT', signalFor(side, { atr })]]);
      broker.updateStops(new Map([['BTCUSDT', market(price, 'BTCUSDT', { high, low })]]), signals, now);
    }
    if (broker.state.paperPositions.length) {
      broker.close(broker.state.paperPositions[0], price, 'TEST_END');
    }
    const trade = broker.state.paperTrades[0];
    const minNet = trade.notional * 0.001;
    if (trade.reason === 'PROFIT_TRAIL_REVERSED') {
      checked.trail += 1;
      assert.ok(trade.pnl >= minNet - 1e-9, `path ${path}: trail exit net ${trade.pnl} < ${minNet}`);
    } else if (trade.reason === 'BREAKEVEN_STOP') {
      checked.breakeven += 1;
      assert.ok(trade.pnl >= minNet - 1e-9, `path ${path}: breakeven exit net ${trade.pnl} < ${minNet}`);
    } else {
      checked.other += 1;
    }
  }
  assert.ok(checked.trail > 0, `expected some trail exits, got ${JSON.stringify(checked)}`);
});

test('regression: SHORT trail with a stale candle low stays above mark and does not close on the same tick', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  const position = openAt(broker, 300, makeSignal('SHORT', { stop: 103, take: 90 }));
  const signals = new Map([['BTCUSDT', signalFor('SHORT', { atr: 1 })]]);
  // Old closed candle with a deep low (95) must not drive the trail.
  broker.updateStops(new Map([['BTCUSDT', market(98.5, 'BTCUSDT', { high: 98.6, low: 95 })]]), signals, Date.now());
  assert.equal(broker.state.paperPositions.length, 1, 'must not close on the activation tick');
  assert.equal(position.stopKind, 'TRAIL');
  assert.ok(Math.abs(position.stop - 99) < 1e-9, `stop=${position.stop}`);
  assert.ok(position.stop > 98.5, 'SHORT stop must sit above the mark');
  // Next tick: ratchets down with the price, still open.
  broker.updateStops(new Map([['BTCUSDT', market(98.4, 'BTCUSDT', { high: 98.4, low: 98.3 })]]), signals, Date.now());
  assert.equal(broker.state.paperPositions.length, 1);
  assert.ok(Math.abs(position.stop - 98.9) < 1e-9, `stop=${position.stop}`);
});

test('regression: LONG trail with a stale candle high stays below mark and does not close on the same tick', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  const position = openAt(broker, 300);
  const signals = new Map([['BTCUSDT', signalFor('LONG', { atr: 1 })]]);
  broker.updateStops(new Map([['BTCUSDT', market(101, 'BTCUSDT', { high: 110, low: 100.5 })]]), signals, Date.now());
  assert.equal(broker.state.paperPositions.length, 1);
  assert.ok(Math.abs(position.stop - 100.5) < 1e-9, `stop=${position.stop}`);
  assert.ok(position.stop < 101, 'LONG stop must sit below the mark');
});

test('trail stop is enforced from the next tick, not the tick that set it', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  const position = openAt(broker, 300);
  const signals = new Map([['BTCUSDT', signalFor('LONG', { atr: 1 })]]);
  broker.updateStops(new Map([['BTCUSDT', market(102)]]), signals, Date.now());
  assert.equal(position.stopKind, 'TRAIL');
  assert.equal(broker.state.paperPositions.length, 1);
  broker.updateStops(new Map([['BTCUSDT', market(101.2)]]), signals, Date.now());
  assert.equal(broker.state.paperTrades[0]?.reason, 'PROFIT_TRAIL_REVERSED');
});

test('estimatedNetPnl at the lock price equals the minimum net profit', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  const position = openAt(broker, 0);
  const lock = broker.lockPrice(position);
  const est = broker.estimatedNetPnl(position, lock);
  assert.ok(Math.abs(est - broker.minNetProfitUsd(position)) < 1e-6, `est=${est}`);
});

test('stale signal is rejected by paper broker (no position opened)', () => {
  const broker = new PaperBroker(makeSettings(), silentLog);
  assert.equal(broker.open(makeSignal('LONG', { stale: true }), 'auto'), false);
  assert.equal(broker.lastRejection, 'STALE_DATA');
  assert.equal(broker.state.paperPositions.length, 0);
});

test('strategy stale guard: candle older than 2 timeframes gives WAIT, fresh candle does not', () => {
  const strategy = new MomentumScalpStrategy(makeSettings({ timeframe: '60', algoMode: 'consensus' }));
  const build = (lastTs) => {
    const candles = [];
    let price = 100;
    for (let i = 0; i < 40; i += 1) {
      const ts = lastTs - (39 - i) * 3_600_000;
      const open = price;
      price += 0.8;
      candles.push({ ts, open, high: price + 0.5, low: open - 0.2, close: price, volume: i === 39 ? 900 : 100 });
    }
    return candles;
  };
  const now = Date.now();
  const stale = strategy.analyze({ symbol: 'BTCUSDT', price: 130, candles: build(now - 50 * 3_600_000), source: 'BYBIT LIVE' });
  assert.equal(stale.stale, true);
  assert.equal(stale.side, 'WAIT');
  assert.match(stale.why, /DATA STALE/);

  const fresh = strategy.analyze({ symbol: 'BTCUSDT', price: 130, candles: build(now - 30 * 60_000), source: 'BYBIT LIVE' });
  assert.equal(fresh.stale, false);
});

test('strategy plan: manual SL/TP percentages override defaults, default plan matches ATR rules', () => {
  const strategy = new MomentumScalpStrategy(makeSettings());
  const custom = strategy.buildPlan({ side: 'LONG', price: 100, atr: 1, slPct: 1, tpPct: 3 });
  assert.ok(Math.abs(custom.stop - (custom.entry - 1)) < 1e-9);
  assert.ok(Math.abs(custom.take - (custom.entry + 3)) < 1e-9);

  const auto = strategy.buildPlan({ side: 'SHORT', price: 100, atr: 1 });
  // atrStopMult 1.5 => stop distance 1.5, takeProfitR 2 => take distance 3.
  assert.ok(Math.abs(auto.stop - (auto.entry + 1.5)) < 1e-9);
  assert.ok(Math.abs(auto.take - (auto.entry - 3)) < 1e-9);
});

// Seeds the browser-storage key that PaperBroker reads (used only by the legacy-record test).
function localStorage_stub(saved) {
  globalThis.localStorage = {
    getItem: key => (key.startsWith('scalp.lab.state') ? JSON.stringify(saved) : null),
    setItem: () => {},
    removeItem: () => {}
  };
}
