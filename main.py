"""
main.py
-------
Entry point for the BTC/USDT paper-trading bot.
Polls live 1h & 4h OHLCV data, evaluates each newly completed 1h candle without
look-ahead bias, executes paper trades with dynamic ATR trailing stops, logs
every check & trade to `trades_log.csv`, enforces the 5% daily drawdown
kill-switch, and renders a live visual status card in the terminal.
"""

import csv
import logging
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

import pandas as pd

import config
from data import create_exchange, fetch_ohlcv_with_retry
from paper_broker import PaperBroker
from strategy import SignalResult, evaluate_strategy

CSV_HEADERS = [
    "logged_at_utc",
    "candle_timestamp_utc",
    "symbol",
    "action",
    "reason",
    "close_price",
    "ema_fast",
    "ema_slow",
    "rsi",
    "atr",
    "macro_close",
    "macro_ema",
    "macro_bullish",
    "trailing_stop_price",
    "quantity",
    "exec_price",
    "fee",
    "trade_realized_pnl",
    "cash",
    "unrealized_pnl",
    "equity",
    "daily_drawdown_pct",
    "kill_switch_active",
]

EXECUTED_TRADE_ACTIONS = {"BUY", "SELL", "KILL_SWITCH_EXIT"}

# ANSI terminal color helpers
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
CYAN = "\033[36m"
GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"


def enable_ansi_on_windows() -> None:
    """Enable VT100 ANSI escape processing on Windows terminals."""
    if os.name == "nt":
        os.system("")


def setup_logging() -> None:
    """
    Write internal diagnostic logs to `bot.log` so stdout stays clean for the
    live terminal status card.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.FileHandler("bot.log", encoding="utf-8")],
    )


def parse_timeframe_seconds(timeframe: str) -> int:
    """Convert ccxt timeframe string (e.g. '15m', '1h', '4h') to seconds."""
    match = re.fullmatch(r"(\d+)([mhd])", timeframe.strip().lower())
    if not match:
        return 3600
    value = int(match.group(1))
    unit = match.group(2)
    multipliers = {"m": 60, "h": 3600, "d": 86400}
    return value * multipliers[unit]


def append_csv_log(row: dict, filepath: str = config.TRADES_LOG_FILE) -> None:
    """Append a candle check or trade execution record to `trades_log.csv`."""
    file_exists = os.path.exists(filepath) and os.path.getsize(filepath) > 0
    with open(filepath, "a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_HEADERS)
        if not file_exists:
            writer.writeheader()
        writer.writerow(row)


def load_recent_executed_trades(
    filepath: str = config.TRADES_LOG_FILE,
    limit: int = 5,
) -> List[Dict[str, str]]:
    """Return the last `limit` actual BUY/SELL trades (excluding HOLD rows)."""
    if not os.path.exists(filepath):
        return []
    trades: List[Dict[str, str]] = []
    try:
        with open(filepath, "r", newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                if row.get("action") in EXECUTED_TRADE_ACTIONS:
                    trades.append(row)
    except Exception:
        return []
    return trades[-limit:][::-1]


def format_countdown(seconds_remaining: int) -> str:
    mins, secs = divmod(max(0, seconds_remaining), 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def render_status_box(
    broker: PaperBroker,
    signal: Optional[SignalResult],
    live_price: Optional[float],
    next_close_utc: Optional[datetime],
    last_action: str,
    last_reason: str,
    recent_trades: List[Dict[str, str]],
    status_note: str,
) -> None:
    """Clear the terminal and render the live structured trading status card."""
    now_utc = datetime.now(timezone.utc)
    width = 86
    border = "═" * width
    divider = "─" * width

    if next_close_utc is not None:
        secs_left = max(0, int((next_close_utc - now_utc).total_seconds()))
        countdown_str = f"{format_countdown(secs_left)} (Closes {next_close_utc.strftime('%H:%M:%S UTC')})"
    else:
        countdown_str = "--:-- (Connecting...)"

    mark_price = live_price if live_price is not None else (signal.close_price if signal else 0.0)
    equity = broker.get_equity(mark_price) if mark_price > 0 else broker.cash
    unrealized_pnl = broker.get_unrealized_pnl(mark_price) if mark_price > 0 else 0.0
    drawdown_pct = broker.get_daily_drawdown(mark_price) * 100.0 if mark_price > 0 else 0.0

    # Strategy checklist evaluation
    if signal is not None:
        # 1. Macro 4h EMA_200 Filter
        if signal.macro_bullish:
            macro_spread = signal.macro_close - signal.macro_ema
            macro_line = (
                f"{GREEN}[✓]{RESET} Macro Filter:   4h Close (${signal.macro_close:,.2f}) is ABOVE "
                f"4h EMA_200 (${signal.macro_ema:,.2f}) (+${macro_spread:,.2f})"
            )
        else:
            macro_gap = signal.macro_ema - signal.macro_close
            macro_line = (
                f"{RED}[✗]{RESET} Macro Filter:   4h Close (${signal.macro_close:,.2f}) is BELOW "
                f"4h EMA_200 (${signal.macro_ema:,.2f}) — needs +${macro_gap:,.2f} to flip bullish"
            )

        # 2. 1h Trend Crossover Check (EMA20 vs EMA100)
        ema_diff = signal.ema_fast - signal.ema_slow
        if signal.ema_fast > signal.ema_slow:
            trend_line = (
                f"{GREEN}[✓]{RESET} 1h Trend Check: EMA{config.EMA_FAST} (${signal.ema_fast:,.2f}) is ABOVE "
                f"EMA{config.EMA_SLOW} (${signal.ema_slow:,.2f}) (+${ema_diff:,.2f} spread)"
            )
        else:
            gap_needed = signal.ema_slow - signal.ema_fast
            trend_line = (
                f"{RED}[✗]{RESET} 1h Trend Check: EMA{config.EMA_FAST} (${signal.ema_fast:,.2f}) is BELOW "
                f"EMA{config.EMA_SLOW} (${signal.ema_slow:,.2f}) — needs +${gap_needed:,.2f} gap to cross"
            )

        # 3. 1h Momentum Check (RSI14 in 55-75)
        rsi_in_zone = config.RSI_LOWER <= signal.rsi <= config.RSI_UPPER
        if rsi_in_zone:
            momentum_line = (
                f"{GREEN}[✓]{RESET} Momentum Check: RSI{config.RSI_PERIOD} is {signal.rsi:.2f} "
                f"(inside {config.RSI_LOWER:.0f}–{config.RSI_UPPER:.0f} buy zone)"
            )
        elif signal.rsi < config.RSI_LOWER:
            momentum_line = (
                f"{RED}[✗]{RESET} Momentum Check: RSI{config.RSI_PERIOD} is {signal.rsi:.2f} "
                f"(below {config.RSI_LOWER:.0f}–{config.RSI_UPPER:.0f} buy zone)"
            )
        else:
            momentum_line = (
                f"{RED}[✗]{RESET} Momentum Check: RSI{config.RSI_PERIOD} is {signal.rsi:.2f} "
                f"(above {config.RSI_UPPER:.0f} overbought limit)"
            )

        # 4. Dynamic ATR Trailing Stop Level
        atr_dist = config.ATR_MULTIPLIER * signal.atr
        active_stop = (
            broker.position.trailing_stop_price
            if broker.position is not None
            else (signal.trailing_stop_price or max(0.0, signal.close_price - atr_dist))
        )
        stop_label = "Active ATR Stop" if broker.position is not None else "Projected Stop"
        atr_line = (
            f"{CYAN}[•]{RESET} Volatility Stop: ATR{config.ATR_PERIOD} = ${signal.atr:,.2f} "
            f"| {config.ATR_MULTIPLIER:.1f}x ATR = ${atr_dist:,.2f} "
            f"| {stop_label}: ${active_stop:,.2f}"
        )
    else:
        macro_line = f"{YELLOW}[ ]{RESET} Macro Filter:   Waiting for 4h candle data..."
        trend_line = f"{YELLOW}[ ]{RESET} 1h Trend Check: Waiting for 1h candle data..."
        momentum_line = f"{YELLOW}[ ]{RESET} Momentum Check: Waiting for 1h candle data..."
        atr_line = f"{YELLOW}[ ]{RESET} Volatility Stop: Waiting for ATR data..."

    # 5. Safety Check (5% Daily Max Drawdown)
    safety_ok = (not broker.kill_switch_triggered) and (
        drawdown_pct < config.DAILY_MAX_DRAWDOWN * 100.0
    )
    if safety_ok:
        safety_line = (
            f"{GREEN}[✓]{RESET} Safety Check:   Daily Drawdown is {drawdown_pct:.2f}% "
            f"(below {config.DAILY_MAX_DRAWDOWN * 100:.1f}% kill-switch)"
        )
    else:
        safety_line = (
            f"{RED}[✗]{RESET} Safety Check:   Daily Drawdown is {drawdown_pct:.2f}% "
            f"(>= {config.DAILY_MAX_DRAWDOWN * 100:.1f}% — KILL-SWITCH ACTIVE)"
        )

    if broker.position is not None:
        pos_str = (
            f"{broker.position.quantity:.6f} BTC @ ${broker.position.entry_price:,.2f} "
            f"(ATR Stop: ${broker.position.trailing_stop_price:,.2f})"
        )
    else:
        pos_str = f"None (Flat — 100% in {config.ACCOUNT_CURRENCY})"

    ks_badge = (
        f"{RED}TRIGGERED (HALTED){RESET}"
        if broker.kill_switch_triggered
        else f"{GREEN}ARMED (OK){RESET}"
    )

    rpnl_color = GREEN if broker.realized_pnl > 0 else (RED if broker.realized_pnl < 0 else "")
    upnl_color = GREEN if unrealized_pnl > 0 else (RED if unrealized_pnl < 0 else "")
    action_color = (
        GREEN if last_action == "BUY" else (RED if "SELL" in last_action or "KILL" in last_action else CYAN)
    )

    lines = [
        f"{CYAN}╔{border}╗{RESET}",
        f"{CYAN}║{RESET} {BOLD}Crypto Spot Market ({config.EXCHANGE_ID.capitalize()}) | Asset: Bitcoin ({config.SYMBOL}) | Timeframe: {config.TIMEFRAME} (Macro: {config.MACRO_TIMEFRAME}){RESET}",
        f"{CYAN}║{RESET} {DIM}Updated: {now_utc.strftime('%Y-%m-%d %H:%M:%S UTC')} | Max Position Cap: {int(config.MAX_POSITION_PCT * 100)}% Equity | Dynamic {config.ATR_MULTIPLIER:.1f}x ATR Stop{RESET}",
        f"{CYAN}╠{border}╣{RESET}",
        f"{CYAN}║{RESET} {BOLD}LIVE COUNTDOWN{RESET}",
        f"{CYAN}║{RESET}   Next {config.TIMEFRAME} Candle Close & Evaluation : {BOLD}{YELLOW}{countdown_str}{RESET}",
        (
            f"{CYAN}║{RESET}   Live Forming Price : ${mark_price:,.2f} {config.ACCOUNT_CURRENCY}"
            + (f"  |  Last Closed {config.TIMEFRAME} Candle : ${signal.close_price:,.2f}" if signal else "")
        ),
        f"{CYAN}╟{divider}╢{RESET}",
        f"{CYAN}║{RESET} {BOLD}ACCOUNT SUMMARY ({config.ACCOUNT_CURRENCY}){RESET}",
        f"{CYAN}║{RESET}   Cash Balance       : {broker.cash:,.2f} {config.ACCOUNT_CURRENCY}",
        f"{CYAN}║{RESET}   Open BTC Position  : {pos_str}",
        f"{CYAN}║{RESET}   Current Equity     : {BOLD}{equity:,.2f} {config.ACCOUNT_CURRENCY}{RESET}",
        f"{CYAN}║{RESET}   Net Realized PnL   : {rpnl_color}{broker.realized_pnl:+,.2f} {config.ACCOUNT_CURRENCY}{RESET}  |  Unrealized PnL: {upnl_color}{unrealized_pnl:+,.2f} {config.ACCOUNT_CURRENCY}{RESET}",
        f"{CYAN}║{RESET}   Daily Drawdown     : {drawdown_pct:.2f}% / {config.DAILY_MAX_DRAWDOWN * 100:.1f}%  |  Kill-Switch: {ks_badge}",
        f"{CYAN}╟{divider}╢{RESET}",
        f"{CYAN}║{RESET} {BOLD}STRATEGY CHECKLIST — Decision: {action_color}{last_action}{RESET}",
        f"{CYAN}║{RESET}   {DIM}Why: {last_reason}{RESET}",
        f"{CYAN}║{RESET}   {macro_line}",
        f"{CYAN}║{RESET}   {trend_line}",
        f"{CYAN}║{RESET}   {momentum_line}",
        f"{CYAN}║{RESET}   {atr_line}",
        f"{CYAN}║{RESET}   {safety_line}",
        f"{CYAN}╟{divider}╢{RESET}",
        f"{CYAN}║{RESET} {BOLD}RECENT TRADE HISTORY (Last 5 Executed BUY / SELL Trades){RESET}",
    ]

    if not recent_trades:
        lines.append(f"{CYAN}║{RESET}   {DIM}No executed BUY or SELL trades recorded yet.{RESET}")
    else:
        for tr in recent_trades:
            ts = (tr.get("candle_timestamp_utc") or tr.get("logged_at_utc") or "")[:19].replace("T", " ")
            act = tr.get("action", "")
            qty = float(tr.get("quantity") or 0.0)
            px = float(tr.get("exec_price") or 0.0)
            fee = float(tr.get("fee") or 0.0)
            pnl = float(tr.get("trade_realized_pnl") or 0.0)
            act_col = GREEN if act == "BUY" else RED
            pnl_text = f" | PnL: {pnl:+,.2f} {config.ACCOUNT_CURRENCY}" if act != "BUY" else ""
            lines.append(
                f"{CYAN}║{RESET}   • {ts} UTC | {act_col}{act:<4}{RESET} | {qty:.6f} BTC @ ${px:,.2f} | Fee: ${fee:.2f}{pnl_text}"
            )

    if status_note:
        lines.append(f"{CYAN}╟{divider}╢{RESET}")
        lines.append(f"{CYAN}║{RESET} {YELLOW}Note:{RESET} {status_note}")

    lines.append(f"{CYAN}╚{border}╝{RESET}")
    lines.append(f"{DIM}Press Ctrl+C to save state and stop cleanly.{RESET}")

    sys.stdout.write("\033[2J\033[H" + "\n".join(lines) + "\n")
    sys.stdout.flush()


def run_bot() -> None:
    enable_ansi_on_windows()
    setup_logging()
    logger = logging.getLogger("main")
    logger.info("Starting BTC/USDT Paper-Trading Bot (1h + 4h EMA_200 + Dynamic ATR)")

    exchange = create_exchange(config.EXCHANGE_ID)
    broker = PaperBroker(state_file=config.STATE_FILE)
    tf_seconds = parse_timeframe_seconds(config.TIMEFRAME)

    cached_df: Optional[pd.DataFrame] = None
    last_signal: Optional[SignalResult] = None
    last_action = "HOLD"
    last_reason = "Initializing market feed..."
    last_fetch_monotonic = 0.0
    next_close_utc: Optional[datetime] = None
    status_note = ""
    recent_trades = load_recent_executed_trades(config.TRADES_LOG_FILE, limit=5)

    while True:
        try:
            now_utc = datetime.now(timezone.utc)
            now_mono = time.monotonic()

            candle_just_closed = (
                next_close_utc is not None and now_utc >= next_close_utc + timedelta(seconds=2)
            )
            should_fetch = (
                cached_df is None
                or (now_mono - last_fetch_monotonic) >= config.POLL_INTERVAL_SECONDS
                or candle_just_closed
            )

            if should_fetch:
                try:
                    df = fetch_ohlcv_with_retry(
                        exchange=exchange,
                        symbol=config.SYMBOL,
                        timeframe=config.TIMEFRAME,
                        limit=config.CANDLE_LIMIT,
                    )
                    macro_df = fetch_ohlcv_with_retry(
                        exchange=exchange,
                        symbol=config.SYMBOL,
                        timeframe=config.MACRO_TIMEFRAME,
                        limit=config.MACRO_CANDLE_LIMIT,
                    )
                    cached_df = df
                    last_fetch_monotonic = time.monotonic()
                    status_note = ""

                    forming_open_utc = df.index[-1].to_pydatetime()
                    next_close_utc = forming_open_utc + timedelta(seconds=tf_seconds)

                    latest_closed_ts = df.index[-2].isoformat()

                    # Evaluate strategy whenever a new 1h candle finishes (or on first boot)
                    if latest_closed_ts != broker.last_processed_candle_ts or last_signal is None:
                        highest_since_entry = (
                            broker.position.highest_price if broker.position is not None else None
                        )
                        current_stop = (
                            broker.position.trailing_stop_price if broker.position is not None else None
                        )
                        signal = evaluate_strategy(
                            raw_df=df,
                            raw_macro_df=macro_df,
                            in_position=broker.has_open_position(),
                            highest_price_since_entry=highest_since_entry,
                            current_trailing_stop=current_stop,
                        )
                        last_signal = signal

                        if latest_closed_ts != broker.last_processed_candle_ts:
                            if broker.has_open_position() and signal.updated_highest_price is not None:
                                broker.update_trailing_stop(
                                    signal.updated_highest_price,
                                    signal.trailing_stop_price,
                                )

                            mark_price = signal.close_price
                            kill_switch_hit = broker.check_kill_switch(mark_price)

                            action_logged = signal.action
                            reason_logged = signal.reason
                            fill_info = None

                            if kill_switch_hit:
                                if broker.has_open_position():
                                    fill_info = broker.sell(mark_price, latest_closed_ts)
                                    action_logged = "KILL_SWITCH_EXIT"
                                    reason_logged = (
                                        f"Daily drawdown >= {config.DAILY_MAX_DRAWDOWN * 100:.1f}% — "
                                        "force-closed open position"
                                    )
                                else:
                                    action_logged = "KILL_SWITCH_HALT"
                                    reason_logged = (
                                        f"Daily drawdown >= {config.DAILY_MAX_DRAWDOWN * 100:.1f}% — "
                                        "new trades halted for today"
                                    )
                            else:
                                if signal.action == "BUY" and not broker.has_open_position():
                                    fill_info = broker.buy(
                                        mark_price,
                                        latest_closed_ts,
                                        atr_value=signal.atr,
                                    )
                                    if fill_info is None:
                                        action_logged = "HOLD"
                                        reason_logged = "BUY skipped by broker risk/cash check"
                                elif signal.action == "SELL" and broker.has_open_position():
                                    fill_info = broker.sell(mark_price, latest_closed_ts)

                            broker.mark_candle_processed(latest_closed_ts)

                            unrealized_pnl = broker.get_unrealized_pnl(mark_price)
                            equity = broker.get_equity(mark_price)
                            drawdown_pct = broker.get_daily_drawdown(mark_price) * 100.0

                            last_action = action_logged
                            last_reason = reason_logged

                            logger.info(
                                "Candle %s | Close: %.2f | EMA20: %.2f | EMA100: %.2f | RSI14: %.2f | ATR14: %.2f | 4hBull: %s | Action: %s (%s)",
                                latest_closed_ts,
                                mark_price,
                                signal.ema_fast,
                                signal.ema_slow,
                                signal.rsi,
                                signal.atr,
                                signal.macro_bullish,
                                action_logged,
                                reason_logged,
                            )

                            append_csv_log({
                                "logged_at_utc": datetime.now(timezone.utc).isoformat(),
                                "candle_timestamp_utc": latest_closed_ts,
                                "symbol": config.SYMBOL,
                                "action": action_logged,
                                "reason": reason_logged,
                                "close_price": f"{mark_price:.2f}",
                                "ema_fast": f"{signal.ema_fast:.2f}",
                                "ema_slow": f"{signal.ema_slow:.2f}",
                                "rsi": f"{signal.rsi:.2f}",
                                "atr": f"{signal.atr:.2f}",
                                "macro_close": f"{signal.macro_close:.2f}",
                                "macro_ema": f"{signal.macro_ema:.2f}",
                                "macro_bullish": signal.macro_bullish,
                                "trailing_stop_price": f"{signal.trailing_stop_price:.2f}" if signal.trailing_stop_price else "0.0",
                                "quantity": f"{fill_info['quantity']:.8f}" if fill_info else "0.0",
                                "exec_price": f"{fill_info['exec_price']:.2f}" if fill_info else "0.0",
                                "fee": f"{fill_info['fee']:.4f}" if fill_info else "0.0",
                                "trade_realized_pnl": f"{fill_info['realized_pnl']:.4f}" if fill_info else "0.0",
                                "cash": f"{broker.cash:.2f}",
                                "unrealized_pnl": f"{unrealized_pnl:.2f}",
                                "equity": f"{equity:.2f}",
                                "daily_drawdown_pct": f"{drawdown_pct:.2f}",
                                "kill_switch_active": kill_switch_hit,
                            })

                            if action_logged in EXECUTED_TRADE_ACTIONS:
                                recent_trades = load_recent_executed_trades(config.TRADES_LOG_FILE, limit=5)
                        else:
                            last_action = signal.action
                            last_reason = signal.reason

                except Exception as exc:
                    logger.error("Fetch/evaluation error: %s", exc)
                    status_note = f"Network/API warning: {exc} (retrying automatically)"
                    last_fetch_monotonic = time.monotonic()

            live_price = float(cached_df.iloc[-1]["close"]) if cached_df is not None else None
            render_status_box(
                broker=broker,
                signal=last_signal,
                live_price=live_price,
                next_close_utc=next_close_utc,
                last_action=last_action,
                last_reason=last_reason,
                recent_trades=recent_trades,
                status_note=status_note,
            )

            time.sleep(1)

        except KeyboardInterrupt:
            broker.save_state()
            print("\nShutdown requested (Ctrl+C). State saved to state.json. Goodbye!")
            break


if __name__ == "__main__":
    run_bot()
