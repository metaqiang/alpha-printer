# Alpha Printer 9

A US equities manual-execution position-sizing desk and real-data historical backtester. Both the live desk and the backtest engine share the same **Opening Range & Relative Volume** strategy, computed strictly from real US equity market data.

## Quick Start

On macOS, double-click `Start-Alpha-Printer.command`, or run the command below from the repository root. Requires Python 3.11+ with `America/New_York` and `Asia/Shanghai` timezone data; the server runs using only the Python standard library.

```sh
python3 server.py --open
```

- **[Trading Desk](http://127.0.0.1:8767/#desk)**: Connects to live US equity quotes and 20-day real opening baselines. Based on your current live equity, peak equity, per-trade risk budget, and short-selling toggle, it calculates optimal manual-execution sizing in real time (symbol, side, exact share count, notional allocation, limit price, stop-loss, take-profit, 15:50 ET same-day flat exit, and multi-tier risk comparison) and supports logging manual fills for live stop/target tracking.
- **[Strategy Backtest](http://127.0.0.1:8767/#lab)**: Switches between **10-year historical real data (Alpaca SIP)** and **recent live real data (CNBC synced through the latest market close)**. Pick any date range to compute daily positions, entry/exit trade reviews, annual performance, rolling windows, stress tests, and CSV exports, or sync backtest parameters directly to the Trading Desk in one click.
- **[Risk Controls](http://127.0.0.1:8767/#risk)**: Displays the current account drawdown tier, daily loss circuit breaker, and manual entry-halt toggle. **[Schwab Fills](http://127.0.0.1:8767/#broker)** supports optional read-only authorization to inspect account executions. There is no automated live order placement or cancellation; all live orders and protective stops must be placed through your official broker client.

Press `Ctrl+C` to stop the server. If the default port is in use, pass `--port 8790`. Do not share the same account state directory across multiple processes.

## Strategy Overview

The strategy evaluates the market once per day at **10:00 ET** across a 6-stock universe (`AAPL`, `AMD`, `INTC`, `MSFT`, `NVDA`, `TSLA`), scoring the first 5-minute range, 30-minute price-volume direction, final 5-minute reversal, and peer-group relative volume to select at most one symbol.

- **Entry**: Single attempt at **10:05 ET** by default; no chasing beyond the limit price.
- **Exits**: **1.5%** stop-loss, **5.0%** take-profit, and mandatory flat exit no later than **15:50 ET** (no overnight positions).
- **Risk Sizing & Drawdown Tiers**: Default risk budget **0.90%** per trade, notional cap **65%**. At **4%** and **6%** drawdown, both limits scale down to **1/2** and **1/4** of normal; at **11%** drawdown, new entries pause. Existing accounts retain their saved configuration and strategy.

Read-only Schwab quote simulation polls roughly every 30 seconds and advances on completed 5-minute bars. For manual execution, review the day's signal at **10:00 ET**, complete confirmation before **10:04:30 ET**, and verify the **10:05 ET** fill after **10:10 ET** (do not chase missed fills). See page 4 of the review PDF for the execution schedule and Beijing time conversions.

### 10-Year Historical Snapshot (Local)

Covers **2016-10-03 to 2026-09-30** across **2,491 trading days** with **618 trades** (~1 trade every 4 trading days):

- **Equity Growth**: \$50,000.00 -> \$226,931.34
- **CAGR**: 16.34%
- **Max Drawdown (5-min)**: 6.48%
- **Annualized Sharpe**: 1.95

> **Disclaimer**: The fixed universe and strategy parameters were selected using historical data. Network latency is modeled via minute-level scenario simulation rather than a live order-routing pipeline. Future drawdowns and losses may exceed historical records.

### Documentation & Research Artifacts

- [4-Page Review PDF](output/pdf/Alpha-Printer-Strategy-9.pdf), [Daily Ledger CSV](output/Alpha-Printer-Daily-9.csv), and [Research Methodology & Reproduction](docs/research9.md)
- [10-Year Release Results](experiments/release9.json), [Parameter & Universe Robustness](experiments/robustness9.json), and [Latency Experiments](experiments/latency9.json)
- [Release 8 Archive](docs/research8.md)
- [Release 7 Review](docs/Alpha-Printer-Strategy-7.md), [Release 7 Results](experiments/release7.json), and [Release 6 Archive](docs/Alpha-Printer-Research.md)
- [Backtests & Daily Positions](docs/backtests.md)
- [Paper Account & Recovery](docs/forward.md)
- [Schwab Read-Only Setup](docs/schwab.md)

## Market Data & Deployment

The development environment can use an existing local 10-year Alpaca SIP historical snapshot and sync recent 5-minute bars from CNBC on the backtest page. **This repository does not include raw market data snapshots, account state, or API credentials.**

If you have an authorized local snapshot directory containing `manifest.json`, `coverage.json`, and per-symbol CSV files, launch the server pointing to it:

```sh
ALPHA_PRINTER_HISTORY=/path/to/snapshot python3 server.py --open
```

You can also build a standalone snapshot from authorized 5-minute CSV files (one file per symbol, timezone-aware bar-open timestamps, columns `timestamp,open,high,low,close,volume`, with 20 full trading days of warm-up data prior to `--start`). The target directory must not already exist:

```sh
python3 history_import.py --csv /path/to/bars/*.csv --start 2021-10-01 --end 2026-09-30 --directory data/local --require-complete
ALPHA_PRINTER_HISTORY=data/local python3 server.py --open
```

Supports 1 to 13 whitelisted US equities; backtests default to the intersection with the 6-stock universe (or all imported symbols if the intersection is empty). Custom datasets do not overwrite fixed research reports. See [Market Data Import](docs/import5y.md) for details.

> **Security & Licensing Notice**: This server binds to loopback (`127.0.0.1`) for trusted single-user local use only. It does not provide multi-user authentication, account isolation, tenant authorization, or independent auditing—do not expose it publicly behind a reverse proxy. Verify commercial display and redistribution rights before publishing market data, charts, or downloads ([Alpaca explicitly restricts API data redistribution](https://alpaca.markets/support/redistribute-alpaca-api)). Broker credentials are supplied to the local backend at runtime only.

## Testing

```sh
TZ=UTC0 python3 -B -m unittest discover -s tests
deno run --no-config --no-remote tests/terminal_charts.js
```

The local 10-year extension tests also require `data/long/early.bin` matching the recent market data version. See [Research Methodology & Reproduction](docs/research9.md) for independent verification, ledger generation, and 1-minute replay commands.

Full chart and interactive UI regression tests use Deno, jsdom, and the local research snapshot (creating an isolated temporary account):

```sh
TZ=UTC0 python3 -B tests/terminal_fixtures.py | deno run --unstable-detect-cjs --node-modules-dir=manual --allow-read --allow-env tests/check_terminal.js
```
