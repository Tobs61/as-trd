"""
config.py
---------
Centralized configuration for the BTC/USDT paper-trading bot.
All capital, risk, fee, slippage, indicator, and runtime parameters live here.
"""

# Exchange & Market Settings (public endpoints only; no API keys required)
EXCHANGE_ID = "kraken"          # Primary ccxt exchange ("kraken" or "coinbase")
FALLBACK_EXCHANGE_ID = "coinbase"
SYMBOL = "BTC/USDT"             # Trading pair
TIMEFRAME = "15m"               # Candle interval
CANDLE_LIMIT = 200              # Number of historical candles to fetch per poll

# Paper Portfolio & Execution Simulation
STARTING_BALANCE = 10_000.0     # Starting paper cash (10,000.00 USDT)
ACCOUNT_CURRENCY = "USDT"
FEE_RATE = 0.001                # 0.1% simulated taker/maker fee per trade
SLIPPAGE_RATE = 0.0005          # 0.05% simulated slippage per fill

# Risk Management
RISK_PER_TRADE = 0.02           # Risk 2% of total equity per trade
MAX_POSITION_PCT = 0.25         # Cap any single position at 25% of total equity
TRAILING_STOP_PCT = 0.02        # 2% trailing stop-loss distance
DAILY_MAX_DRAWDOWN = 0.05       # 5% daily max drawdown kill-switch

# Strategy Indicator Parameters (Trend-Following EMA + RSI)
EMA_FAST = 20                   # Fast Exponential Moving Average period
EMA_SLOW = 50                   # Slow Exponential Moving Average period
RSI_PERIOD = 14                 # Relative Strength Index period
RSI_LOWER = 50.0                # Minimum RSI required for long entry
RSI_UPPER = 70.0                # Maximum RSI allowed for long entry (avoid overbought)

# Runtime, Retry & Persistence Settings
POLL_INTERVAL_SECONDS = 15      # How often to check for a newly closed candle
MAX_RETRIES = 5                 # Max consecutive fetch retries on network failure
RETRY_BASE_DELAY = 2.0          # Initial backoff delay (seconds) before retry
STATE_FILE = "state.json"       # Local file to persist account & open position state
TRADES_LOG_FILE = "trades_log.csv"  # CSV audit log of every candle check & trade
