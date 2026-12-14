# Scanner 5.1

Single-engine, continuous Kraken Futures scanner. No orders are ever placed.

- One active signal engine only; Motor 2 and its code/workflows are not included.
- First form three independent source baskets: 6H MOVERS, 6H ADX+ER and 24H MOVERS. Each has its own ranking and up to ten BUY and ten SELL members. Source baskets are never merged with one another or mutated by the downstream scan baskets.
- Then form two directional scan baskets. Repeated symbols from the source baskets merge into one membership within BUY or within SELL, with all source labels retained. If the same symbol qualifies in both directions from different source baskets, it remains in both downstream baskets.
- BUY searches only for BUY signals; SELL searches only for SELL signals.
- No BTC crossover, BTC initial condition, scan window, cross window, deadline or expiry.
- Sequential filters: 15m standard MACD signal-line slope → 5m standard MACD mixed-slope check once per unique directional membership with persisted result → 1m standard MACD mixed-slope check polled continuously without a deadline.
- Only passing members of a stage enter the next stage.
- Each source basket uses available valid data. A coin with missing/invalid data is excluded for that cycle; other coins and the opposite direction continue. Short baskets are reported, not used to block scanning. Failed symbols are retried after cooldown.
- 24h data is never used as a fallback for the 6h movers basket.
- SMC is not a gate and cannot approve or reject a signal.
- Every signal shows all source baskets it belongs to in that direction.\n- Every automatic, pending and manual signal display includes informational (non-gating) 4h Overall Technical Rating for the signal asset and BTC, with alignment relative to the signal direction, plus the latest formed internal/swing SMC order block for that asset on 15m (direction, zone bounds, creation time and whether it remains active). Missing display data is shown as N/A and never blocks or rejects a signal.
- Automatic, manual and 23:50 Tehran aggregate reports, Telegram controls, basket removal controls, charts, report archives and Guardian continuity manager are retained.
- Futures-only; no order placement. Independent state namespace: scanner51_v1.

See SCANNER51_SPEC.md for the implementation contract.
