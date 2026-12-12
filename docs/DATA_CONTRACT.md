# Canonical market-data contract — v0.1

Each observation represents one instrument, venue, timeframe and interval label. Timestamps must be timezone-aware and are normalized to UTC.

| Field | Meaning |
|---|---|
| instrument_id | Stable provider/venue-qualified identifier |
| asset_class | equity, fx, crypto, commodity, other |
| venue | Exchange, broker or data venue |
| timestamp | Timezone-aware bar timestamp |
| timeframe | e.g. 1d or 1h |
| open/high/low/close | Finite decimal prices |
| volume | Non-negative quantity where supplied |
| volume_unit | shares, BTC, lots, ticks, not_available |
| currency | Quote or documented reporting currency |
| volume_type | traded, tick, not_available |
| source | Provider and/or immutable source identifier |
| adjustment | unadjusted or split_adjusted, etc. |

## Invariants
- low <= min(open, close)
- high >= max(open, close)
- high >= low
- volume >= 0 and finite
- No duplicate instrument/venue/timeframe/timestamp key.
- FX tick volume is never represented as centralized traded volume.
- Equity corporate-action adjustment policy is retained.

Daily date-only provider labels at 00:00 UTC are date labels, not precise bar-close instants. Calendar-aware gap detection is deferred.
