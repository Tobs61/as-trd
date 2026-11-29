"""
paper_broker.py
---------------
Simulated execution engine and portfolio ledger.
Tracks cash, open position, entry price, trailing peak, fees, slippage,
unrealized/realized PnL, and daily drawdown kill-switch state.
Persists state atomically to `state.json` across restarts.
"""

import json
import logging
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import config

logger = logging.getLogger(__name__)


@dataclass
class Position:
    symbol: str
    quantity: float
    entry_price: float          # Effective execution price (includes slippage)
    entry_time: str
    entry_fee: float
    highest_price: float        # Peak completed-candle close since entry
    trailing_stop_price: float


class PaperBroker:
    """Manages paper capital, order fills, PnL calculation, and JSON persistence."""

    def __init__(self, state_file: str = config.STATE_FILE) -> None:
        self.state_file = state_file
        self.cash: float = config.STARTING_BALANCE
        self.position: Optional[Position] = None
        self.realized_pnl: float = 0.0
        self.total_fees_paid: float = 0.0
        self.trade_count: int = 0
        self.last_processed_candle_ts: Optional[str] = None

        # Daily drawdown tracking (UTC day)
        self.trading_day: str = self._current_utc_day()
        self.daily_start_equity: float = config.STARTING_BALANCE
        self.kill_switch_triggered: bool = False

        self.load_state()

    @staticmethod
    def _current_utc_day() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def has_open_position(self) -> bool:
        return self.position is not None

    def get_unrealized_pnl(self, mark_price: float) -> float:
        """
        Compute net unrealized PnL (marking exit at simulated slippage & exit fee).
        """
        if self.position is None:
            return 0.0
        est_exit_price = mark_price * (1.0 - config.SLIPPAGE_RATE)
        est_gross = self.position.quantity * est_exit_price
        est_exit_fee = est_gross * config.FEE_RATE
        cost_basis = (self.position.quantity * self.position.entry_price) + self.position.entry_fee
        return (est_gross - est_exit_fee) - cost_basis

    def get_equity(self, mark_price: float) -> float:
        """Total mark-to-market account equity (cash + position market value)."""
        if self.position is None:
            return self.cash
        position_value = self.position.quantity * mark_price
        return self.cash + position_value

    def get_daily_drawdown(self, mark_price: float) -> float:
        """Return fractional daily drawdown from `daily_start_equity` (e.g., 0.03 = 3%)."""
        if self.daily_start_equity <= 0:
            return 0.0
        equity = self.get_equity(mark_price)
        return max(0.0, (self.daily_start_equity - equity) / self.daily_start_equity)

    def roll_day_if_needed(self, mark_price: float) -> None:
        """Reset daily equity benchmark and kill-switch when a new UTC day starts."""
        today = self._current_utc_day()
        if today != self.trading_day:
            self.trading_day = today
            self.daily_start_equity = self.get_equity(mark_price)
            self.kill_switch_triggered = False
            logger.info(
                "New UTC trading day (%s). Daily equity benchmark reset to %.2f %s.",
                self.trading_day,
                self.daily_start_equity,
                config.ACCOUNT_CURRENCY,
            )
            self.save_state()

    def check_kill_switch(self, mark_price: float) -> bool:
        """
        Check whether daily drawdown has breached DAILY_MAX_DRAWDOWN (5%).
        """
        self.roll_day_if_needed(mark_price)
        drawdown = self.get_daily_drawdown(mark_price)
        if drawdown >= config.DAILY_MAX_DRAWDOWN and not self.kill_switch_triggered:
            self.kill_switch_triggered = True
            logger.critical(
                "DAILY MAX DRAWDOWN KILL-SWITCH TRIGGERED! Drawdown %.2f%% >= %.2f%%.",
                drawdown * 100.0,
                config.DAILY_MAX_DRAWDOWN * 100.0,
            )
            self.save_state()
        return self.kill_switch_triggered

    def update_trailing_stop(self, highest_price: float, trailing_stop_price: Optional[float]) -> None:
        """Persist updated trailing peak & ratcheted ATR stop while holding a position."""
        if self.position is None:
            return
        changed = False
        if highest_price > self.position.highest_price:
            self.position.highest_price = highest_price
            changed = True
        if trailing_stop_price is not None and trailing_stop_price > self.position.trailing_stop_price:
            self.position.trailing_stop_price = trailing_stop_price
            changed = True
        if changed:
            self.save_state()

    def buy(
        self,
        market_price: float,
        candle_ts: str,
        atr_value: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Execute a simulated market BUY with slippage, fee, dynamic ATR risk sizing,
        and a 25% max equity position cap.
        """
        if self.position is not None:
            logger.warning("BUY ignored: already holding an open position.")
            return None

        if self.kill_switch_triggered:
            logger.warning("BUY blocked: daily max drawdown kill-switch is active.")
            return None

        exec_price = market_price * (1.0 + config.SLIPPAGE_RATE)
        equity = self.get_equity(market_price)

        # Dynamic volatility stop distance (4.0 * ATR_14), floored at 0.5% to avoid div-by-zero
        if atr_value is not None and atr_value > 0:
            stop_distance = max(config.ATR_MULTIPLIER * atr_value, exec_price * 0.005)
            initial_stop = max(0.0, market_price - (config.ATR_MULTIPLIER * atr_value))
        else:
            stop_distance = exec_price * 0.02
            initial_stop = market_price * 0.98

        # Risk-based sizing: Risk 2% of equity over the dynamic ATR stop distance.
        risk_amount = equity * config.RISK_PER_TRADE
        risk_qty = risk_amount / stop_distance

        # Cap single-trade allocation to MAX_POSITION_PCT (25% of total equity).
        max_position_notional = equity * config.MAX_POSITION_PCT
        capped_qty = max_position_notional / exec_price

        # Cap quantity so notional + fee never exceed available paper cash.
        max_affordable_qty = (self.cash * 0.9999) / (exec_price * (1.0 + config.FEE_RATE))
        qty = min(risk_qty, capped_qty, max_affordable_qty)

        if qty <= 0:
            logger.warning("BUY skipped: insufficient cash (%.2f).", self.cash)
            return None

        notional = qty * exec_price
        fee = notional * config.FEE_RATE
        total_cost = notional + fee

        self.cash -= total_cost
        self.total_fees_paid += fee
        self.trade_count += 1

        self.position = Position(
            symbol=config.SYMBOL,
            quantity=qty,
            entry_price=exec_price,
            entry_time=candle_ts,
            entry_fee=fee,
            highest_price=market_price,
            trailing_stop_price=initial_stop,
        )
        self.save_state()

        return {
            "side": "BUY",
            "quantity": qty,
            "market_price": market_price,
            "exec_price": exec_price,
            "fee": fee,
            "notional": notional,
            "realized_pnl": 0.0,
        }

    def sell(self, market_price: float, candle_ts: str) -> Optional[Dict[str, Any]]:
        """
        Execute a simulated market SELL closing the entire open position,
        deducting slippage and trading fees.
        """
        if self.position is None:
            logger.warning("SELL ignored: no open position to close.")
            return None

        qty = self.position.quantity
        entry_price = self.position.entry_price
        entry_fee = self.position.entry_fee

        exec_price = market_price * (1.0 - config.SLIPPAGE_RATE)
        gross_proceeds = qty * exec_price
        fee = gross_proceeds * config.FEE_RATE
        net_proceeds = gross_proceeds - fee

        cost_basis = (qty * entry_price) + entry_fee
        trade_pnl = net_proceeds - cost_basis

        self.cash += net_proceeds
        self.realized_pnl += trade_pnl
        self.total_fees_paid += fee
        self.trade_count += 1
        self.position = None
        self.save_state()

        return {
            "side": "SELL",
            "quantity": qty,
            "market_price": market_price,
            "exec_price": exec_price,
            "fee": fee,
            "notional": gross_proceeds,
            "realized_pnl": trade_pnl,
            "closed_at": candle_ts,
        }

    def mark_candle_processed(self, candle_ts: str) -> None:
        self.last_processed_candle_ts = candle_ts
        self.save_state()

    def save_state(self) -> None:
        """Atomically persist broker state to disk so restarts preserve open trades."""
        payload = {
            "cash": self.cash,
            "position": asdict(self.position) if self.position else None,
            "realized_pnl": self.realized_pnl,
            "total_fees_paid": self.total_fees_paid,
            "trade_count": self.trade_count,
            "last_processed_candle_ts": self.last_processed_candle_ts,
            "trading_day": self.trading_day,
            "daily_start_equity": self.daily_start_equity,
            "kill_switch_triggered": self.kill_switch_triggered,
        }
        tmp_path = f"{self.state_file}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
        os.replace(tmp_path, self.state_file)

    def load_state(self) -> None:
        """Restore broker state from `state.json` if it exists."""
        if not os.path.exists(self.state_file):
            logger.info(
                "No existing %s found. Starting fresh with %.2f %s.",
                self.state_file,
                self.cash,
                config.ACCOUNT_CURRENCY,
            )
            self.save_state()
            return

        try:
            with open(self.state_file, "r", encoding="utf-8") as fh:
                data = json.load(fh)

            self.cash = float(data.get("cash", config.STARTING_BALANCE))
            pos_data = data.get("position")
            self.position = Position(**pos_data) if pos_data else None
            self.realized_pnl = float(data.get("realized_pnl", 0.0))
            self.total_fees_paid = float(data.get("total_fees_paid", 0.0))
            self.trade_count = int(data.get("trade_count", 0))
            self.last_processed_candle_ts = data.get("last_processed_candle_ts")
            self.trading_day = data.get("trading_day", self._current_utc_day())
            self.daily_start_equity = float(
                data.get("daily_start_equity", config.STARTING_BALANCE)
            )
            self.kill_switch_triggered = bool(data.get("kill_switch_triggered", False))

            logger.info(
                "Restored state from %s | Cash: %.2f %s | Open Position: %s",
                self.state_file,
                self.cash,
                config.ACCOUNT_CURRENCY,
                f"{self.position.quantity:.6f} BTC @ {self.position.entry_price:.2f}"
                if self.position
                else "None",
            )
        except Exception as exc:
            logger.error("Failed to load %s (%s). Starting with fresh state.", self.state_file, exc)
