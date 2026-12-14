# Scanner 5.1 implementation contract

- Exactly one signal engine; Motor 2 is not included.
- First form three independent source baskets: 6H_MOVERS, 6H_ADX_ER and 24H_MOVERS. Each source basket keeps its own ranking, direction, ten BUY members and ten SELL members. A symbol may appear in more than one source basket; do not merge, deduplicate, move or add symbols between these three source baskets.
- Build two downstream scan baskets from the source baskets: BUY and SELL. Within each downstream direction, merge repeated symbols into one scan membership and retain every source label. Do not remove a symbol from the opposite direction: if source baskets place the same symbol in both BUY and SELL, it must appear once in each downstream basket.
- BUY scan basket only searches for BUY signals; SELL scan basket only searches for SELL signals. The source-basket direction controls the scan direction, not BTC.
- A source-basket membership is not copied back into or used to mutate another source basket. Source-level exclusions and display remain scoped to the exact source and direction.
- Sequential filters: 15m MACD signal-line slope → 5m MACD mixed-slope check once per unique directional scan membership, result persisted → 1m MACD mixed-slope check continuously, without a deadline.
- Only passing members of a stage enter the next stage. Repeated source memberships merged into one downstream direction are evaluated once in that direction; the same symbol in the opposite direction has separate state and is evaluated separately.
- Build each source basket from available valid data. A symbol with missing/invalid candles, ticker or indicator data is isolated and excluded for that cycle; valid symbols in every other source and direction continue scanning. A short source basket is reported as incomplete but never blocks the directional engines.
- The universe refresh is complete for the cycle once every symbol has either valid metrics or has exhausted its current retries. Failed symbols are recorded and retried after cooldown; they do not hold up the scan.
- Never substitute 24h change data into the 6h movers source basket.
- No BTC cross/reversal, BTC initial rating, SMC gate, scan window, cross deadline, no-window session or 30-minute final-filter deadline.
- Emit when 1m passes and a current last-trade price is available.
- Every signal lists all source baskets containing the symbol in that direction.\n- Every automatic, pending and manual signal display includes informational (non-gating) 4h Overall Technical Rating for the signal asset and BTC, with alignment relative to the signal direction, plus the latest formed internal/swing SMC order block for that asset on 15m (direction, zone bounds, creation time and whether it remains active). Missing display data is shown as N/A and never blocks or rejects a signal.
- Keep automatic/manual/23:50 Tehran aggregate reports, daily numbering, Telegram controls, charts, archives, Guardian manager, Futures-only operation and no order placement.
- Independent state namespace: scanner51_v1.
