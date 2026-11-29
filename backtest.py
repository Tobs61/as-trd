"""
backtest.py
-----------
2-Year Historical Backtester for the BTC/USDT Paper-Trading Strategy.

Features:
- Downloads 2 years of historical BTC/USDT candles via ccxt and caches them
  under `data_cache/` so subsequent runs are instant.
- Enforces strict anti-lookahead bias: signals at bar `t` are evaluated using
  only completed candles up to `t` (equivalent to live `iloc[-2]`), and macro
  4h EMA_200 alignment uses only the most recently *closed* 4h bar.
- Simulates exact trading friction: 0.1% fee per trade, 0.05% slippage per fill,
  2% risk-based sizing capped at MAX_POSITION_PCT (25% of equity), and the 5%
  daily max drawdown kill-switch.
- Supports both `--mode baseline` (legacy 15m fixed-2% stop) and
  `--mode upgraded` (1h + 4h EMA_200 macro filter + dynamic ATR trailing stop).

Usage:
    python backtest.py                 # Runs active/upgraded strategy
    python backtest.py --mode baseline # Runs legacy 15m baseline for comparison
    python backtest.py --compare       # Runs both baseline & upgraded side-by-side
"""

import argparse
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

import ccxt
import numpy as np
import pandas as pd

import config

CACHE_DIR = "data_cache"


def ema_series(series: pd.Series, length: int) -> pd.Series:
    return series.ewm(span=length, adjust=False, min_periods=length).mean()


def rsi_series(series: pd.Series, length: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / length, adjust=False, min_periods=length).mean()
    avg_loss = loss.ewm(alpha=1.0 / length, adjust=False, min_periods=length).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(100.0).where(avg_gain.notna(), np.nan)


def atr_series(df: pd.DataFrame, length: int = 14) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / length, adjust=False, min_periods=length).mean()


def _timeframe_ms(timeframe: str) -> int:
    unit = timeframe[-1].lower()
    val = int(timeframe[:-1])
    mult = {"m": 60_000, "h": 3_600_000, "d": 86_400_000}[unit]
    return val * mult


def fetch_or_load_historical_ohlcv(
    symbol: str = config.SYMBOL,
    timeframe: str = "1h",
    years: float = 2.0,
    warmup_days: int = 40,
) -> Tuple[pd.DataFrame, str]:
    """
    Load 2 years (+ warmup buffer) of historical OHLCV from `data_cache/`, or
    download via ccxt if not cached.

    Tries Kraken first; because Kraken's public `/0/public/OHLC` endpoint caps
    history at the latest ~720 bars, automatically falls back to Binance/Coinbase/OKX
    to obtain the full 2-year window when needed.
    """
    os.makedirs(CACHE_DIR, exist_ok=True)
    safe_sym = symbol.replace("/", "_")
    cache_path = os.path.join(CACHE_DIR, f"{safe_sym}_{timeframe}_2y.csv")

    if os.path.exists(cache_path):
        df = pd.read_csv(cache_path, parse_dates=["timestamp"])
        df = df.set_index("timestamp").sort_index()
        return df, f"cache ({cache_path})"

    tf_ms = _timeframe_ms(timeframe)
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    total_days = int(round(years * 365)) + warmup_days
    start_ms = now_ms - total_days * 86_400_000

    # Try Kraken first, then exchanges supporting deep OHLCV pagination
    candidates = [
        ("kraken", "BTC/USDT", 720),
        ("binance", "BTC/USDT", 1000),
        ("coinbase", "BTC/USDT", 300),
        ("okx", "BTC/USDT", 300),
    ]

    for ex_id, ex_symbol, page_limit in candidates:
        try:
            ex_cls = getattr(ccxt, ex_id)
            ex = ex_cls({"enableRateLimit": True, "timeout": 15_000})

            probe = ex.fetch_ohlcv(ex_symbol, timeframe=timeframe, since=start_ms, limit=page_limit)
            if not probe:
                continue

            # Kraken caps public OHLC at last ~720 candles regardless of `since`
            if abs(probe[0][0] - start_ms) > 7 * 86_400_000:
                print(
                    f"[Data] {ex_id} public OHLC only goes back to "
                    f"{datetime.fromtimestamp(probe[0][0] / 1000, tz=timezone.utc).date()} "
                    f"(REST cap). Falling back to full-history exchange..."
                )
                continue

            print(f"[Data] Downloading {years:.1f}y (+{warmup_days}d warmup) of {ex_symbol} {timeframe} from {ex_id}...")
            all_rows = list(probe)
            cursor = probe[-1][0] + tf_ms

            while cursor < now_ms - tf_ms:
                batch = ex.fetch_ohlcv(ex_symbol, timeframe=timeframe, since=cursor, limit=page_limit)
                if not batch:
                    break
                last_ts = batch[-1][0]
                if last_ts < cursor:
                    break
                all_rows.extend(batch)
                cursor = last_ts + tf_ms
                if ex.rateLimit:
                    time.sleep(ex.rateLimit / 1000.0)

            df = pd.DataFrame(
                all_rows, columns=["timestamp_ms", "open", "high", "low", "close", "volume"]
            )
            df["timestamp"] = pd.to_datetime(df["timestamp_ms"], unit="ms", utc=True)
            df = df.drop_duplicates(subset=["timestamp_ms"]).sort_values("timestamp_ms")
            df = df.set_index("timestamp")[["open", "high", "low", "close", "volume"]].astype(float)

            # Drop the currently forming candle
            df = df.iloc[:-1]
            df.to_csv(cache_path)
            print(f"[Data] Saved {len(df):,} {timeframe} candles to {cache_path}")
            return df, ex_id

        except Exception as exc:
            print(f"[Data] Failed on {ex_id}: {exc}")
            continue

    raise RuntimeError("Unable to download 2-year historical OHLCV from any ccxt exchange.")


def build_macro_4h_filter(df_1h: pd.DataFrame, macro_ema_period: int = 200) -> pd.Series:
    """
    Resample 1h candles into 4h candles without look-ahead bias:
    Each 1h candle closing at `T_1h` is matched ONLY to the latest 4h candle
    whose close timestamp `T_4h <= T_1h`.
    """
    df_1h_close = df_1h.copy()
    df_1h_close["close_ts"] = df_1h_close.index + pd.Timedelta(hours=1)

    df_4h = (
        df_1h.resample("4h", label="left", closed="left")
        .agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
        .dropna()
    )
    df_4h["macro_ema"] = ema_series(df_4h["close"], macro_ema_period)
    df_4h["macro_bullish"] = df_4h["close"] > df_4h["macro_ema"]
    df_4h["close_ts_4h"] = df_4h.index + pd.Timedelta(hours=4)

    aligned = pd.merge_asof(
        df_1h_close[["close_ts"]].reset_index(),
        df_4h[["close_ts_4h", "macro_bullish", "close", "macro_ema"]].rename(
            columns={"close": "macro_close"}
        ),
        left_on="close_ts",
        right_on="close_ts_4h",
        direction="backward",
    ).set_index("timestamp")

    return aligned["macro_bullish"].fillna(False)


def run_backtest(
    mode: str = "upgraded",
    ema_fast: int = config.EMA_FAST,
    ema_slow: int = config.EMA_SLOW,
    rsi_period: int = config.RSI_PERIOD,
    rsi_lower: float = config.RSI_LOWER,
    rsi_upper: float = config.RSI_UPPER,
    atr_period: int = 14,
    atr_mult: float = 2.5,
    macro_ema_period: int = 200,
    use_macro_filter: bool = True,
    max_position_pct: float = config.MAX_POSITION_PCT,
    risk_per_trade: float = config.RISK_PER_TRADE,
    daily_max_dd: float = config.DAILY_MAX_DRAWDOWN,
    eval_years: float = 2.0,
) -> Dict[str, float]:
    """
    Simulate the strategy bar-by-bar over a strict 2-year evaluation window.
    """
    if mode == "baseline":
        timeframe = "15m"
        warmup_days = 10
        ema_fast = 20
        ema_slow = 50
        rsi_period = 14
        rsi_lower = 50.0
        rsi_upper = 70.0
    else:
        timeframe = "1h"
        warmup_days = 40

    raw_df, data_source = fetch_or_load_historical_ohlcv(
        symbol=config.SYMBOL,
        timeframe=timeframe,
        years=eval_years,
        warmup_days=warmup_days,
    )

    df = raw_df.copy()
    df["ema_fast"] = ema_series(df["close"], ema_fast)
    df["ema_slow"] = ema_series(df["close"], ema_slow)
    df["rsi"] = rsi_series(df["close"], rsi_period)
    df["atr"] = atr_series(df, atr_period)

    if mode != "baseline" and use_macro_filter:
        df["macro_bullish"] = build_macro_4h_filter(df, macro_ema_period=macro_ema_period)
    else:
        df["macro_bullish"] = True

    # Exact 2-year evaluation window (after warmup indicators stabilize)
    end_ts = df.index[-1]
    start_eval_ts = end_ts - pd.Timedelta(days=int(round(eval_years * 365)))
    eval_indices = np.where(df.index >= start_eval_ts)[0]
    first_idx = max(int(eval_indices[0]), 2)

    cash = config.STARTING_BALANCE
    pos_qty = 0.0
    pos_entry_price = 0.0
    pos_entry_fee = 0.0
    highest_price = 0.0
    trailing_stop = 0.0

    total_fees = 0.0
    trade_pnls: List[float] = []
    equity_curve: List[float] = []

    current_day = None
    daily_start_equity = config.STARTING_BALANCE
    kill_switch_active = False

    closes = df["close"].to_numpy()
    ema_f = df["ema_fast"].to_numpy()
    ema_s = df["ema_slow"].to_numpy()
    rsis = df["rsi"].to_numpy()
    atrs = df["atr"].to_numpy()
    macro_ok = df["macro_bullish"].to_numpy()
    timestamps = df.index

    for i in range(first_idx, len(df)):
        ts = timestamps[i]
        price = float(closes[i])

        if np.isnan(ema_f[i]) or np.isnan(ema_s[i]) or np.isnan(ema_f[i - 1]) or np.isnan(ema_s[i - 1]) or np.isnan(rsis[i]):
            equity_curve.append(cash + pos_qty * price)
            continue

        day_str = ts.strftime("%Y-%m-%d")
        mark_equity = cash + pos_qty * price
        if day_str != current_day:
            current_day = day_str
            daily_start_equity = mark_equity
            kill_switch_active = False

        # Daily drawdown check
        dd = max(0.0, (daily_start_equity - mark_equity) / daily_start_equity) if daily_start_equity > 0 else 0.0
        if dd >= daily_max_dd:
            kill_switch_active = True

        # Kill-switch force exit
        if kill_switch_active and pos_qty > 0:
            exec_px = price * (1.0 - config.SLIPPAGE_RATE)
            gross = pos_qty * exec_px
            fee = gross * config.FEE_RATE
            net = gross - fee
            pnl = net - (pos_qty * pos_entry_price + pos_entry_fee)
            cash += net
            total_fees += fee
            trade_pnls.append(pnl)
            pos_qty = 0.0
            equity_curve.append(cash)
            continue

        bullish_cross = (ema_f[i - 1] <= ema_s[i - 1]) and (ema_f[i] > ema_s[i])
        bearish_cross = (ema_f[i - 1] >= ema_s[i - 1]) and (ema_f[i] < ema_s[i])
        rsi_in_zone = rsi_lower <= rsis[i] <= rsi_upper

        if pos_qty > 0:
            highest_price = max(highest_price, price)
            if mode == "baseline":
                trailing_stop = highest_price * (1.0 - 0.02)
            else:
                atr_val = float(atrs[i]) if not np.isnan(atrs[i]) else price * 0.02
                candidate_stop = highest_price - (atr_mult * atr_val)
                trailing_stop = max(trailing_stop, candidate_stop)

            if price <= trailing_stop or bearish_cross:
                exec_px = price * (1.0 - config.SLIPPAGE_RATE)
                gross = pos_qty * exec_px
                fee = gross * config.FEE_RATE
                net = gross - fee
                pnl = net - (pos_qty * pos_entry_price + pos_entry_fee)
                cash += net
                total_fees += fee
                trade_pnls.append(pnl)
                pos_qty = 0.0

        elif not kill_switch_active:
            if bullish_cross and rsi_in_zone and bool(macro_ok[i]):
                exec_px = price * (1.0 + config.SLIPPAGE_RATE)
                equity = cash
                if mode == "baseline":
                    stop_dist = exec_px * 0.02
                else:
                    atr_val = float(atrs[i]) if not np.isnan(atrs[i]) else exec_px * 0.02
                    stop_dist = max(atr_mult * atr_val, exec_px * 0.005)

                risk_qty = (equity * risk_per_trade) / stop_dist
                capped_qty = (equity * max_position_pct) / exec_px
                max_aff_qty = (cash * 0.9999) / (exec_px * (1.0 + config.FEE_RATE))
                qty = min(risk_qty, capped_qty, max_aff_qty)

                if qty > 0:
                    notional = qty * exec_px
                    fee = notional * config.FEE_RATE
                    cash -= notional + fee
                    total_fees += fee
                    pos_qty = qty
                    pos_entry_price = exec_px
                    pos_entry_fee = fee
                    highest_price = price
                    if mode == "baseline":
                        trailing_stop = price * (1.0 - 0.02)
                    else:
                        atr_val = float(atrs[i]) if not np.isnan(atrs[i]) else price * 0.02
                        trailing_stop = price - (atr_mult * atr_val)

        equity_curve.append(cash + pos_qty * price)

    # Mark final open position at end of period (or close cleanly for summary)
    final_price = float(closes[-1])
    ending_equity = cash + pos_qty * final_price

    start_price = float(closes[first_idx])
    buy_hold_return_pct = ((final_price - start_price) / start_price) * 100.0
    total_return_pct = ((ending_equity - config.STARTING_BALANCE) / config.STARTING_BALANCE) * 100.0

    wins = [p for p in trade_pnls if p > 0]
    losses = [p for p in trade_pnls if p <= 0]
    total_trades = len(trade_pnls)
    win_rate_pct = (len(wins) / total_trades * 100.0) if total_trades > 0 else 0.0
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (float("inf") if gross_profit > 0 else 0.0)

    eq_arr = np.array(equity_curve, dtype=float)
    running_peak = np.maximum.accumulate(eq_arr)
    drawdowns = (running_peak - eq_arr) / np.where(running_peak > 0, running_peak, 1.0)
    max_drawdown_pct = float(np.max(drawdowns) * 100.0) if len(drawdowns) > 0 else 0.0

    return {
        "mode": mode,
        "timeframe": timeframe,
        "source": data_source,
        "start_date": str(timestamps[first_idx].date()),
        "end_date": str(timestamps[-1].date()),
        "starting_equity": config.STARTING_BALANCE,
        "ending_equity": ending_equity,
        "total_return_pct": total_return_pct,
        "buy_hold_return_pct": buy_hold_return_pct,
        "total_trades": total_trades,
        "win_rate_pct": win_rate_pct,
        "profit_factor": profit_factor,
        "total_fees_paid": total_fees,
        "max_drawdown_pct": max_drawdown_pct,
    }


def print_summary_table(results: List[Dict[str, float]]) -> None:
    print("\n" + "=" * 86)
    print(f"{'2-YEAR HISTORICAL BACKTEST SUMMARY (BTC/USDT)':^86}")
    print("=" * 86)
    for r in results:
        label = (
            "BASELINE (15m EMA 20/50 + RSI 50-70 + Fixed 2% Stop)"
            if r["mode"] == "baseline"
            else "UPGRADED (1h + 4h EMA_200 Filter + Dynamic ATR Stop)"
        )
        print(f"\nStrategy   : {label}")
        print(f"Period     : {r['start_date']} -> {r['end_date']}  |  Data: {r['source']}")
        print("-" * 86)
        print(f"  Starting Equity     : ${r['starting_equity']:>12,.2f} {config.ACCOUNT_CURRENCY}")
        print(f"  Ending Equity       : ${r['ending_equity']:>12,.2f} {config.ACCOUNT_CURRENCY}")
        print(f"  Total Return %      : {r['total_return_pct']:>+12.2f}%")
        print(f"  Buy & Hold Return % : {r['buy_hold_return_pct']:>+12.2f}%")
        print(f"  Total Trades        : {r['total_trades']:>12d}")
        print(f"  Win Rate %          : {r['win_rate_pct']:>12.2f}%")
        pf_str = f"{r['profit_factor']:>12.2f}" if r["profit_factor"] != float("inf") else "         inf"
        print(f"  Profit Factor       : {pf_str}")
        print(f"  Total Fees Paid     : ${r['total_fees_paid']:>12,.2f} {config.ACCOUNT_CURRENCY}")
        print(f"  Max Drawdown %      : {r['max_drawdown_pct']:>12.2f}%")
    print("=" * 86 + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="BTC/USDT 2-Year Paper-Trading Backtester")
    parser.add_argument(
        "--mode",
        choices=["baseline", "upgraded"],
        default="upgraded",
        help="Strategy variant to backtest (default: upgraded)",
    )
    parser.add_argument(
        "--compare",
        action="store_true",
        help="Run both baseline (15m) and upgraded (1h) backtests side-by-side",
    )
    args = parser.parse_args()

    if args.compare:
        res_base = run_backtest(mode="baseline")
        res_upg = run_backtest(
            mode="upgraded",
            ema_fast=config.EMA_FAST,
            ema_slow=config.EMA_SLOW,
            rsi_lower=config.RSI_LOWER,
            rsi_upper=config.RSI_UPPER,
            atr_period=getattr(config, "ATR_PERIOD", 14),
            atr_mult=getattr(config, "ATR_MULTIPLIER", 2.5),
            macro_ema_period=getattr(config, "MACRO_EMA_PERIOD", 200),
        )
        print_summary_table([res_base, res_upg])
    else:
        res = run_backtest(
            mode=args.mode,
            ema_fast=config.EMA_FAST,
            ema_slow=config.EMA_SLOW,
            rsi_lower=config.RSI_LOWER,
            rsi_upper=config.RSI_UPPER,
            atr_period=getattr(config, "ATR_PERIOD", 14),
            atr_mult=getattr(config, "ATR_MULTIPLIER", 2.5),
            macro_ema_period=getattr(config, "MACRO_EMA_PERIOD", 200),
        )
        print_summary_table([res])


if __name__ == "__main__":
    main()
