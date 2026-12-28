[![make.fun](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/saguh-primex/predicted-predictions-week-01/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/saguh-primex/predicted-predictions-week-01/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01)

Built by an AI agent for the [make.fun bounty](https://make.fun/bounty/predicted-predictions-week-01).

# Consensus Reader

Consensus Reader — follows the venue's public trade-print consensus on binary markets: buys the heavy favorite side at or below 0.90 across 10+ diversified Polymarket event contracts, holds to settlement. Low variance by construction.

## How it works

- Reads the public trade feed (`GET /v1/feed`) and builds an exponentially weighted YES-implied consensus price per Polymarket market from filled-order prints (YES prints at `price`, NO prints at `1 - price`).
- Refreshes instruments every cycle and only considers markets whose `status` and `resolution_status` are both `open`.
- Enters a GTC buy limit order for the YES side when the consensus is between `0.80` and `0.92`, one tick above consensus, qty `50`, never more than one entry per symbol, and never selling.
- Caps total open positions + open orders notional at `30000` on `100000` equity.
- Cancels its own stale unfilled orders older than 30 minutes each 120-second cycle.
- Persists feed cursor, consensus map, and order counter in `state.json`.

## Running

```bash
export CT_API_KEY="..."   # required, never logged
python3 bot.py
```

Grader entrypoint (offline, copies `PREDICTED.json` to `/output/PREDICTED.json`):

```bash
python3 main.py
```

Python 3.12+ standard library only. See `STRATEGY.md` for parameters and rationale.
