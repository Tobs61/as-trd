"""
strategy.py
-----------
Trend-Following strategy using EMA crossovers (20 / 50) and RSI (14) filter,
paired with a 2% trailing stop-loss check.

CRITICAL ANTI-LOOKAHEAD BIAS DESIGN:
- The exchange returns the currently forming candle as the last row (`iloc[-1]`).
- We ALWAYS discard `iloc[-1]` before computing or evaluating any signal.
- Only completed candles (`iloc[-2]` as the latest closed candle and `iloc[-3]`
  as the prior closed candle) are ever used for signal generation.
"""

from dataclasses import dataclass
from typing import Optional

import pandas as pd
import pandas_ta as ta

import config


@dataclass
class SignalResult:
    """Structured output returned by strategy evaluation on a completed candle."""
    action: str                     # "BUY", "SELL", or "HOLD"
    reason: str                     # Human-readable explanation of the decision
    candle_timestamp: pd.Timestamp  # Timestamp of the latest completed candle
    close_price: float              # Close price of the latest completed candle
    ema_fast: float                 # 20-period EMA on the latest completed candle
    ema_slow: float                 # 50-period EMA on the latest completed candle
    rsi: float                      # 14-period RSI on the latest completed candle
    updated_highest_price: Optional[float] = None
    trailing_stop_price: Optional[float] = None


def compute_indicators(closed_df: pd.DataFrame) -> pd.DataFrame:
    """
    Compute EMA_FAST, EMA_SLOW, and RSI_PERIOD on completed candles only.
    """
    df = closed_df.copy()
    df["ema_fast"] = ta.ema(df["close"], length=config.EMA_FAST)
    df["ema_slow"] = ta.ema(df["close"], length=config.EMA_SLOW)
    df["rsi"] = ta.rsi(df["close"], length=config.RSI_PERIOD)
    return df


def evaluate_strategy(
    raw_df: pd.DataFrame,
    in_position: bool,
    highest_price_since_entry: Optional[float] = None,
) -> SignalResult:
    """
    Evaluate trend-following entry/exit rules strictly on completed candles.

    Args:
        raw_df: Full OHLCV DataFrame where `iloc[-1]` is the live forming candle.
        in_position: Whether the paper broker currently holds an open BTC position.
        highest_price_since_entry: Highest completed-candle close observed since entry.

    Returns:
        SignalResult describing the action ("BUY", "SELL", or "HOLD") and metrics.
    """
    if len(raw_df) < config.EMA_SLOW + 3:
        raise ValueError(
            f"Need at least {config.EMA_SLOW + 3} candles to compute indicators safely; "
            f"received {len(raw_df)}."
        )

    # -------------------------------------------------------------------------
    # ANTI-LOOKAHEAD GUARD:
    # Slice off `iloc[-1]` (the incomplete, currently forming candle).
    # Now `closed_df.iloc[-1]` corresponds to `raw_df.iloc[-2]` (latest closed),
    # and `closed_df.iloc[-2]` corresponds to `raw_df.iloc[-3]` (previous closed).
    # -------------------------------------------------------------------------
    closed_df = raw_df.iloc[:-1].copy()
    enriched_df = compute_indicators(closed_df)

    curr = enriched_df.iloc[-1]   # Latest COMPLETED candle (raw_df.iloc[-2])
    prev = enriched_df.iloc[-2]   # Previous COMPLETED candle (raw_df.iloc[-3])
    candle_ts = enriched_df.index[-1]

    required_fields = ["ema_fast", "ema_slow", "rsi"]
    if curr[required_fields].isna().any() or prev[["ema_fast", "ema_slow"]].isna().any():
        return SignalResult(
            action="HOLD",
            reason="Indicators warming up (NaN values present)",
            candle_timestamp=candle_ts,
            close_price=float(curr["close"]),
            ema_fast=float(curr["ema_fast"]) if pd.notna(curr["ema_fast"]) else 0.0,
            ema_slow=float(curr["ema_slow"]) if pd.notna(curr["ema_slow"]) else 0.0,
            rsi=float(curr["rsi"]) if pd.notna(curr["rsi"]) else 0.0,
            updated_highest_price=highest_price_since_entry,
            trailing_stop_price=(
                highest_price_since_entry * (1.0 - config.TRAILING_STOP_PCT)
                if highest_price_since_entry
                else None
            ),
        )

    close_price = float(curr["close"])
    ema_fast_curr = float(curr["ema_fast"])
    ema_slow_curr = float(curr["ema_slow"])
    ema_fast_prev = float(prev["ema_fast"])
    ema_slow_prev = float(prev["ema_slow"])
    rsi_curr = float(curr["rsi"])

    bullish_cross = (ema_fast_prev <= ema_slow_prev) and (ema_fast_curr > ema_slow_curr)
    bearish_cross = (ema_fast_prev >= ema_slow_prev) and (ema_fast_curr < ema_slow_curr)
    rsi_in_zone = config.RSI_LOWER <= rsi_curr <= config.RSI_UPPER

    # --- Exit Logic (when holding a position) ---
    if in_position:
        prev_high = highest_price_since_entry if highest_price_since_entry is not None else close_price
        updated_high = max(prev_high, close_price)
        trailing_stop_price = updated_high * (1.0 - config.TRAILING_STOP_PCT)

        if close_price <= trailing_stop_price:
            return SignalResult(
                action="SELL",
                reason=(
                    f"Trailing stop-loss hit (close {close_price:.2f} <= "
                    f"stop {trailing_stop_price:.2f}, peak {updated_high:.2f})"
                ),
                candle_timestamp=candle_ts,
                close_price=close_price,
                ema_fast=ema_fast_curr,
                ema_slow=ema_slow_curr,
                rsi=rsi_curr,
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
                updated_highest_price=updated_high,
                trailing_stop_price=trailing_stop_price,
            )

        return SignalResult(
            action="HOLD",
            reason=f"Position open; trailing stop at {trailing_stop_price:.2f}",
            candle_timestamp=candle_ts,
            close_price=close_price,
            ema_fast=ema_fast_curr,
            ema_slow=ema_slow_curr,
            rsi=rsi_curr,
            updated_highest_price=updated_high,
            trailing_stop_price=trailing_stop_price,
        )

    # --- Entry Logic (when flat) ---
    if bullish_cross and rsi_in_zone:
        return SignalResult(
            action="BUY",
            reason=(
                f"Bullish EMA cross ({config.EMA_FAST}-EMA {ema_fast_curr:.2f} > "
                f"{config.EMA_SLOW}-EMA {ema_slow_curr:.2f}) & RSI {rsi_curr:.2f} in [{config.RSI_LOWER}, {config.RSI_UPPER}]"
            ),
            candle_timestamp=candle_ts,
            close_price=close_price,
            ema_fast=ema_fast_curr,
            ema_slow=ema_slow_curr,
            rsi=rsi_curr,
        )

    if bullish_cross and not rsi_in_zone:
        reason = (
            f"Bullish EMA cross ignored; RSI {rsi_curr:.2f} outside "
            f"[{config.RSI_LOWER}, {config.RSI_UPPER}]"
        )
    else:
        reason = "No entry signal on completed candle"

    return SignalResult(
        action="HOLD",
        reason=reason,
        candle_timestamp=candle_ts,
        close_price=close_price,
        ema_fast=ema_fast_curr,
        ema_slow=ema_slow_curr,
        rsi=rsi_curr,
    )
