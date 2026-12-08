# Deferred ideas

Removed from the plan in the 2026-12-07 pivot (see `design/pivot.md`). Kept here, briefly, so they can be picked up later. None of this is scheduled.

## Barometer: liquidity and volatility forecasts

- **Target:** P(displayed depth halves within 1 minute), later volatility jumps. Open question: depth on the bid, the ask, their sum, or the smaller side.
- **Models:** time-of-day baseline, then logistic regression, then XGBoost.
- **Scoring:** reliability curve, Brier skill against the time-of-day baseline, decision value. Purged, embargoed walk-forward splits. Accuracy alone is not acceptable for rare events.
- **Data need:** at least 20 held-out days per name, so about 23+ days for 6 names in total.
- **Rule:** a signal or model stays only if it beats the baseline on held-out days. Re-test monthly.
- **Wording:** advisories forecast risk, not direction ("liquidity may thin", never "the price will rise").

## Alternative data (would feed Barometer)

Each source enters only through a walk-forward add/remove test. Start a recorder early for live-only sources, since a signal cannot be tested on data that was never saved.

| Priority | Source | Note |
| --- | --- | --- |
| Core 1 | Scheduled macro releases (FRED release dates) | Free API key. Known times, testable |
| Core 2 | Earnings calendars | Free sources unchecked |
| Core 3 | News volume and tone (GDELT) | 15-minute updates, too slow for second-level use |
| Optional | Options-implied volatility | Free feed delayed 15 minutes, indicative only |
| Optional | Polymarket event probabilities | Public API. Few events have markets, limited history |
| Dropped | Bluesky social posts, AIS shipping | Weak finance signal / daily data too coarse |

The current plan keeps only a static, timestamped event calendar as an agent tool.

## Market impact and pre-trade cost estimate

- **Square-root model:** expected impact (bps) = `-1e4 * Y * sigma_d * sqrt(Q / ADV)`. `sigma_d` and `ADV` come from prior days only, and `Y` comes from published studies, reported across a range.
- **Uses:** a pre-trade cost estimate (half spread + impact, with a range), temporary impact in the fill simulator, and the expected cost behind a "costing too much" z-score.
- **Caveat:** if the simulator uses the same model, checking the estimate against simulated fills is circular. Never claim estimate accuracy from it.

## Drydock: paired-replay experiments

- "What if we had sped up the remaining shares?", replayed on the same orders and the same tape.
- Report the mean difference with a 95% interval, bootstrapping over days (orders on the same day share drift, so never treat them as independent).
- Tests: identity, planted effect, null day, look-ahead. Then three stress scenarios.
- Needs the impact model above to be meaningful.

## Order Watch in-flight checks

The four checks, all in code, run every minute on a replay clock:

1. **Falling behind plan:** fill rate vs. plan.
2. **Costing too much:** expected-vs-realised cost z-score, which needs the impact model.
3. **Getting picked off:** adverse markouts on passive fills, which needs a queue-position rule for passive fills.
4. **Heads-up:** a scheduled event or news spike with elevated risk.

Scored on planted-problem catch rate, false alarms and minutes of warning. The current plan keeps a lighter in-flight monitor as optional.

## Real market data

- **Sources:** Nasdaq ITCH samples, Databento free credit, IEX downloads. Check licence terms, and never commit vendor data.
- **Original plan:** about 6 liquid Nasdaq names, 3 replay days (scheduled-release, calm, volatile) plus 20+ further days.
- **Caveat:** the tape is Nasdaq-only, so its mid is a proxy for the national best price.
- **Done-when used:** a data-quality report exists and three hand-computed orders match the code.
