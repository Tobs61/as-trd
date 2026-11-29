# BTC/USDT Paper-Trading Bot — Conceptual & Technical Guide

This document explains **what this application does**, **how the modules work together**, and the **quantitative trading concepts** behind every decision it makes.

---

## 1. Big Picture: What Is This App?

This is a **simulated (paper) cryptocurrency trading bot** for `BTC/USDT` on **15-minute (`15m`) candles**.

- It connects to **public market data** from Kraken (or Coinbase) using the `ccxt` library—**no API keys, exchange logins, or real money** are required.
- Instead of placing real orders on an exchange, it runs a **local simulated broker** starting with **$10,000.00 AUD** in paper cash.
- It models real-world trading friction (**0.1% fees** and **0.05% slippage**), enforces strict **risk management** (2% risk per trade, 2% trailing stop-loss, and a 5% daily max drawdown kill-switch), and saves everything to disk so it survives restarts.

---

## 2. How the System Works (End-to-End Flow)

Every **15 seconds**, the main loop wakes up, fetches the latest candles, and checks whether a **new 15-minute candle has finished closing**:

```text
┌───────────────────────────────────────────────────────────────────┐
│ main.py (Event Loop & Audit Logger)                               │
│  1. Poll exchange every 15s via data.py                           │
│  2. Check if a NEW completed candle exists (df.index[-2])         │
└───────────────────────────────┬───────────────────────────────────┘
                                │ New closed candle found
                                ▼
┌───────────────────────────────────────────────────────────────────┐
│ strategy.py (Signal Engine — Anti-Lookahead)                      │
│  • Drops the live forming candle (iloc[-1])                       │
│  • Computes 20-EMA, 50-EMA, and 14-RSI on closed candles          │
│  • Checks Buy / Sell / Trailing Stop rules on iloc[-2]            │
└───────────────────────────────┬───────────────────────────────────┘
                                │ SignalResult (BUY / SELL / HOLD)
                                ▼
┌───────────────────────────────────────────────────────────────────┐
│ paper_broker.py (Simulated Execution & Risk Ledger)               │
│  • Checks 5% daily drawdown kill-switch                           │
│  • Sizes position (2% equity risk) & applies fees + slippage      │
│  • Updates cash, open position, and realized/unrealized PnL       │
│  • Atomically persists state to state.json                        │
└───────────────────────────────┬───────────────────────────────────┘
                                │
                                ▼
         Terminal Output  +  trades_log.csv (Full Audit Trail)
```

---

## 3. File-by-File Breakdown

| File | Role | What It Does Conceptually |
| :--- | :--- | :--- |
| **`config.py`** | Control Panel | Holds all tunable settings in one place: exchange (`kraken`), pair (`BTC/USDT`), timeframe (`15m`), starting balance (`10,000`), fee (`0.1%`), slippage (`0.05%`), risk per trade (`2%`), trailing stop (`2%`), daily drawdown limit (`5%`), and indicator lengths. |
| **`data.py`** | Market Data Feed | Connects to `ccxt` public endpoints, downloads the latest 200 candles, cleans/sorts them into a UTC-indexed `pandas.DataFrame`, and automatically retries with **exponential backoff** (2s, 4s, 8s, 16s, 32s) if Wi-Fi or the exchange API hiccups. |
| **`strategy.py`** | Trading Brain | Calculates technical indicators (`EMA 20`, `EMA 50`, `RSI 14`) using `pandas_ta` and decides whether to `BUY`, `SELL`, or `HOLD` based strictly on **completed** candles. |
| **`paper_broker.py`** | Virtual Exchange & Accountant | Simulates order fills, deducts slippage and fees, tracks cash, entry price, trailing stop peak, unrealized/realized PnL, enforces the daily kill-switch, and saves/loads `state.json`. |
| **`main.py`** | Orchestrator | Ties everything together in an infinite loop, prevents evaluating the same candle twice, triggers trades, prints live summaries to the terminal, and appends every check and trade to `trades_log.csv`. |
| **`run.sh` / `run.bat`** | One-Click Launcher | Creates a `.venv` Python environment if missing, installs `requirements.txt` if needed, and starts `main.py`. |

---

## 4. Core Quantitative Concepts Explained

### A. Preventing Look-Ahead Bias (`iloc[-2]` vs. `iloc[-1]`)
When an exchange sends you the latest `15m` candles at, say, `12:07`, the very last row (`iloc[-1]`) is the `12:00–12:15` candle **which is still forming**. Its price, EMA, and RSI can flicker back and forth—triggering a false crossover at `12:07` that disappears by `12:15`.

To eliminate this **look-ahead / repainting bias**:
1. `strategy.py` immediately slices off the last row (`closed_df = raw_df.iloc[:-1]`).
2. `closed_df.iloc[-1]` is actually `raw_df.iloc[-2]`—the **most recently completed** candle.
3. `closed_df.iloc[-2]` is `raw_df.iloc[-3]`—the **previous completed** candle (needed to verify an actual crossover occurred on this bar).
4. `paper_broker.py` stores `last_processed_candle_ts` in `state.json`, guaranteeing the bot evaluates each closed 15-minute candle **exactly once**, even if you restart the script.

---

### B. The Trend-Following Strategy
The bot aims to catch sustained upward momentum and cut losses quickly when a trend reverses.

#### 1. Entry Rule (`BUY` — only when no position is currently open)
Both conditions must be true on the latest completed candle:
- **Bullish EMA Crossover:** The 20-period Exponential Moving Average (`EMA_FAST`) crosses **above** the 50-period EMA (`EMA_SLOW`):
  - Previous candle: `EMA20 <= EMA50`
  - Latest closed candle: `EMA20 > EMA50`
- **RSI Momentum Filter (`50 <= RSI14 <= 70`):**
  - Above `50` confirms buyers have momentum.
  - Below `70` avoids entering right into an exhausted, overbought spike.

#### 2. Exit Rules (`SELL` — only when holding an open position)
The bot closes the entire position if **either** condition occurs:
- **Bearish EMA Crossover:** `EMA20` crosses **below** `EMA50`.
- **2% Trailing Stop-Loss:**
  - While a trade is open, the bot tracks `highest_price` (the highest completed-candle close since entry).
  - The stop level ratchets upward automatically: `trailing_stop = highest_price * (1 - 0.02)`.
  - It **never moves down**. If a completed candle closes at or below `trailing_stop`, the bot exits immediately to lock in gains or cap losses.

---

### C. Realistic Execution: Slippage, Fees & Position Sizing

Real markets are never frictionless. `paper_broker.py` models three real-world mechanics:

1. **Slippage (`0.05%`):**
   - On a **BUY**, you pay slightly *more* than the market price: `exec_price = market_price * 1.0005`.
   - On a **SELL**, you receive slightly *less*: `exec_price = market_price * 0.9995`.
2. **Trading Fees (`0.1%` per trade):**
   - Charged on the dollar value (`notional`) of every buy and sell, deducted from your paper cash.
   - Reported unrealized and realized PnL are **net** of both entry and exit fees + slippage.
3. **Risk-Based Position Sizing (`2%` equity risk):**
   - Rather than blindly guessing how much BTC to buy, the broker computes:
     - `risk_amount = total_equity * 0.02` (willing to lose at most 2% of account equity if stopped out).
     - `stop_distance = exec_price * 0.02` (our 2% trailing stop distance per BTC).
     - `desired_qty = risk_amount / stop_distance` (capped so order cost + fee never exceed available cash).

---

### D. The 5% Daily Max Drawdown Kill-Switch

To protect capital during erratic chop or sudden crashes:
- At the start of each **UTC calendar day**, `paper_broker.py` records `daily_start_equity`.
- On every closed candle, it measures:
  $$\text{Daily Drawdown} = \frac{\text{daily\_start\_equity} - \text{current\_equity}}{\text{daily\_start\_equity}}$$
- If drawdown reaches **5.0% or more**:
  1. If a position is open, it **immediately force-closes** it (`KILL_SWITCH_EXIT`).
  2. It sets `kill_switch_triggered = True` and **blocks all new buys** (`KILL_SWITCH_HALT`) for the rest of that UTC day.
  3. At UTC midnight (`00:00`), the benchmark resets to current equity and normal trading resumes.

---

## 5. Persistence & Audit Files Created at Runtime

When you run the bot, two local files are automatically created and updated:

1. **`state.json`**
   - Stores your current `cash`, open `position` (entry price, BTC quantity, entry fee, trailing peak, trailing stop), `realized_pnl`, `total_fees_paid`, `last_processed_candle_ts`, and daily kill-switch status.
   - Written **atomically** (writes to `state.json.tmp` first, then replaces `state.json`) so a crash or `Ctrl+C` mid-write cannot corrupt your ledger.
2. **`trades_log.csv`**
   - Appends one row for **every newly completed 15m candle** evaluated, recording timestamp, close price, `EMA20`, `EMA50`, `RSI14`, action taken (`HOLD`, `BUY`, `SELL`, `KILL_SWITCH_EXIT`, `KILL_SWITCH_HALT`), reason, fill price, fee, realized/unrealized PnL, cash, total equity, and daily drawdown %.

---

## 6. Quick Start & Common Customizations

- **Run on macOS/Linux:** `./run.sh`
- **Run on Windows:** `run.bat`
- **Switch from Kraken to Coinbase:** Open `config.py` and change `EXCHANGE_ID = "coinbase"`.
- **Reset your paper account back to $10,000:** Stop the bot (`Ctrl+C`), delete `state.json` (and optionally `trades_log.csv`), and run it again.
