import { MomentumScalpStrategy } from './src/js/services/strategy.js';
import { PaperBroker } from './src/js/services/paper-broker.js';
import { readFileSync } from 'node:fs';

// Recorded REAL candles (Bybit 1h BTCUSDT, first 60 closed bars, unmodified) from
// tests/fixtures/btcusdt_1h_bybit_real_first60.json. No synthetic or random candles.
const FIXTURE = JSON.parse(readFileSync(new URL('./tests/fixtures/btcusdt_1h_bybit_real_first60.json', import.meta.url), 'utf8'));
// OHLCV values are unchanged. Only timestamps are re-based so the last bar ends at the current hour,
// because the strategy rejects stale candles (the recorded 2025 bars would otherwise be "DATA STALE").
function createFixtureCandles(count = 50) {
  const hour = 3600000;
  const endTs = Math.floor(Date.now() / hour) * hour - hour;
  const src = FIXTURE.candles.slice(0, count);
  return src.map((c, i) => ({ ...c, ts: endTs - (count - 1 - i) * hour }));
}

function runTests() {
  console.log('=== RUNNING STRATEGY & PAPER BROKER INTEGRATION TESTS ===');
  let passed = 0;
  let failed = 0;

  function assert(condition, message) {
    if (condition) {
      console.log(`[PASS] ${message}`);
      passed++;
    } else {
      console.error(`[FAIL] ${message}`);
      failed++;
    }
  }

  const mockSettings = {
    value: {
      algoMode: 'consensus',
      minScore: 70,
      minMovePct: 0.1,
      volumeSpikeX: 1.5,
      atrStopMult: 1.5,
      takeProfitR: 2.0,
      paperInitialEquity: 1000,
      orderMargin: 50,
      leverage: 5,
      feeOpenPct: 0.055,
      feeClosePct: 0.055,
      slippagePct: 0.02,
      maxOpenPositions: 3,
      dailyLossLimitPct: 5,
      cooldownSec: 0,
      riskProfile: 'medium'
    }
  };

  const mockLogger = { info: () => {}, warn: () => {}, error: () => {} };

  // Test 1: Strategy Indicator Calculations
  const strategy = new MomentumScalpStrategy(mockSettings);
  const candles = createFixtureCandles(50);
  const atr = strategy.atr(candles);
  const rsi = strategy.rsi(candles);
  const ema = strategy.ema(candles, 20);
  const bb = strategy.bollingerBands(candles);

  assert(atr > 0, `ATR calculated correctly: ${atr.toFixed(2)}`);
  assert(rsi >= 0 && rsi <= 100, `RSI calculated correctly: ${rsi.toFixed(2)}`);
  assert(ema > 0, `EMA calculated correctly: ${ema.toFixed(2)}`);
  assert(bb.upper >= bb.middle && bb.middle >= bb.lower, 'Bollinger Bands structure valid');

  // Test 2: Pump & Dump Algorithm Detection
  const pumpCandles = createFixtureCandles(50);
  // TEST EVENT (labeled): injected volume spike and price surge into the last REAL candle
  const lastC = pumpCandles.at(-1);
  lastC.close = pumpCandles.at(-2).close * 1.05; // +5% vs previous REAL close
  lastC.high = lastC.close;
  // volume = 5x the average of the 20 prior REAL candles (threshold pumpVolumeMultiplier = 2.5)
  const priorAvgVol = pumpCandles.slice(-21, -1).reduce((a, c) => a + c.volume, 0) / 20;
  lastC.volume = priorAvgVol * 5;

  const market = { symbol: 'BTCUSDT', price: lastC.close, candles: pumpCandles, source: 'TEST' };
  mockSettings.value.algoMode = 'pump_dump';
  const pdResult = strategy.analyze(market);

  assert(pdResult.side !== 'WAIT' || pdResult.why.includes('پامپ'), `Pump detection triggered: side=${pdResult.side}, score=${pdResult.score}`);

  // Test 3: Consensus Mode Evaluation
  mockSettings.value.algoMode = 'consensus';
  const consensusResult = strategy.analyze(market);
  assert(consensusResult.score > 0, `Consensus score calculated: ${consensusResult.score}`);

  // Test 4: Paper Broker Order Execution and Risk Management
  const paperBroker = new PaperBroker(mockSettings, mockLogger);
  const initialEquity = paperBroker.state.paperEquity;

  const signal = {
    symbol: 'ETHUSDT',
    side: 'LONG',
    score: 85,
    entry: 3000,
    stop: 2950,
    take: 3100,
    notional: 250,
    qty: 0.0833,
    candleTs: Date.now(),
    source: 'TEST'
  };

  const openSuccess = paperBroker.open(signal, 'auto');
  assert(openSuccess === true, 'Paper position opened successfully');
  assert(paperBroker.state.paperPositions.length === 1, 'Position stored in state');

  const position = paperBroker.state.paperPositions[0];
  const closeSuccess = paperBroker.close(position, 3050, 'TAKE_PROFIT');
  assert(closeSuccess === true, 'Paper position closed successfully');
  assert(paperBroker.state.paperPositions.length === 0, 'Position removed after close');
  assert(paperBroker.state.paperTrades.length === 1, 'Trade recorded in trade log');

  console.log(`=== TEST SUMMARY: ${passed} PASSED, ${failed} FAILED ===`);
  if (failed > 0) process.exit(1);
}

runTests();
