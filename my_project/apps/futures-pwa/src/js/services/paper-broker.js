import { STORAGE_KEYS } from '../core/config.js';
import { readJson, uid, writeJson } from '../core/utils.js';

// Stop kinds map to exit reasons. Only a stop that was raised by the trailing
// rule (after fee-aware activation + min hold) may be reported as a trail exit.
export const STOP_REASON = Object.freeze({
  INITIAL_SL: 'SL_HARD_STOP',
  BREAKEVEN: 'BREAKEVEN_STOP',
  TRAIL: 'PROFIT_TRAIL_REVERSED'
});

const REJECT_MESSAGES = Object.freeze({
  WAIT: 'سیگنال WAIT است؛ معامله‌ای ثبت نشد',
  DAILY_LOSS_LIMIT: 'حد ضرر روزانه تمام شده است',
  MAX_POSITIONS: 'حداکثر تعداد پوزیشن همزمان پر است',
  DUPLICATE_SYMBOL: 'این ارز پوزیشن باز دارد؛ پوزیشن دوم روی همان ارز مجاز نیست',
  COOLDOWN: 'Cooldown این ارز هنوز تمام نشده است',
  STALE_DATA: 'دیتای کندل قدیمی است (بیش از ۲ تایم‌فریم)؛ سیگنال صادر نشد'
});

const finiteOr = (value, fallback) => (Number.isFinite(Number(value)) ? Number(value) : fallback);

// Fields copied from a signal into position/trade records for forensics.
const INDICATOR_KEYS = ['rsi', 'atr', 'atrPct', 'volX', 'movePct', 'oneCandlePct', 'emaFast', 'emaSlow', 'macdHist'];
export const pickIndicators = (signal) => {
  if (!signal) return null;
  const source = signal.indicators || signal;
  const out = {};
  for (const key of INDICATOR_KEYS) {
    if (source[key] !== undefined && source[key] !== null) out[key] = Number(source[key]);
  }
  return out;
};

const normaliseSource = (value) => (value === 'MANUAL' ? 'MANUAL' : 'AUTO');

export class PaperBroker {
  constructor(settings, logger) {
    this.s = settings;
    this.log = logger;
    this.lastRejection = null;
    const saved = readJson(STORAGE_KEYS.state, null);
    this.state = this.normalise(saved || this.initial());
    this.migrateDay();
  }

  initial() {
    const equity = Number(this.s.value.paperInitialEquity);
    return {
      paperEquity: equity,
      paperPositions: [],
      paperTrades: [],
      realOrders: [],
      lastCooldown: {},
      profileStarts: {},
      feesPaid: 0,
      day: new Date().toDateString(),
      dayStartEquity: equity
    };
  }

  // Legacy records: `source` used to hold the data feed name ("BYBIT LIVE").
  // It now holds AUTO/MANUAL; the feed name moves to `dataSource`.
  normaliseRecord(item) {
    const tagged = item.source === 'AUTO' || item.source === 'MANUAL';
    return {
      ...item,
      riskProfile: item.riskProfile || 'medium',
      source: normaliseSource(item.source),
      dataSource: item.dataSource ?? (tagged ? null : (item.source ?? null))
    };
  }

  normalise(saved) {
    const base = this.initial();
    const positions = Array.isArray(saved.paperPositions)
      ? saved.paperPositions.map(position => ({
        ...this.normaliseRecord(position),
        stopKind: position.stopKind || 'INITIAL_SL',
        trailActive: !!position.trailActive
      }))
      : [];
    const trades = Array.isArray(saved.paperTrades)
      ? saved.paperTrades.map(trade => this.normaliseRecord(trade))
      : [];
    const profileStarts = saved.profileStarts && typeof saved.profileStarts === 'object'
      ? { ...saved.profileStarts }
      : {};
    // Existing v3 history predates profile tags; treat it as the default medium run.
    if (trades.length && profileStarts.medium === undefined) profileStarts.medium = Number(this.s.value.paperInitialEquity);
    return {
      ...base,
      ...saved,
      paperPositions: positions,
      paperTrades: trades,
      realOrders: Array.isArray(saved.realOrders) ? saved.realOrders : [],
      lastCooldown: saved.lastCooldown && typeof saved.lastCooldown === 'object' ? saved.lastCooldown : {},
      profileStarts,
      feesPaid: Number.isFinite(Number(saved.feesPaid)) ? Number(saved.feesPaid) : 0
    };
  }

  save() {
    writeJson(STORAGE_KEYS.state, this.state);
  }

  reset() {
    this.state = this.initial();
    this.save();
  }

  migrateDay() {
    const today = new Date().toDateString();
    if (this.state.day !== today) {
      this.state.day = today;
      this.state.dayStartEquity = this.state.paperEquity;
      this.save();
    }
  }

  hasOpenPosition(symbol) {
    return this.state.paperPositions.some(position => position.symbol === symbol);
  }

  oneWayFee(notional, percentage) {
    return Math.abs(Number(notional)) * (Number(percentage) / 100);
  }

  grossPnl(position, mark) {
    const direction = position.side === 'LONG' ? 1 : -1;
    return (Number(mark) - Number(position.entry)) * direction * Number(position.qty);
  }

  closeFee(position, mark) {
    return this.oneWayFee(Number(mark) * Number(position.qty), this.s.value.feeClosePct);
  }

  // This is the cash/equity delta at a mark. Opening fee is already removed
  // from paperEquity when the position is opened, so it is not removed twice.
  markToMarketDelta(position, mark) {
    return this.grossPnl(position, mark) - this.closeFee(position, mark);
  }

  // Net PnL shown for validation: gross movement minus both entry and exit fees.
  netPnl(position, mark) {
    return this.grossPnl(position, mark)
      - Number(position.openFee || 0)
      - this.closeFee(position, mark);
  }

  minNetProfitUsd(position) {
    return Math.abs(Number(position.notional)) * (finiteOr(this.s.value.minNetProfitPct, 0.10) / 100);
  }

  slippageUsd(position) {
    return Math.abs(Number(position.notional)) * (finiteOr(this.s.value.slippagePct, 0) / 100);
  }

  // Estimated net PnL if the position were closed at `mark`:
  // gross - entry fee - exit fee - slippage. Breakeven/trail engage only when this is >= minNetProfit.
  estimatedNetPnl(position, mark) {
    return this.grossPnl(position, mark)
      - Number(position.openFee || 0)
      - this.closeFee(position, mark)
      - this.slippageUsd(position);
  }

  // Price at which a close yields exactly (slippage + minimum net profit) after both fees.
  // Solved analytically so the level is independent of the tick that triggers it.
  lockPrice(position) {
    const entry = Number(position.entry);
    const qty = Number(position.qty);
    if (!(qty > 0)) return entry;
    const buffer = Number(position.openFee || 0) + this.slippageUsd(position) + this.minNetProfitUsd(position);
    const perUnit = buffer / qty;
    const exitFeeRate = finiteOr(this.s.value.feeClosePct, 0) / 100;
    return position.side === 'LONG'
      ? (entry + perUnit) / (1 - exitFeeRate)
      : (entry - perUnit) / (1 + exitFeeRate);
  }

  // Returns null when a new position may be opened, otherwise a reason code.
  rejectReason(signal) {
    const s = this.s.value;
    if (!signal || signal.side === 'WAIT') return 'WAIT';
    if (signal.stale) return 'STALE_DATA';
    if (this.dailyLossExceeded()) return 'DAILY_LOSS_LIMIT';
    if (this.state.paperPositions.length >= Number(s.maxOpenPositions)) return 'MAX_POSITIONS';
    // One open position per symbol, manual or automatic.
    if (this.hasOpenPosition(signal.symbol)) return 'DUPLICATE_SYMBOL';
    // Cooldown starts when the previous position on this symbol is CLOSED.
    const cooldownMs = Number(s.cooldownSec) * 1000;
    const lastClosed = Number(this.state.lastCooldown[signal.symbol] || 0);
    if (Date.now() - lastClosed < cooldownMs) return 'COOLDOWN';
    return null;
  }

  rejectMessage(code) {
    return REJECT_MESSAGES[code] || code || '';
  }

  dailyLossExceeded() {
    const start = Number(this.state.dayStartEquity);
    if (!(start > 0)) return true;
    return ((start - Number(this.state.paperEquity)) / start * 100) >= Number(this.s.value.dailyLossLimitPct);
  }

  canOpen(signal) {
    return !this.rejectReason(signal);
  }

  // origin: 'auto' (signal engine) or 'manual' (user). Both go through the same risk checks.
  open(signal, origin = 'auto') {
    this.lastRejection = this.rejectReason(signal);
    if (this.lastRejection) return false;
    if (!(Number(signal.qty) > 0) || !Number.isFinite(Number(signal.stop))) {
      this.lastRejection = 'INVALID_PLAN';
      return false;
    }

    const openFee = this.oneWayFee(signal.notional, this.s.value.feeOpenPct);
    const riskProfile = this.s.value.riskProfile || 'medium';
    if (!Object.prototype.hasOwnProperty.call(this.state.profileStarts, riskProfile)) {
      this.state.profileStarts[riskProfile] = this.state.paperEquity;
    }
    this.state.paperEquity -= openFee;
    this.state.feesPaid += openFee;
    const position = {
      id: uid(),
      symbol: signal.symbol,
      side: signal.side,
      entry: Number(signal.entry),
      qty: Number(signal.qty),
      notional: Number(signal.notional),
      stop: Number(signal.stop),
      initialStop: Number(signal.stop),
      take: signal.take === null || signal.take === undefined ? null : Number(signal.take),
      stopKind: 'INITIAL_SL',
      trailActive: false,
      atr: finiteOr(signal.atr, 0),
      openFee,
      openedAt: Date.now(),
      source: normaliseSource(origin === 'manual' ? 'MANUAL' : 'AUTO'),
      dataSource: signal.source ?? null,
      entryReason: signal.why || '',
      score: signal.score,
      riskProfile,
      signalId: signal.signalId,
      candleTs: signal.candleTs,
      indicators: pickIndicators(signal),
      highWater: Number(signal.entry),
      lowWater: Number(signal.entry),
      maxUnrealizedGross: 0,
      maxUnrealizedPnl: 0
    };
    position.maxUnrealizedPnl = this.netPnl(position, position.entry);
    this.state.paperPositions.push(position);
    this.save();
    this.log.info('PAPER OPEN', {
      symbol: position.symbol,
      side: position.side,
      source: position.source,
      entry: position.entry,
      qty: position.qty,
      score: position.score,
      feeOpen: openFee,
      dataSource: position.dataSource
    });
    return true;
  }

  // context: { signal?, now? } — signal supplies exit-time indicators for forensics.
  close(position, mark, reason = 'USER_CLOSE', context = {}) {
    const exit = Number(mark);
    if (!Number.isFinite(exit) || exit <= 0) return false;
    const now = Number.isFinite(Number(context.now)) ? Number(context.now) : Date.now();
    const gross = this.grossPnl(position, exit);
    const feeClose = this.closeFee(position, exit);
    const feeOpen = Number(position.openFee || 0);
    const net = gross - feeOpen - feeClose;

    // openFee has already been charged; here we settle gross PnL and exit fee.
    this.state.paperEquity += gross - feeClose;
    this.state.feesPaid += feeClose;
    this.state.paperPositions = this.state.paperPositions.filter(item => item.id !== position.id);
    // Cooldown is measured from the close of this position.
    this.state.lastCooldown[position.symbol] = now;

    const maxUnrealizedGross = Math.max(finiteOr(position.maxUnrealizedGross, 0), gross);
    const maxUnrealizedPnl = Math.max(finiteOr(position.maxUnrealizedPnl, net), net);
    const trade = {
      id: position.id,
      time: now,
      closedAt: now,
      openedAt: Number(position.openedAt),
      durationSec: Math.max(0, Math.round((now - Number(position.openedAt)) / 1000)),
      symbol: position.symbol,
      side: position.side,
      source: normaliseSource(position.source),
      dataSource: position.dataSource ?? null,
      riskProfile: position.riskProfile || this.s.value.riskProfile || 'legacy',
      entry: Number(position.entry),
      exit,
      qty: Number(position.qty),
      notional: Number(position.notional),
      grossPnl: gross,
      feeOpen,
      feeClose,
      fees: feeOpen + feeClose,
      pnl: net,
      reason,
      exitReason: reason,
      score: position.score,
      entryReason: position.entryReason || '',
      initialStop: position.initialStop ?? null,
      stop: position.stop ?? null,
      take: position.take ?? null,
      stopKind: position.stopKind || 'INITIAL_SL',
      trailActive: !!position.trailActive,
      maxUnrealizedGross,
      maxUnrealizedPnl,
      entryIndicators: position.indicators || null,
      exitIndicators: pickIndicators(context.signal),
      signalId: position.signalId ?? null,
      candleTs: position.candleTs ?? null
    };
    this.state.paperTrades.unshift(trade);
    this.state.paperTrades = this.state.paperTrades.slice(0, 350);
    this.save();
    this.log.info('PAPER CLOSE', {
      symbol: position.symbol,
      side: position.side,
      source: trade.source,
      exit,
      gross,
      fees: trade.fees,
      net,
      reason
    });
    return true;
  }

  // Raise (LONG) / lower (SHORT) the protective stop only; it never loosens.
  raiseStop(position, candidate, kind) {
    if (!Number.isFinite(candidate)) return false;
    const current = Number(position.stop);
    const better = position.side === 'LONG' ? candidate > current : candidate < current;
    if (!better) return false;
    position.stop = candidate;
    position.stopKind = kind;
    return true;
  }

  // Called on every tick scan (about every 5s). Stop-loss protection is always active.
  // Breakeven/trail use the live tick only; stale candle extremes never move a stop.
  updateStops(marketMap, signalsMap, now = Date.now()) {
    const s = this.s.value;
    const minHoldSec = Math.max(0, finiteOr(s.trailMinHoldSec, 180));
    const trailMult = Math.max(0, finiteOr(s.trailAtrMult, 0.5));

    for (const position of [...this.state.paperPositions]) {
      const market = marketMap.get(position.symbol);
      if (!market) continue;
      const mark = Number(market.price);
      if (!Number.isFinite(mark) || mark <= 0) continue;
      const signal = signalsMap ? signalsMap.get(position.symbol) : null;
      const isLong = position.side === 'LONG';
      const entry = Number(position.entry);

      // Candle extremes are used only for the initial SL, and only when the candle is fresh.
      const candle = market.lastCandle || {};
      const candleFresh = !!signal && !signal.stale;
      const high = candleFresh ? finiteOr(candle.high, mark) : mark;
      const low = candleFresh ? finiteOr(candle.low, mark) : mark;

      // Best live tick (forensics + trail reference). No candle data here.
      if (!Number.isFinite(Number(position.highWater))) position.highWater = entry;
      if (!Number.isFinite(Number(position.lowWater))) position.lowWater = entry;
      position.highWater = Math.max(Number(position.highWater), mark);
      position.lowWater = Math.min(Number(position.lowWater), mark);

      // Forensics: best floating PnL seen during the life of the trade (tick-based).
      const grossAtMark = this.grossPnl(position, mark);
      const netAtMark = this.netPnl(position, mark);
      position.maxUnrealizedGross = Math.max(finiteOr(position.maxUnrealizedGross, grossAtMark), grossAtMark);
      position.maxUnrealizedPnl = Math.max(finiteOr(position.maxUnrealizedPnl, netAtMark), netAtMark);

      const atr = signal && Number(signal.atr) > 0
        ? Number(signal.atr)
        : (Number(position.atr) > 0 ? Number(position.atr) : mark * 0.005);
      const holdSec = Math.max(0, (now - Number(position.openedAt)) / 1000);
      // isInProfit: estimated NET pnl (after entry fee, exit fee, slippage) must reach the minimum net profit.
      const isInProfit = this.estimatedNetPnl(position, mark) >= this.minNetProfitUsd(position);

      let exit = null;
      let reason = '';

      // 1. Stop-loss family, checked against the stop as it stood at the start of this tick.
      //    Moved stops (BREAKEVEN / TRAIL) are checked on the tick price only.
      const stop = Number(position.stop);
      const kind = position.stopKind || 'INITIAL_SL';
      const touched = kind === 'INITIAL_SL'
        ? (isLong ? (mark <= stop || low <= stop) : (mark >= stop || high >= stop))
        : (isLong ? mark <= stop : mark >= stop);
      if (touched) {
        exit = stop;
        reason = STOP_REASON[kind] || STOP_REASON.INITIAL_SL;
      }

      // 2. Full take-profit target: allowed immediately, bypasses the min hold.
      if (!exit && Number.isFinite(Number(position.take))) {
        const take = Number(position.take);
        if (isLong ? mark >= take : mark <= take) {
          exit = take;
          reason = 'TAKE_PROFIT';
        }
      }

      // 3. Strong opposite signal on this symbol: close now, no hold, no trail wait.
      if (!exit && signal && signal.side !== 'WAIT' && signal.side !== position.side) {
        exit = mark;
        reason = 'TREND_REVERSED_EXIT';
      }

      // 4. Fee-aware breakeven: once estimated net PnL reaches the minimum, the stop moves
      //    to the lock price (entry + fees + slippage + minimum net profit).
      if (!exit && isInProfit) {
        this.raiseStop(position, this.lockPrice(position), 'BREAKEVEN');
      }

      // 5. Trailing: needs the fee-aware hurdle AND the minimum hold; latched once active.
      //    The stop follows the live tick: LONG = mark - distance, SHORT = mark + distance.
      //    It only ratchets toward profit. The new stop is enforced from the NEXT tick.
      if (!exit && isInProfit && holdSec >= minHoldSec) position.trailActive = true;
      if (!exit && position.trailActive) {
        const distance = atr * trailMult;
        this.raiseStop(position, isLong ? mark - distance : mark + distance, 'TRAIL');
      }

      // 6. Profit-only reversal confirmation (RSI / EMA), only once the fee-aware hurdle is passed.
      if (!exit && isInProfit && signal) {
        if (isLong) {
          const rsiReversal = signal.rsi && signal.rsi > 68 && signal.movePct < -0.15;
          const emaBearCross = signal.emaFast && signal.emaSlow && (signal.emaFast < signal.emaSlow) && (signal.volX > 1.3);
          if (rsiReversal || emaBearCross) {
            exit = mark;
            reason = rsiReversal ? 'REVERSAL_RSI_OVERBOUGHT' : 'REVERSAL_EMA_CROSS';
          }
        } else {
          const rsiReversal = signal.rsi && signal.rsi < 32 && signal.movePct > 0.15;
          const emaBullCross = signal.emaFast && signal.emaSlow && (signal.emaFast > signal.emaSlow) && (signal.volX > 1.3);
          if (rsiReversal || emaBullCross) {
            exit = mark;
            reason = rsiReversal ? 'REVERSAL_RSI_OVERSOLD' : 'REVERSAL_EMA_CROSS';
          }
        }
      }

      if (exit) this.close(position, exit, reason, { signal, now });
    }
    this.save();
  }
}
