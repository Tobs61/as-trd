"""
strategy.py
-----------
Upgraded 1h Trend-Following strategy with:
1. 1h EMA(20) / EMA(100) crossover & 1h RSI(14) momentum filter (55–75).
2. 4h Macro Trend Filter: BUY entries are allowed ONLY when the latest
   completed 4h candle closes above its 200-period EMA (EMA_200).
3. Dynamic Volatility Trailing Stop: 4.0 * ATR(14), ratcheting upward only.

CRITICAL ANTI-LOOKAHEAD BIAS DESIGN:
- Both the 1h and 4h DataFrames include the currently forming candle as `iloc[-1]`.
- We ALWAYS discard `iloc[-1]` on BOTH timeframes before computing or evaluating
  any indicator or signal.
"""

from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd

try:
    import pandas_ta as ta  # Optional acceleration on Python 3.12+
except ImportError:
    ta = None

import config


@dataclass
class SignalResult:
    """Structured output returned by strategy evaluation on completed candles."""
    action: str                     # "BUY", "SELL", or "HOLD"
    reason: str                     # Human-readable explanation of the decision
    candle_timestamp: pd.Timestamp  # Timestamp of the latest completed 1h candle
    close_price: float              # Close price of the latest completed 1h candle
    ema_fast: float                 # 20-period EMA on completed 1h candle
    ema_slow: float                 # 100-period EMA on completed 1h candle
    rsi: float                      # 14-period RSI on completed 1h candle
    atr: float                      # 14-period ATR on completed 1h candle
    macro_close: float              # Close price of latest completed 4h candle
    macro_ema: float                # 200-period EMA on latest completed 4h candle
    macro_bullish: bool             # True if completed 4h close > 4h EMA_200
    updated_highest_price: Optional[float] = None
    trailing_stop_price: Optional[float] = None


def _ema(series: pd.Series, length: int) -> pd.Series:
    if ta is not None:
        return ta.ema(series, length=length)
    return series.ewm(span=length, adjust=False, min_periods=length).mean()


def _rsi(series: pd.Series, length: int) -> pd.Series:
    if ta is not None:
        return ta.rsi(series, length=length)
    delta = series.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / length, adjust=False, min_periods=length).mean()
    avg_loss = loss.ewm(alpha=1.0 / length, adjust=False, min_periods=length).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(100.0).where(avg_gain.notna(), np.nan)


def _atr(df: pd.DataFrame, length: int) -> pd.Series:
    if ta is not None:
        return ta.atr(df["high"], df["low"], df["close"], length=length)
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


def compute_indicators(closed_df: pd.DataFrame) -> pd.DataFrame:
    """Compute EMA_FAST, EMA_SLOW, RSI_PERIOD, and ATR_PERIOD on completed 1h candles."""
    df = closed_df.copy()
    df["ema_fast"] = _ema(df["close"], length=config.EMA_FAST)
    df["ema_slow"] = _ema(df["close"], length=config.EMA_SLOW)
    df["rsi"] = _rsi(df["close"], length=config.RSI_PERIOD)
    df["atr"] = _atr(df, length=config.ATR_PERIOD)
    return df


def evaluate_macro_filter(raw_macro_df: pd.DataFrame) -> tuple[float, float, bool]:
    """
    Evaluate 4h Macro Trend Filter strictly on completed 4h candles (`iloc[:-1]`).
    Returns: (macro_close, macro_ema_200, is_macro_bullish)
    """
    if len(raw_macro_df) < config.MACRO_EMA_PERIOD + 2:
        raise ValueError(
            f"Need at least {config.MACRO_EMA_PERIOD + 2} 4h candles for macro EMA_200; "
            f"received {len(raw_macro_df)}."
        )

    closed_macro = raw_macro_df.iloc[:-1].copy()
    closed_macro["macro_ema"] = _ema(closed_macro["close"], length=config.MACRO_EMA_PERIOD)

    latest_macro = closed_macro.iloc[-1]
    macro_close = float(latest_macro["close"])
    macro_ema = float(latest_macro["macro_ema"]) if pd.notna(latest_macro["macro_ema"]) else 0.0
    macro_bullish = bool(pd.notna(latest_macro["macro_ema"]) and macro_close > macro_ema)
    return macro_close, macro_ema, macro_bullish


def evaluate_strategy(
    raw_df: pd.DataFrame,
    raw_macro_df: pd.DataFrame,
    in_position: bool,
    highest_price_since_entry: Optional[float] = None,
    current_trailing_stop: Optional[float] = None,
) -> SignalResult:
    """
    Evaluate upgraded 1h + 4h macro trend rules strictly on completed candles.
    """
    if len(raw_df) < config.EMA_SLOW + 3:
        raise ValueError(
            f"Need at least {config.EMA_SLOW + 3} 1h candles to compute indicators safely; "
            f"received {len(raw_df)}."
        )

    # Anti-lookahead guard on both 1h and 4h feeds
    closed_df = raw_df.iloc[:-1].copy()
    enriched_df = compute_indicators(closed_df)
    macro_close, macro_ema, macro_bullish = evaluate_macro_filter(raw_macro_df)

    curr = enriched_df.iloc[-1]   # Latest COMPLETED 1h candle (raw_df.iloc[-2])
    prev = enriched_df.iloc[-2]   # Previous COMPLETED 1h candle (raw_df.iloc[-3])
    candle_ts = enriched_df.index[-1]

    required_fields = ["ema_fast", "ema_slow", "rsi", "atr"]
    if curr[required_fields].isna().any() or prev[["ema_fast", "ema_slow"]].isna().any():
        return SignalResult(
            action="HOLD",
            reason="Indicators warming up (NaN values present)",
            candle_timestamp=candle_ts,
            close_price=float(curr["close"]),
            ema_fast=float(curr["ema_fast"]) if pd.notna(curr["ema_fast"]) else 0.0,
            ema_slow=float(curr["ema_slow"]) if pd.notna(curr["ema_slow"]) else 0.0,
            rsi=float(curr["rsi"]) if pd.notna(curr["rsi"]) else 0.0,
            atr=float(curr["atr"]) if pd.notna(curr["atr"]) else 0.0,
            macro_close=macro_close,
            macro_ema=macro_ema,
            macro_bullish=macro_bullish,
            updated_highest_price=highest_price_since_entry,
            trailing_stop_price=current_trailing_stop,
        )

    close_price = float(curr["close"])
    ema_fast_curr = float(curr["ema_fast"])
    ema_slow_curr = float(curr["ema_slow"])
    ema_fast_prev = float(prev["ema_fast"])
    ema_slow_prev = float(prev["ema_slow"])
    rsi_curr = float(curr["rsi"])
    atr_curr = float(curr["atr"])

    bullish_cross = (ema_fast_prev <= ema_slow_prev) and (ema_fast_curr > ema_slow_curr)
    bearish_cross = (ema_fast_prev >= ema_slow_prev) and (ema_fast_curr < ema_slow_curr)
    rsi_in_zone = config.RSI_LOWER <= rsi_curr <= config.RSI_UPPER

    # --- Exit Logic (when holding a position) ---
    if in_position:
        prev_high = highest_price_since_entry if highest_price_since_entry is not None else close_price
        updated_high = max(prev_high, close_price)

        candidate_stop = updated_high - (config.ATR_MULTIPLIER * atr_curr)
        # Ratchet stop upward only; never loosen an existing trailing stop
        trailing_stop_price = (
            max(current_trailing_stop, candidate_stop)
            if current_trailing_stop is not None
            else candidate_stop
        )

        if close_price <= trailing_stop_price:
            return SignalResult(
                action="SELL",
                reason=(
                    f"Dynamic ATR trailing stop hit (close {close_price:.2f} <= "
                    f"stop {trailing_stop_price:.2f}, peak {updated_high:.2f})"
                ),
                candle_timestamp=candle_ts,
                close_price=close_price,
                ema_fast=ema_fast_curr,
                ema_slow=ema_slow_curr,
                rsi=rsi_curr,
                atr=atr_curr,
                macro_close=macro_close,
                macro_ema=macro_ema,
                macro_bullish=macro_bullish,
                updated_highest_price=updated_high,
                trailing_stop_price=trailing_stop_price,
            )

        if bearish_cross:
            return SignalResult(
                action="SELL",
                reason=(
                    f"Bearish EMA cross ({config.EMA_FAST}-EMA {ema_fast_curr:.2f} < "
                    f"{config.EMA_SLOW}-EMA {ema_slow_curr:.2f})"
                ),
                candle_timestamp=candle_ts,
                close_price=close_price,
                ema_fast=ema_fast_curr,
                ema_slow=ema_slow_curr,
                rsi=rsi_curr,
                atr=atr_curr,
                macro_close=macro_close,
                macro_ema=macro_ema,
                macro_bullish=macro_bullish,
                updated_highest_price=updated_high,
                trailing_stop_price=trailing_stop_price,
            )

        return SignalResult(
            action="HOLD",
            reason=f"Position open; dynamic {config.ATR_MULTIPLIER:.1f}x ATR stop at ${trailing_stop_price:,.2f}",
            candle_timestamp=candle_ts,
            close_price=close_price,
            ema_fast=ema_fast_curr,
            ema_slow=ema_slow_curr,
            rsi=rsi_curr,
            atr=atr_curr,
            macro_close=macro_close,
            macro_ema=macro_ema,
            macro_bullish=macro_bullish,
            updated_highest_price=updated_high,
            trailing_stop_price=trailing_stop_price,
        )

    # --- Entry Logic (when flat) ---
    initial_stop = close_price - (config.ATR_MULTIPLIER * atr_curr)

    if bullish_cross and rsi_in_zone and macro_bullish:
        return SignalResult(
            action="BUY",
            reason=(
                f"Bullish 1h EMA({config.EMA_FAST}/{config.EMA_SLOW}) cross, "
                f"RSI {rsi_curr:.2f} in [{config.RSI_LOWER:.0f}-{config.RSI_UPPER:.0f}], "
                f"4h close > EMA_200"
            ),
            candle_timestamp=candle_ts,
            close_price=close_price,
            ema_fast=ema_fast_curr,
            ema_slow=ema_slow_curr,
            rsi=rsi_curr,
            atr=atr_curr,
            macro_close=macro_close,
            macro_ema=macro_ema,
            macro_bullish=macro_bullish,
            trailing_stop_price=initial_stop,
        )

    if bullish_cross and not macro_bullish:
        reason = (
            f"1h EMA cross blocked by 4h Macro Filter (4h close ${macro_close:,.2f} "
            f"<= EMA_200 ${macro_ema:,.2f})"
        )
    elif bullish_cross and not rsi_in_zone:
        reason = (
            f"1h EMA cross ignored; RSI {rsi_curr:.2f} outside "
            f"[{config.RSI_LOWER:.0f}, {config.RSI_UPPER:.0f}]"
        )
    elif not macro_bullish:
        reason = "Holding cash: 4h macro trend below EMA_200 (bear/chop protection)"
    else:
        reason = f"Holding cash: waiting for 1h EMA({config.EMA_FAST}) to cross above EMA({config.EMA_SLOW})"

    return SignalResult(
        action="HOLD",
        reason=reason,
        candle_timestamp=candle_ts,
        close_price=close_price,
        ema_fast=ema_fast_curr,
        ema_slow=ema_slow_curr,
        rsi=rsi_curr,
        atr=atr_curr,
        macro_close=macro_close,
        macro_ema=macro_ema,
        macro_bullish=macro_bullish,
        trailing_stop_price=initial_stop,
    )
