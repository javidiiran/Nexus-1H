# Scanner 5.1

Single-engine, continuous Kraken Futures scanner. No orders are ever placed.

- One active signal engine only; Motor 2 and its code/workflows are not included.
- Shared baskets: 6H MOVERS, 6H ADX+ER and 24H MOVERS, each with BUY and SELL sides.
- Each membership is scanned only in its basket's own direction. Opposite-direction memberships are tracked independently.
- No BTC crossover, BTC initial condition, scan window, cross window, deadline or expiry.
- Sequential filters: 15m standard MACD signal-line slope → 5m standard MACD mixed-slope check once per basket entry with persisted result → 1m standard MACD mixed-slope check polled continuously without a deadline.
- Only passing members of a stage enter the next stage.
- SMC is not a gate and cannot approve or reject a signal.
- Every signal shows all basket sources it belongs to.
- Automatic, manual and 23:50 Tehran aggregate reports, Telegram controls, basket removal controls, charts, report archives and Guardian continuity manager are retained.
- Futures-only; no order placement. Independent state namespace: scanner51_v1.

See SCANNER51_SPEC.md for the implementation contract.
