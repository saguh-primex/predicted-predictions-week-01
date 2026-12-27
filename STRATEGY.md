# Strategy — Consensus Reader

## Idea

The venue serves no quotes, so the market's consensus probability is reconstructed from public trade prints. For each open Polymarket binary market (`*_YES.POLYMARKET`), we keep an exponentially weighted mean of fill prices on the YES symbol and on its NO sibling; a NO print at `p_no` implies a YES probability of `1 - p_no`. The combined count-weighted consensus `y` is the YES probability. When the favorite is expensive but not near-certain (`0.80 <= y <= 0.92`) we buy the YES side slightly above consensus and hold to settlement.

## Parameters

| Parameter | Value | Meaning |
|---|---|---|
| EW window | 20 fills | `alpha = 2 / (20 + 1) ≈ 0.0952` |
| Min prints | 3 | skip symbols with fewer implied YES fills |
| Entry band | `0.80 <= y <= 0.92` | heavy favorite, not a lottery ticket |
| Limit price | `y + 0.01`, rounded to `price_increment` | one tick above consensus, take-able |
| Order qty | `50` contracts | fixed size per entry |
| Max new entries | 1 per symbol, ever | persisted in `state.json` |
| Notional cap | `30000` of `100000` equity | open positions + open orders + new entry |
| Order TIF | `gtc` | cancel if unfilled after 30 min |
| Stale order age | 30 min | housekeeping DELETE each cycle |
| Cycle | 120 s | poll feed, refresh instruments, housekeep, evaluate |
| Warm-up | up to 2000 feed events | builds consensus map on first run |
| Client order id | `mf1.<COMMIT8>.<n>` | persisted accepted-order counter |
| Sell policy | never | hold to settlement |

Safety: instruments are refreshed every cycle and entries require both `status == "open"` and `resolution_status == "open"`, so the bot never buys into a disputed/proposed market where the venue only accepts position-reducing orders. Sibling NO instrument must also be open if listed. All API/position failures skip entry evaluation rather than guessing.

## Why MPPM with γ = 10

We evaluate wealth under monetary power utility (MPPM / CRRA with risk aversion `γ = 10`), which heavily penalizes variance and left-tail outcomes. The strategy is built for that objective:

- **Small, diversified, favorable-edge entries.** Each trade buys a high-probability outcome at an 80–92¢ consensus for a modest expected edge (buying one tick above consensus at the favorite side). Returns come from many uncorrelated Polymarket events rather than any single outcome.
- **No lottery tails.** Restricting to `y >= 0.80` excludes cheap longshots whose payoff distribution is dominated by rare, large gains and frequent total losses — exactly the skew that a γ = 10 objective dislikes and that produces high variance.
- **Capped at 0.92.** Avoiding near-certainty prices above 0.92 keeps the per-trade edge worth the capital lock-up and settlement risk (dispute/resolution uncertainty), rather than chasing pennies of yield at maximum event risk.
- **Bounded exposure.** A 30% notional cap on 100k equity and fixed 50-contract entries keep position sizes small and diversified across 10+ event contracts, so no single resolution can dominate portfolio utility.
- **Hold to settlement, never sell.** No stop-outs or momentum churn; each position resolves as a binary payoff, and expected utility is maximized by collecting the consensus-implied edge across many independent bets.

With γ = 10, the certainty-equivalent growth rate rewards a portfolio of small positive-expectancy, high-win-rate bets and punishes tail risk; this strategy's construction is low variance by design.
