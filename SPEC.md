# SPEC: predicted-predictions-week-01 race bot (consensus-reader-c2cz)

Write ALL files in this repo (current dir). Python 3.12+ stdlib ONLY.

## Files to write
1. `bot.py` — live trading bot
2. `main.py` — grader entrypoint: copies PREDICTED.json from repo root to /output/PREDICTED.json, exits 0, offline-safe.
3. `README.md` — "Consensus Reader — follows the venue's public trade-print consensus on binary markets: buys the heavy favorite side at or below 0.90 across 10+ diversified Polymarket event contracts, holds to settlement. Low variance by construction."
4. `LICENSE` — MIT.
5. `STRATEGY.md` — parameters, MPPM γ=10 rationale (small diversified favorable-edge entries, no lottery tails).

## Market data (venue serves NO quotes; we derive consensus from public trade prints)
- GET https://api.predicted.gg/v1/feed?after=<cursor>&limit=100  → JSON {items:[{seq, event:{...}}...], next_cursor, has_more}. Each item where event.type=="order.filled" has fields like order_id, symbol, side, price, filled_qty (inspect actual shape at runtime and adapt: print one raw item first run). Only items for symbols ending ".POLYMARKET" with asset_class "prediction" matter.
- Maintain an in-memory (and state.json) map: per symbol, exponentially-weighted mean of last ~20 fill prices per side (YES side price = price for YES symbol; the NO symbol price p_no implies YES price 1-p_no — use YES-implied = mean).
- On first run, page the feed back up to 2000 events to warm the map.
- Cache the tradable instruments list: GET /v1/instruments?asset_class=prediction (auth: Bearer $CT_API_KEY). Keep those with resolution_status=="open" and status=="open". NOTE: venue accepts only orders that REDUCE position once a market is disputed/proposed — track resolution_status each cycle; never buy into non-open.

## Strategy
- Universe: all open YES.POLYMARKET instruments. For each, consensus YES price y = EW mean of implied YES fills (from YES prints and 1−NO prints). If a symbol has <3 prints, skip.
- Entry: if 0.80 <= y <= 0.92 and we hold no position on that symbol and open orders on it < 1:
  place BUY limit for the YES symbol at y + 0.01 (one tick above consensus, i.e. take-able), qty "50", time_in_force "gtc", client_order_id `mf1.<COMMIT8>.<n>` (COMMIT8 from file `commit8`, n from persisted counter in state.json, decimal string, increments on every accepted order).
- Position sizing guard: skip entry if that would make total notional of all open positions + orders > 30000 (out of 100k equity); max 1 new entry per symbol.
- Housekeeping each cycle (every 120s): cancel our stale unfilled orders older than 30 minutes (GET /v1/orders?status=open then DELETE /v1/orders/<id>); re-evaluate entries.
- Never sell (close_only risks); hold to settlement.
- Logging: one line per action, UTC timestamp. try/except around everything; never crash; sleep between errors.

## Venue API notes (auth Bearer $CT_API_KEY, base https://api.predicted.gg)
- POST /v1/orders: {"client_order_id","symbol","asset_class":"prediction","side":"buy","qty":"50","type":"limit","limit_price":"0.85","time_in_force":"gtc"} — all numbers STRINGS; limit_price multiple of the instrument price_increment (0.001 or 0.01).
- GET /v1/orders?status=open → {items:[...]}; DELETE /v1/orders/<id> to cancel.
- GET /v1/positions; GET /v1/account.
- 429/503: sleep Retry-After seconds.
- Never print the API key; CT_API_KEY from env only. py_compile both files at end and report.
