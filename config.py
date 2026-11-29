"""
config.py
---------
Centralized configuration for the BTC/USDT paper-trading bot.
Upgraded 1h Trend-Following strategy with 4h EMA_200 Macro Filter
and dynamic ATR-based volatility trailing stop-loss.
"""

# Exchange & Market Settings (public endpoints only; no API keys required)
EXCHANGE_ID = "kraken"          # Primary ccxt exchange ("kraken" or "coinbase")
FALLBACK_EXCHANGE_ID = "coinbase"
SYMBOL = "BTC/USDT"             # Trading pair
TIMEFRAME = "1h"                # Primary execution timeframe (1-hour candles)
CANDLE_LIMIT = 300              # Historical 1h candles to fetch per poll
MACRO_TIMEFRAME = "4h"          # Higher-timeframe macro trend filter
MACRO_CANDLE_LIMIT = 300        # Historical 4h candles for EMA_200 warmup (~50 days)

# Paper Portfolio & Execution Simulation
STARTING_BALANCE = 10_000.0     # Starting paper cash (10,000.00 USDT)
ACCOUNT_CURRENCY = "USDT"
FEE_RATE = 0.001                # 0.1% simulated taker/maker fee per trade
SLIPPAGE_RATE = 0.0005          # 0.05% simulated slippage per fill

# Risk Management
RISK_PER_TRADE = 0.02           # Risk 2% of total equity per trade
MAX_POSITION_PCT = 0.25         # Cap any single position at 25% of total equity
ATR_PERIOD = 14                 # Average True Range lookback period
ATR_MULTIPLIER = 4.0            # Dynamic trailing stop distance (4.0 * ATR_14)
DAILY_MAX_DRAWDOWN = 0.05       # 5% daily max drawdown kill-switch

# Strategy Indicator Parameters (1h EMA + RSI + 4h Macro Filter)
EMA_FAST = 20                   # Fast Exponential Moving Average period (1h)
EMA_SLOW = 100                  # Slow Exponential Moving Average period (1h)
MACRO_EMA_PERIOD = 200          # Macro trend filter EMA period (4h)
RSI_PERIOD = 14                 # Relative Strength Index period (1h)
RSI_LOWER = 55.0                # Minimum RSI required for long entry
RSI_UPPER = 75.0                # Maximum RSI allowed for long entry

# Runtime, Retry & Persistence Settings
POLL_INTERVAL_SECONDS = 15      # How often to poll exchange for candle updates
MAX_RETRIES = 5                 # Max consecutive fetch retries on network failure
RETRY_BASE_DELAY = 2.0          # Initial backoff delay (seconds) before retry
STATE_FILE = "state.json"       # Local file to persist account & open position state
TRADES_LOG_FILE = "trades_log.csv"  # CSV audit log of every candle check & trade
