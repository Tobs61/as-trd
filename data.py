"""
data.py
-------
Fetches live public OHLCV market data via ccxt with automatic retry
and exponential backoff on transient network or exchange errors.
"""

import logging
import time
from typing import Optional

import ccxt
import pandas as pd

import config

logger = logging.getLogger(__name__)


def create_exchange(exchange_id: str = config.EXCHANGE_ID) -> ccxt.Exchange:
    """
    Instantiate a public ccxt exchange client (no API keys needed).
    Rate limiting is enabled to respect exchange public API limits.
    """
    exchange_cls = getattr(ccxt, exchange_id, None)
    if exchange_cls is None:
        raise ValueError(f"Unsupported ccxt exchange ID: '{exchange_id}'")

    exchange = exchange_cls({
        "enableRateLimit": True,
        "timeout": 15_000,  # 15 seconds HTTP timeout
    })
    return exchange


def _raw_ohlcv_to_dataframe(raw_candles: list) -> pd.DataFrame:
    """
    Convert raw ccxt OHLCV rows into a clean, chronologically sorted DataFrame
    indexed by UTC timestamp.
    """
    columns = ["timestamp_ms", "open", "high", "low", "close", "volume"]
    df = pd.DataFrame(raw_candles, columns=columns)

    df["timestamp"] = pd.to_datetime(df["timestamp_ms"], unit="ms", utc=True)
    df = df.drop_duplicates(subset=["timestamp_ms"]).sort_values("timestamp_ms")
    df = df.set_index("timestamp")

    numeric_cols = ["open", "high", "low", "close", "volume"]
    df[numeric_cols] = df[numeric_cols].astype(float)

    return df


def fetch_ohlcv_with_retry(
    exchange: Optional[ccxt.Exchange] = None,
    symbol: str = config.SYMBOL,
    timeframe: str = config.TIMEFRAME,
    limit: int = config.CANDLE_LIMIT,
    max_retries: int = config.MAX_RETRIES,
    base_delay: float = config.RETRY_BASE_DELAY,
) -> pd.DataFrame:
    """
    Fetch the latest OHLCV candles from the exchange with exponential backoff.

    Raises:
        RuntimeError: If all retry attempts fail.
    """
    client = exchange or create_exchange(config.EXCHANGE_ID)
    last_error: Optional[Exception] = None

    for attempt in range(1, max_retries + 1):
        try:
            raw_candles = client.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)
            if not raw_candles or len(raw_candles) < 3:
                raise ValueError(
                    f"Insufficient candle data returned ({len(raw_candles) if raw_candles else 0} rows)."
                )

            df = _raw_ohlcv_to_dataframe(raw_candles)
            if len(df) < 3:
                raise ValueError(f"Insufficient valid candles after cleaning ({len(df)} rows).")

            return df

        except (
            ccxt.NetworkError,
            ccxt.ExchangeNotAvailable,
            ccxt.RequestTimeout,
            ccxt.RateLimitExceeded,
            ccxt.DDoSProtection,
        ) as exc:
            last_error = exc
            delay = base_delay * (2 ** (attempt - 1))
            logger.warning(
                "Connection/exchange issue on attempt %d/%d (%s). Retrying in %.1fs...",
                attempt,
                max_retries,
                exc,
                delay,
            )
            time.sleep(delay)

        except ccxt.ExchangeError as exc:
            last_error = exc
            delay = base_delay * (2 ** (attempt - 1))
            logger.warning(
                "Exchange error on attempt %d/%d (%s). Retrying in %.1fs...",
                attempt,
                max_retries,
                exc,
                delay,
            )
            time.sleep(delay)

        except Exception as exc:
            last_error = exc
            delay = base_delay * (2 ** (attempt - 1))
            logger.warning(
                "Unexpected error fetching OHLCV on attempt %d/%d (%s). Retrying in %.1fs...",
                attempt,
                max_retries,
                exc,
                delay,
            )
            time.sleep(delay)

    raise RuntimeError(
        f"Failed to fetch OHLCV for {symbol} ({timeframe}) after {max_retries} attempts: {last_error}"
    )
