"""
main.py
-------
Entry point for the BTC/USDT paper-trading bot.
Polls live OHLCV data, evaluates each newly completed 15m candle without
look-ahead bias, executes paper trades, logs decisions to terminal and
`trades_log.csv`, and enforces the 5% daily max drawdown kill-switch.
"""

import csv
import logging
import os
import sys
import time
from datetime import datetime, timezone

import config
from data import create_exchange, fetch_ohlcv_with_retry
from paper_broker import PaperBroker
from strategy import evaluate_strategy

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


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )


def append_csv_log(row: dict, filepath: str = config.TRADES_LOG_FILE) -> None:
    """Append a candle check or trade execution record to `trades_log.csv`."""
    file_exists = os.path.exists(filepath) and os.path.getsize(filepath) > 0
    with open(filepath, "a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_HEADERS)
        if not file_exists:
            writer.writeheader()
        writer.writerow(row)


def run_bot() -> None:
    setup_logging()
    logger = logging.getLogger("main")

    logger.info("Starting BTC/USDT Paper-Trading Bot")
    logger.info(
        "Exchange: %s | Pair: %s | Timeframe: %s | Starting Balance: %.2f %s",
        config.EXCHANGE_ID,
        config.SYMBOL,
        config.TIMEFRAME,
        config.STARTING_BALANCE,
        config.ACCOUNT_CURRENCY,
    )

    exchange = create_exchange(config.EXCHANGE_ID)
    broker = PaperBroker(state_file=config.STATE_FILE)

    while True:
        try:
            df = fetch_ohlcv_with_retry(
                exchange=exchange,
                symbol=config.SYMBOL,
                timeframe=config.TIMEFRAME,
                limit=config.CANDLE_LIMIT,
            )

            # `df.iloc[-1]` is the live, incomplete candle; `df.iloc[-2]` is the
            # latest COMPLETED candle.
            latest_closed_ts = df.index[-2].isoformat()

            if latest_closed_ts == broker.last_processed_candle_ts:
                time.sleep(config.POLL_INTERVAL_SECONDS)
                continue

            # Evaluate strategy strictly on completed candles
            highest_since_entry = (
                broker.position.highest_price if broker.position is not None else None
            )
            signal = evaluate_strategy(
                raw_df=df,
                in_position=broker.has_open_position(),
                highest_price_since_entry=highest_since_entry,
            )

            # Persist updated trailing peak if holding an open position
            if broker.has_open_position() and signal.updated_highest_price is not None:
                broker.update_trailing_peak(signal.updated_highest_price)

            mark_price = signal.close_price
            kill_switch_hit = broker.check_kill_switch(mark_price)

            action_logged = signal.action
            reason_logged = signal.reason
            fill_info = None

            # Enforce daily loss kill-switch first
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
                    fill_info = broker.buy(mark_price, latest_closed_ts)
                    if fill_info is None:
                        action_logged = "HOLD"
                        reason_logged = "BUY skipped by broker risk/cash check"

                elif signal.action == "SELL" and broker.has_open_position():
                    fill_info = broker.sell(mark_price, latest_closed_ts)

            broker.mark_candle_processed(latest_closed_ts)

            unrealized_pnl = broker.get_unrealized_pnl(mark_price)
            equity = broker.get_equity(mark_price)
            drawdown_pct = broker.get_daily_drawdown(mark_price) * 100.0

            logger.info(
                "Candle %s | Close: %.2f | EMA20: %.2f | EMA50: %.2f | RSI14: %.2f | "
                "Action: %s (%s) | Equity: %.2f %s | uPnL: %.2f | DD: %.2f%%",
                latest_closed_ts,
                mark_price,
                signal.ema_fast,
                signal.ema_slow,
                signal.rsi,
                action_logged,
                reason_logged,
                equity,
                config.ACCOUNT_CURRENCY,
                unrealized_pnl,
                drawdown_pct,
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

            time.sleep(config.POLL_INTERVAL_SECONDS)

        except KeyboardInterrupt:
            logger.info("Shutdown requested (Ctrl+C). Saving state and exiting cleanly...")
            broker.save_state()
            break
        except Exception as exc:
            logger.error("Error in main loop: %s. Retrying in %ds...", exc, config.POLL_INTERVAL_SECONDS)
            time.sleep(config.POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    run_bot()
