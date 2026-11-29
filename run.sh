#!/usr/bin/env bash
set -euo pipefail

# Navigate to the directory containing this script
cd "$(dirname "$0")"

# 1. Verify Python 3 is available
if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is not installed or not in PATH."
  exit 1
fi

# 2. Create a local virtual environment if it doesn't exist yet
if [ ! -d ".venv" ]; then
  echo "Creating virtual environment in .venv..."
  python3 -m venv .venv
fi

# 3. Activate the virtual environment
# shellcheck disable=SC1091
source .venv/bin/activate

# 4. Install dependencies only if missing (or when --install is passed)
if [ "${1:-}" = "--install" ] || ! python -c "import ccxt, pandas, pandas_ta" >/dev/null 2>&1; then
  echo "Installing required libraries from requirements.txt..."
  python -m pip install --upgrade pip
  python -m pip install -r requirements.txt
fi

# 5. Start the paper-trading bot (unbuffered so live terminal card refreshes cleanly)
echo "Starting BTC/USDT paper-trading bot (press Ctrl+C to stop)..."
export PYTHONUNBUFFERED=1
exec python -u main.py
