# Scanner 5.1 implementation contract

- Exactly one signal engine; Motor 2 is not included.
- A single cycle scans BUY and SELL basket memberships independently.
- BUY memberships can only produce BUY; SELL memberships can only produce SELL. Direction comes from the basket, not BTC.
- Shared baskets: 6H_MOVERS, 6H_ADX_ER, 24H_MOVERS.
- Sequential filters: 15m MACD signal-line slope → 5m MACD mixed-slope check once per membership entry, result persisted → 1m MACD mixed-slope check continuously, without a deadline.
- Only passing members of a stage enter the next stage.
- No BTC cross/reversal, BTC initial rating, SMC gate, scan window, cross deadline, no-window session or 30-minute final-filter deadline.
- Emit when 1m passes and a current last-trade price is available.
- Every signal lists all basket sources containing the symbol.
- Keep automatic/manual/23:50 Tehran aggregate reports, daily numbering, Telegram controls, charts, archives, Guardian manager, Futures-only operation and no order placement.
- Independent state namespace: scanner51_v1.
