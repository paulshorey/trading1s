# GC 2021 price, RSI and volume simulator

> Archived fixed-rule GC replay on the three-frame decision data. See the [one-second decision guide](../one-second-decisions.md) for the current workflow.

This development benchmark advances Step 5. It replays fixed rules on the verified GC 2021 delivery selections and OHLCV-1s partitions. Each policy starts flat and can hold one long or one short GC contract. There is no training or event-calendar input.

## Frozen comparison

At each completed UTC minute, require a selected delivery, eligibility on the three completed windows, and finite values for all seven inputs across all variants. The price rule goes long when the 1h and 1m ATR-normalized close changes are positive and the 10m confirmed price pivots show both a higher high and a higher low. The short rule reverses those signs. The RSI switch requires the same directional structure in the 10m confirmed RSI pivots. The volume switch requires 1m window volume above the prior session's volume at the same scheduled offset on the same delivery. A qualifying signal can submit an order only when the portfolio is flat with no pending entry.

Run price alone, price with RSI, price with volume, and all three. Each has identical entry opportunities before its filters and position state, the same contract size and the same execution rules. Compare the combined policy's net P&L with zero and with price alone at the base and doubled friction assumptions. Also report closed-trade drawdown, number of trades, coverage interruptions, ambiguous exits and outstanding positions. Treat this single development year as an engineering and descriptive policy comparison.

## Execution assumptions

- A signal at time T can first act on the open of an observed one-second bar starting at or after T + 1 second and strictly before T + 10 seconds. A pending entry expires, cancels on unknown coverage, or cancels at a trade-date boundary. Every assumed fill pays one adverse tick and a $2.50 fee per side in the base case. Each GC tick is $10 per contract. The stress run uses two ticks and $5 per side.
- Upon entry, place a protective stop ten ticks away and a profit trigger twenty ticks away from the modeled entry price. Treat both as market exits on trigger. Use the open for a gap through either level and the trigger level for an intrabar touch, then apply adverse slippage. If both levels are reached from an open between them, the base ledger uses the stop. A second net figure uses the target first on those same bars. These are conditional bar-model scenarios.
- After five elapsed minutes from the entry bar start, exit at the first observed open. A due time exit, front change or recovery from unknown coverage takes precedence at that open. An outstanding position can span a closure or trade-date boundary. A roll or abstention requests liquidation of the original delivery at its next covered print. Missing coverage while holding flags the trade and requests an exit on recovery. Any position outstanding at run end remains open and is excluded from realized P&L. Fill timestamps identify a one-second bucket. Intrabar execution time is unknown.
- Vendor coverage and the benchmark's prior-volume selection include retrospective quality controls. Fees and slippage are research assumptions. Drawdown uses cumulative net realized P&L at closed trades. Portfolio results do not include margin, interest or mark-to-market drawdown.

## Run and inspect

From the primary checkout with the published GC assets, run:

```sh
uv run research simulate-gc-2021 data/research/gc-simulations
uv run research simulate-gc-2021 data/research/gc-simulations --slippage-ticks 2 --fee-cents 500
```

Use inclusive `--start` and `--end` to replay a shorter 2021 range with a fresh flat portfolio and the already warmed feature history. `--data-root` locates the existing research publications. The command pins the annual feature and decision manifests, verifies the underlying bar source, and checks the daily selection, timestamps, data quality, instrument IDs and closes. The strategy consumes completed features. Horizon outcomes are excluded from its inputs.

Each run prints its output directory. `summary.json` identifies the input datasets, code, policy, costs, file hashes and results. `trades.jsonl` records every closed trade by variant and delivery, including signals, bar times, reference and modeled prices in ticks, gross movement, fees, slippage and net P&L in USD cents. `daily.json` includes every processed trade date, front choice or abstention, eligible minutes, signal counts and daily realized results. Repeating the run with the same inputs, code and configuration verifies the published files.

## GC 2021 results

All four policies shared 334,636 eligible minute closes across 252 trade dates. The table shows realized P&L in dollars for one contract per position. Gross uses the reference prices before fill slippage and fees. The two cost scenarios replay the strategy independently.

| Policy | Base trades | Base gross | Base net | Base net per trade | Stress trades | Stress net |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Price | 22,603 | −$61,570 | −$626,645 | −$27.72 | 23,011 | −$1,215,280 |
| Price + RSI | 10,892 | −$29,250 | −$301,550 | −$27.69 | 11,079 | −$585,160 |
| Price + volume | 15,707 | −$39,420 | −$432,095 | −$27.51 | 15,962 | −$843,270 |
| Price + RSI + volume | 7,593 | −$18,810 | −$208,635 | −$27.48 | 7,703 | −$406,860 |

For the combined policy, 2,443 trades were net winners (32.2%). The base ledger incurred $37,965 in fees and $151,860 in modeled slippage. Maximum closed-trade drawdown was $208,820. Average gross P&L was −$2.48 per trade, compared with −$2.72 for price alone. The confirmation filters reduced total losses mainly by reducing turnover. Each policy lost money before and after modeled costs. Larger entry slippage moves the bracket's reference price, changing exit timing and subsequent trade opportunities in the stress run.

All portfolios ended flat, with zero positions flagged for unknown coverage and zero ambiguous stop/target exits in both scenarios. An independent disk audit reconstructed entry and exit prices and checked all 114,550 closed trades against their original delivery's OHLCV bars, including the 236 trades spanning trade dates across variants and scenarios. It also checked executed signal directions and filters against independently joined per-delivery feature rows. Replaying every scheduled second reproduced both 252-session summaries, daily results and trade ledgers byte for byte.

The pre-structure runner at `6e95a74644aea29662d44e25db347b5faf8c38d4` produced base run `8f2bdca8b198c728b40e6aeb56fe7df1eaf575a6036c46455955dcc3a5b94471` and stress run `0ce8eefc23fffe17e59e9d700db4ad0f60b27bdf5e3b20f8b42cf7190bcfd48d`. The run ID includes the runner source fingerprint. The structure release produced new IDs and reproduced the original daily results and trade ledgers byte for byte at both cost settings.
