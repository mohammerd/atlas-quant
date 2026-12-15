# Supervised forward equity observation

## Purpose and boundary

The \`atlas research observe-equity\` command captures a supervised, read-only stream of daily equity data and records the output of a long-only strategy as a shadow observation.

It is not a broker integration, an order simulator or a live trading agent. It creates no order, fill, cash balance, portfolio position or paper-ledger entry. It does not evaluate the Shariah policy or risk gate. A recorded target weight is an observation of strategy code, not an order, signal recommendation or authorization to transact.

The observer is deliberately equity-only and daily-only. It uses the existing Alpha Vantage daily equity adapter, which returns raw/unadjusted OHLCV. The observer preserves that adjustment label and does not claim corporate-action coverage or data rights are verified.

## Requirements

- Install the optional research/data dependencies using the repository's V1 release checklist.
- Obtain an Alpha Vantage API key and review the provider's current request limits, regional availability, terms and data entitlements for your account.
- Use only an instrument and dataset that you are entitled to retrieve, store and analyse.
- Set the key in the environment. Do not pass it as a command-line argument or put it in a committed file.

\`\`\`bash
export ALPHAVANTAGE_API_KEY="your-key"
\`\`\`

The observer reads \`ALPHAVANTAGE_API_KEY\` from the process environment. It never writes the key or raw provider exception text into the observation log.

## Start a supervised session

Daily bars do not normally change every few seconds. A full trading-day interval is the sensible default for a daily series:

\`\`\`bash
atlas research observe-equity \\
  --symbol YOUR_EQUITY_TICKER \\
  --currency USD \\
  --polls 3 \\
  --interval-seconds 86400 \\
  --strategy moving-average \\
  --fast-window 20 \\
  --slow-window 50
\`\`\`

The command remains in the foreground and sleeps between provider snapshots. It is not a background service. The interval must be between 300 seconds and 604800 seconds; no more than 100 polls are accepted. Respect the limits of the data provider account. Weekends, exchange holidays, provider delays and API quota limits may mean that a poll returns no new bar.

Use a unique \`--session-id\` to choose a stable record name. Otherwise Atlas generates one. Records are written under \`.atlas/observations/\` by default; override this with \`--output-dir\`.

## How observations are classified

1. **Baseline:** the first valid provider snapshot is hashed and recorded as the starting point. Baseline history is not counted as forward-observed data and does not produce strategy observations.
2. **Provisional bar:** the latest bar in a provider snapshot is considered unconfirmed. Atlas records it but does not evaluate the strategy against it.
3. **Forward-confirmed bar:** when a later daily bar appears in a subsequent snapshot, the previously latest bar is treated as superseded by a newer provider bar. Atlas evaluates the selected strategy using only the historical prefix ending at that bar, then records the target weight.
4. **Provider revisions and failures:** changed historical bars, provider errors and rejected/invalid snapshots are recorded as separate events. The observer does not silently overwrite earlier events.

For three daily polls, the first poll establishes the baseline, the second may introduce a provisional bar, and the third can confirm that bar after a later daily timestamp appears. The summary's \`forward_bars_confirmed\` count indicates how many new bars were confirmed within the supervised session. A value of zero means the session did not yet establish a forward observation.

## Verify the record

The JSONL record is append-only for the session and each event is linked to the previous event by a SHA-256 hash:

\`\`\`bash
atlas research verify-observation \\
  --input .atlas/observations/SESSION_ID.jsonl
\`\`\`

A valid chain detects accidental or ordinary edits to individual records and broken event order. It is not tamper-proof against an actor who can replace the file and recompute the complete chain. Keep the output local, protect access and use independent backups for evidence that must be retained.

The event record includes provider, instrument, bar, source adjustment label, event timestamp, baseline/snapshot hashes, strategy name and shadow target weights. It does not include API credentials. Provider rights remain \`unverified\`, and corporate-action review remains \`not_assessed\`.

## What this evidence does not prove

- It does not prove an instrument is Shariah-permissible or that a qualified adviser reviewed it.
- It does not evaluate the existing Shariah or risk gates and does not authorize paper or real orders.
- It does not prove market-data redistribution rights, provider authenticity, complete data or corporate-action adjustments.
- It does not measure profitability, establish a trading edge or simulate fills.
- It does not replace a supervised paper-ledger run where genuine, current instrument-specific review evidence is required.

A forward observer session is only one part of V1 operational validation. Any later paper-ledger run must separately use the approved, licensed and appropriately adjusted dataset, the current qualified review evidence and the existing fail-closed paper simulator. No test fixture or invented review record may be used for sign-off.
