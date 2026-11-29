# BTC/USDT Paper-Trading Bot — Architecture, Backtest & Conceptual Guide

This repository contains a modular Python paper-trading bot and 2-year historical backtester for **`BTC/USDT`**, built with strict anti-lookahead engineering, realistic execution friction, and a live terminal visual cockpit.

---

## 1. Big Picture: What Does This App Do?

- Connects to **public market data** via `ccxt` (Kraken for live `1h`/`4h` candles, with automatic fallback for deep 2-year historical backtesting)—**no API keys or real money** required.
- Trades a simulated **`10,000.00 USDT`** portfolio aligned 1-to-1 with `BTC/USDT`.
- Models real-world trading friction (**0.1% fees** per trade, **0.05% slippage** per fill), caps any single position at **25% of total equity** (`MAX_POSITION_PCT = 0.25`), protects capital with a **dynamic `4.0 × ATR_14` trailing stop-loss** and a **5% daily max drawdown kill-switch**, and persists state across restarts.
- Renders a **live, auto-refreshing visual status card** in your terminal (`main.py`) instead of noisy scrolling logs.

---

## 2. Upgraded Strategy Rules (`1h` + `4h` Macro Filter + Dynamic ATR)

To eliminate 15-minute sideways chop and fee drag, the strategy operates on **1-hour (`1h`) candles** gated by a **4-hour (`4h`) macro trend filter**:

### Entry Rules (`BUY` — only when flat & daily kill-switch is armed)
All three checks must pass on the **latest completed candle (`iloc[-2]`)**:
1. **Macro Trend Filter (`4h EMA_200`):** The latest completed `4h` candle closed **above** its `200`-period EMA (`4h Close > 4h EMA_200`), keeping the bot in cash during macro bear/chop regimes.
2. **1h Trend Crossover (`EMA_20` / `EMA_100`):** The `1h` 20-period EMA crosses **above** the `1h` 100-period EMA (`prev_ema20 <= prev_ema100` and `curr_ema20 > curr_ema100`).
3. **1h Momentum Zone (`RSI_14`):** The `1h` 14-period RSI is between **`55` and `75`**, confirming trend strength without entering exhausted blow-off spikes.

### Exit Rules (`SELL` — when holding BTC)
The position closes on the latest completed `1h` candle if **either** occurs:
1. **Dynamic Volatility Trailing Stop (`4.0 × ATR_14`):** Tracks the highest completed close since entry and sets `trailing_stop = highest_close - (4.0 × ATR_14)` (ratcheting **upward only**). If a completed `1h` candle closes at or below the trailing stop, the bot exits.
2. **Bearish Crossover:** `EMA_20` crosses **below** `EMA_100`.

### Position Sizing & Risk Controls
- **2% Equity Risk Sizing + 25% Max Equity Cap:** Quantity is sized from 2% equity risk over the `4.0 × ATR_14` stop distance and strictly capped at **`MAX_POSITION_PCT = 0.25`** (at most 25% of total equity per trade).
- **5% Daily Max Drawdown Kill-Switch:** If equity drops `>= 5%` from the UTC day's starting equity, any open position is force-closed (`KILL_SWITCH_EXIT`) and new entries are halted (`KILL_SWITCH_HALT`) until the next UTC day.
- **Anti-Lookahead Guard:** Both `1h` and `4h` feeds always slice off `iloc[-1]` (the forming candle) before computing indicators or evaluating signals.

---

## 3. 2-Year Historical Backtest Results (`backtest.py`)

Benchmarked over **2 years (`2024-11-29` → `2026-11-29`)** of historical `BTC/USDT` candles (`0.1%` fees, `0.05%` slippage, `25%` max equity position cap, `5%` daily drawdown kill-switch, strict closed-candle evaluation):

| Metric | Baseline (`15m` EMA 20/50, RSI 50–70, Fixed 2% Stop) | Upgraded (`1h` EMA 20/100, RSI 55–75, `4h EMA_200`, `4.0×ATR_14`) |
| :--- | :---: | :---: |
| **Starting Equity** | `$10,000.00 USDT` | `$10,000.00 USDT` |
| **Ending Equity** | `$6,391.36 USDT` | **`$10,096.54 USDT`** |
| **Total Return %** | `-36.09%` | **`+0.97%`** |
| **Buy & Hold Return %** | `-38.70%` | `-38.65%` |
| **Total Trades** | `633` | **`44`** |
| **Win Rate %** | `20.54%` | **`34.09%`** |
| **Profit Factor** | `0.57` | **`1.09`** |
| **Total Fees Paid** | `$2,500.84 USDT` | **`$224.17 USDT`** |
| **Max Drawdown %** | `36.13%` | **`3.82%`** |

### Running the Backtester
```bash
# Run the active upgraded 1h strategy backtest
python backtest.py

# Compare the legacy 15m baseline vs. the upgraded 1h strategy side-by-side
python backtest.py --compare

# Run only the legacy 15m baseline
python backtest.py --mode baseline
```
Downloaded candles are cached automatically in `data_cache/` so subsequent backtest runs execute in seconds. *(Note: Because Kraken's public `/0/public/OHLC` REST endpoint caps history at the latest ~720 candles, `backtest.py` automatically falls back to Binance/Coinbase/OKX via `ccxt` when fetching the full 2-year dataset.)*

---

## 4. Live Terminal Visual Status Card (`main.py` & `./run.sh`)

When running, `main.py` clears and refreshes an ANSI-formatted cockpit every second:
- **Market & Asset:** `Crypto Spot Market (Kraken) | Asset: Bitcoin (BTC/USDT) | Timeframe: 1h (Macro: 4h)`
- **Live Countdown:** Real-time `MM:SS` timer until the current `1h` candle closes and the next evaluation runs.
- **Account Summary (`USDT`):** Cash balance, open BTC position (with active dynamic ATR stop price), current equity, net realized PnL, unrealized PnL, and daily drawdown % / kill-switch status.
- **Plain-English Strategy Checklist:**
  - `[✓ / ✗]` **Macro Filter:** `4h` Close vs. `4h EMA_200` and exact `$` spread/gap.
  - `[✓ / ✗]` **1h Trend Check:** `EMA20` vs. `EMA100` and exact `$` gap needed for a bullish crossover.
  - `[✓ / ✗]` **Momentum Check:** `RSI14` vs. the `55–75` buy zone.
  - `[•]` **Volatility Stop:** Current `ATR14`, `4.0 × ATR` stop distance, and active/projected trailing stop price.
  - `[✓ / ✗]` **Safety Check:** Confirms daily drawdown is below `5.0%`.
- **Recent Trade History:** Last 5 executed `BUY` / `SELL` trades from `trades_log.csv` (filtering out `HOLD` rows).

---

## 5. Project Structure & `.gitignore` Protection

| File / Folder | Purpose |
| :--- | :--- |
| **`config.py`** | Centralized settings (`10,000.00 USDT`, `1h` / `4h`, `MAX_POSITION_PCT = 0.25`, `ATR_MULTIPLIER = 4.0`, fees, slippage, kill-switch). |
| **`data.py`** | Public `ccxt` OHLCV fetcher with exponential backoff retries. |
| **`strategy.py`** | `1h` EMA(20/100) + RSI(55–75) + `4h EMA_200` macro filter + dynamic `ATR_14` trailing stop (`pandas_ta` with built-in `pandas` fallback for Python 3.11). |
| **`paper_broker.py`** | Simulated execution engine (`0.1%` fee, `0.05%` slippage, 25% equity cap, 5% daily kill-switch, atomic `state.json` persistence). |
| **`main.py`** | Live polling loop, CSV audit logger (`trades_log.csv`), and ANSI terminal visual status card. |
| **`backtest.py`** | 2-year historical `ccxt` downloader, local `data_cache/` manager, and baseline/upgraded backtest engine. |
| **`run.sh` / `run.bat`** | One-click launchers that set up `.venv`, install `requirements.txt`, and run `python -u main.py`. |
| **`server.ts` & `public/index.html`** | Minimal port `3000` Node.js health-check server serving `<html><body></body></html>`. |
| **`.gitignore`** | Protects live runtime files (`state.json`, `state.json.tmp`, `trades_log.csv`, `bot.log`, `data_cache/`, `.venv/`, `__pycache__/`, `node_modules/`) from being tracked or overwritten by Git. |

---

## 6. Quick Start

- **macOS / Linux:**
  ```bash
  ./run.sh
  ```
- **Windows:**
  ```bat
  run.bat
  ```
- **Reset Paper Portfolio back to `10,000.00 USDT`:** Stop the bot (`Ctrl+C`), delete `state.json` and `trades_log.csv`, and run `./run.sh` again.
