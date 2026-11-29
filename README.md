# BTC/USDT Paper-Trading Bot — Conceptual & Technical Guide

This document explains **what this application does**, **how the modules fit together**, and the **quantitative trading, risk-management, and terminal UI concepts** behind it.

---

## 1. Big Picture: What Is This App?

This is a **simulated (paper) cryptocurrency trading bot** for **`BTC/USDT`** on **15-minute (`15m`) candles**, designed to run directly in your terminal with a **live, auto-refreshing visual status card**.

- It fetches **live public market data** from Kraken (or Coinbase) via `ccxt`—**no API keys, exchange logins, or real money** are required.
- It manages a simulated **`10,000.00 USDT`** portfolio—matching the `BTC/USDT` quote currency **1-to-1** with zero currency mismatch.
- It models real-world trading friction (**0.1% fees** and **0.05% slippage**), caps every trade at **25% of total equity** (`MAX_POSITION_PCT = 0.25`), enforces a **2% trailing stop-loss** and a **5% daily max drawdown kill-switch**, and persists state across restarts.

---

## 2. How the System Works (End-to-End Flow)

Every second, `main.py` updates the live countdown and refreshes the terminal status card. Every **15 seconds** (and immediately when a 15-minute candle closes), it polls Kraken for fresh candles and checks whether a **new completed 15-minute candle** is ready:

```text
┌───────────────────────────────────────────────────────────────────┐
│ main.py (1s UI Loop + 15s Market Poll + CSV Audit Logger)         │
│  1. Poll exchange every 15s (or at 15m close) via data.py         │
│  2. Check if a NEW completed candle exists (df.index[-2])         │
│  3. Render Live Visual Status Box in terminal using ANSI codes    │
└───────────────────────────────┬───────────────────────────────────┘
                                │ New closed candle found
                                ▼
┌───────────────────────────────────────────────────────────────────┐
│ strategy.py (Signal Engine — Anti-Lookahead)                      │
│  • Drops the live forming candle (iloc[-1])                       │
│  • Computes 20-EMA, 50-EMA, and 14-RSI on closed candles          │
│  • Evaluates BUY / SELL / Trailing Stop strictly on iloc[-2]      │
└───────────────────────────────┬───────────────────────────────────┘
                                │ SignalResult (BUY / SELL / HOLD)
                                ▼
┌───────────────────────────────────────────────────────────────────┐
│ paper_broker.py (Simulated Execution & Risk Ledger)               │
│  • Enforces 5% daily drawdown kill-switch                         │
│  • Sizes trade via 2% risk rule, capped at 25% of total equity    │
│  • Applies 0.05% slippage + 0.1% fee on every BUY and SELL        │
│  • Atomically persists state to state.json                        │
└───────────────────────────────┬───────────────────────────────────┘
                                │
                                ▼
       Live Terminal Status Card  +  trades_log.csv  +  bot.log
```

---

## 3. Updated Project File Structure

### Core Python Trading Bot
| File | Role | What It Does |
| :--- | :--- | :--- |
| **`config.py`** | Settings & Risk Knobs | Defines exchange (`kraken`), pair (`BTC/USDT`), timeframe (`15m`), starting balance (`10,000.00 USDT`), fee (`0.1%`), slippage (`0.05%`), risk per trade (`2%`), **`MAX_POSITION_PCT = 0.25`** (25% cap), trailing stop (`2%`), daily max drawdown (`5%`), and EMA/RSI periods. |
| **`data.py`** | Public Market Data | Fetches the latest 200 OHLCV candles via `ccxt`, cleans/sorts them into a UTC `pandas.DataFrame`, and retries with **exponential backoff** if the network drops. |
| **`strategy.py`** | Trend-Following Logic | Evaluates `20-EMA`, `50-EMA`, `14-RSI`, and the 2% trailing stop strictly on completed candles (`iloc[-2]` and `iloc[-3]`) using `pandas_ta`. |
| **`paper_broker.py`** | Simulated Broker | Tracks `USDT` cash, open `BTC` positions, entry price, fees, slippage, realized/unrealized PnL, the 25% equity position cap, and the 5% daily kill-switch, saving atomically to `state.json`. |
| **`main.py`** | Terminal Status Card & Loop | Polls candles, logs every candle evaluation to `trades_log.csv`, writes internal diagnostics to `bot.log`, and refreshes a clean ANSI visual status box in the terminal. |
| **`requirements.txt`** | Python Dependencies | Lists `ccxt`, `pandas`, and `pandas_ta`. |
| **`run.sh` / `run.bat`** | One-Click Launchers | Automatically create `.venv`, install missing dependencies, and launch `python -u main.py` unbuffered so the live terminal card updates smoothly. |

### Minimal Environment Health-Check Server
| File | Role | What It Does |
| :--- | :--- | :--- |
| **`server.ts`** | Minimal Port 3000 Server | Starts a bare-bones Node.js HTTP server on `0.0.0.0:3000` returning `<html><body></body></html>` (`200 OK`) so the AI Studio environment health check passes cleanly without doing any extra work. |
| **`public/index.html`** | Blank HTML Page | Minimal `<html><body></body></html>` placeholder. |
| **`package.json` / `tsconfig.json`** | Node.js Metadata | Defines `"dev": "node server.ts"` and TypeScript validation scripts (`npm run build` / `npm run lint`). |

---

## 4. The Live Visual Terminal Status Card (`main.py`)

Instead of scrolling single-line logs, `main.py` clears and redraws an ANSI-formatted status card in place every second, giving you a real-time cockpit:

1. **Market & Asset Header**
   - Displays `Crypto Spot Market (Kraken) | Asset: Bitcoin (BTC/USDT) | Timeframe: 15m` plus the active `25%` max position cap.
2. **Live Countdown**
   - Shows the live `MM:SS` countdown remaining until the current 15-minute candle closes and the next strategy evaluation executes, alongside the live forming price and last closed candle price.
3. **Account Summary (`USDT`)**
   - Shows **Cash Balance**, **Open BTC Position** (quantity, entry price, trailing stop level), **Current Equity (`USDT`)**, **Net Realized PnL**, **Unrealized PnL**, and **Daily Drawdown %** with the **Kill-Switch** status (`ARMED (OK)` or `TRIGGERED (HALTED)`).
4. **Plain-English Strategy Checklist (Why it is HOLDING or BUYING)**
   - **`[✓ / ✗]` Trend Check:** Compares `EMA20` vs. `EMA50` and shows the exact `$` spread or exact `$` gap still needed for a bullish crossover.
   - **`[✓ / ✗]` Momentum Check:** Shows `RSI14` and whether it sits inside the `50–70` buy zone.
   - **`[✓ / ✗]` Safety Check:** Confirms daily drawdown is below the `5.0%` kill-switch threshold.
5. **Recent Trade History**
   - Reads `trades_log.csv`, filters out `HOLD` and `KILL_SWITCH_HALT` rows, and displays the **last 5 executed `BUY` / `SELL` trades** with timestamp, BTC size, fill price, fee, and realized PnL.

---

## 5. Core Quantitative & Risk Rules

### A. Anti-Lookahead Guard (`iloc[-2]` vs. `iloc[-1]`)
Exchanges include the currently forming candle as the last row (`iloc[-1]`). Because an unclosed candle's price and indicators flicker until the 15-minute bar finishes, `strategy.py` always slices off `iloc[-1]` (`closed_df = raw_df.iloc[:-1]`) and evaluates signals strictly on the latest **completed** candle (`raw_df.iloc[-2]`) and prior completed candle (`raw_df.iloc[-3]`).

### B. Trend-Following Entry & Exit Rules
- **Buy Signal (when flat):**
  1. `20-EMA` crosses **above** `50-EMA` on the latest completed candle (`prev_ema20 <= prev_ema50` and `curr_ema20 > curr_ema50`).
  2. `14-RSI` is between **50 and 70** (bullish momentum without chasing overbought extremes).
- **Sell / Exit Signal (when holding BTC):**
  1. `20-EMA` crosses **below** `50-EMA`, **OR**
  2. Completed candle closes at or below the **2% trailing stop-loss** (`highest_close_since_entry * 0.98`).

### C. Position Sizing Cap (`MAX_POSITION_PCT = 0.25`), Fees & Slippage
- **Slippage (`0.05%`):** Buys fill 0.05% higher (`price * 1.0005`); sells fill 0.05% lower (`price * 0.9995`).
- **Fees (`0.1%`):** Charged on the notional value of every buy and sell.
- **25% Equity Cap:** `PaperBroker.buy()` calculates the 2% equity risk quantity (`(equity * 0.02) / (exec_price * 0.02)`) and caps it at **`equity * 0.25 / exec_price`** (and available cash), ensuring no single trade ever puts more than **25% of total equity** into one position.

### D. 5% Daily Max Drawdown Kill-Switch
At UTC midnight, `paper_broker.py` snapshots `daily_start_equity`. If live equity drops **5% or more** below that day's starting equity:
1. Any open BTC position is force-closed (`KILL_SWITCH_EXIT`).
2. New buys are blocked (`KILL_SWITCH_HALT`) until the next UTC day begins.

---

## 6. Runtime Files & Quick Start

- **Start on macOS / Linux:**
  ```bash
  ./run.sh
  ```
- **Start on Windows:**
  ```bat
  run.bat
  ```
- **Files generated automatically while running:**
  - `state.json` — Atomic snapshot of cash, open BTC trade, trailing stop, and daily drawdown state.
  - `trades_log.csv` — Complete CSV audit log of every 15m candle evaluation and executed trade.
  - `bot.log` — Internal retry and diagnostic logs (kept out of stdout so the terminal status card stays clean).
- **Reset your paper account back to `10,000.00 USDT`:** Stop the bot (`Ctrl+C`), delete `state.json` (and optionally `trades_log.csv`), and run `./run.sh` again.
