# Model notes: NIFTY / SENSEX intraday options screener

## Test set-up

- **Recent test:** the last 60 sessions of real 5-minute bars for NIFTY and SENSEX (Yahoo Finance), from 15 Sep to 11 Dec 2026. Sessions before 13 Nov tune the rules; later sessions are the hold-out.
- **Long test:** NIFTY 5-minute bars from 2010 to Feb 2023, 3,216 sessions. They are built from a public 1-minute archive and checked minute by minute against NIFTY's official daily high and low. Other indices and stray prints in the archive are removed. The first 60% of sessions (to late 2017) tune the rules; 2018–2023 is the hold-out.
- **Premiums:** modelled with Black-Scholes, using India VIX as the implied volatility (5-minute VIX for the recent test, the previous day's close for the long test). Strike is ATM, on the nearest weekly expiry. Expiry weekday follows the calendar of the time.
- **Costs per lot:** ₹20 brokerage per order, STT 0.15% of the sell premium, exchange and SEBI fees, stamp duty, 18% GST, and 0.5% slippage each side.
- **Results:** absolute, per call: made money, average return on premium, Win : loss, profit factor (PF), net ₹ per lot, and the average without the best 1% of trades.

### What "satisfactory" means (set before choosing the model)

1. Profit factor of at least 1.3 on the long hold-out and on the recent test, after costs.
2. Positive average return in at least 70% of years in the long test.
3. Profitable on both NIFTY and SENSEX in the recent test.
4. Holds up when entry is one bar late and when slippage is doubled.

## Research log (11 Dec 2026)

| Round | What was tried | Finding |
|---|---|---|
| 1 | Model 1.0: five setups (opening-range breakout, previous-day high/low break, 9/21 EMA cross, trend pullback, VWAP reversion); 1 ATR stop, 2R target | About break-even on the recent test (PF 0.94). Long test: PF 0.90, profitable in 3 of 14 years. Only the trend pullback had an edge; the reversion setup lost money in every test. |
| 2 | Wider stops, no fixed target, trailing stop | Letting winners run on a trailing stop raised PF to 1.5–2.0 on both tests. A fixed target cut off the big winners that pay for an option buyer's many small losses. |
| — | Data check | The first long history mixed in Bank Nifty and stray prints, which made one result look excellent. It was rebuilt using only minutes inside NIFTY's official daily range. On the clean data, the round-2 model fell to PF 1.02. |
| 3 | Stop, trail, score and time variations on clean data | Results were flat: PF 0.9–1.13 over 13 years. A 3-ATR trail was best (PF 1.13). The edge only showed in 2014–2016 and 2018 onwards. |
| 4 | Volatility filter: take pullback calls only when today's realised volatility is at least 0.8× the implied volatility (VIX). Afternoon-trend setup at 14:15. | Both worked on tuning and hold-out. Pullback + filter: PF 1.26, average positive in 12 of 14 years. Afternoon trend: PF 1.39 and the broadest edge (still positive without its best 1% of trades). |
| 5–6 | Combining the two (filter on pullbacks only), stop and trail variants | **Chosen: combo_a.** Long test PF 1.30 (tuning 1.26, hold-out 1.33), average positive in 13 of 14 years. Recent test PF 2.01. |
| 7 | Stress tests on combo_a | Entry one bar late: no change (PF 1.30 long / 1.98 recent). Slippage 1% each side: PF 1.19 / 1.83. Brokerage ₹40 per order: PF 1.17 / 1.90. VIX × 1.15: PF 1.38 / 1.59. |

## Model 2.0 (current)

- **Setups:**
  - **Trend pullback.** Supertrend, the EMAs and VWAP agree; price touches the 21 EMA or VWAP in the last 3 bars, then closes beyond the previous bar. Needs a trend score of at least 40, and realised volatility at least 0.8 × VIX.
  - **Afternoon trend.** At 14:15 IST, the day's move since the open is at least half the one-day move implied by VIX, with price on the same side of VWAP.
- **Exit:**
  - Stop at 1.5 ATR on the index, with no fixed target.
  - Once the index is 1R in profit, the stop moves to the entry, then trails 3 ATR behind the best price.
  - There is also a 35% premium stop, and every trade is out by 15:15 IST.
- **Filters:**
  - Entries only from 09:30 to 14:30 IST, and none after 13:30 on expiry day.
  - At most 3 calls per index per day, with 6 bars of cooldown after a trade.

| Test | Calls | Made money | Avg return | Win : loss | PF | Net / lot |
|---|---|---|---|---|---|---|
| Recent, all (60 sessions) | 136 | 30% | +12.5% | 4.66 | 2.01 | ₹97,984 |
| Recent, hold-out | 44 | 27% | +24.6% | 5.72 | 2.14 | ₹39,728 |
| Recent, NIFTY | 69 | 29% | +10.6% | 4.34 | 1.77 | ₹40,691 |
| Recent, SENSEX | 67 | 31% | +14.4% | 5.03 | 2.30 | ₹57,293 |
| Long 2010–23, NIFTY | 2,114 | 27% | +5.2% | 3.55 | 1.30 | n/a* |

\* ₹ totals over 2010–23 are not comparable, because NIFTY was at about 5,000 then, against about 26,000 now. Use the percentages.

**Criteria:** 1 met (hold-out PF 1.33 long, 2.14 recent; the long tuning period was 1.26). 2 met (13 of 14 years). 3 met. 4 met.

**Caveats:**
- About 3 calls in 4 lose a little. The profit comes from a minority of large winners. Without the best 1% of trades, the long-test average is −0.9%, and the recent average is still +8.5%.
- The recent 60 sessions were unusually good for trend trading. Expect something nearer the long test, PF about 1.3.
- Premiums are modelled. The live journal records real NSE option-chain prices for NIFTY calls. Judge the model on those after about 100 live calls.

## Bank Nifty and FinNifty (round 8, 11 Dec 2026): watch only

Both were added with monthly expiry (last Tuesday; last Thursday before Sept 2025). Their option prices were modelled from India VIX, scaled by each index's 20-day volatility relative to NIFTY. Long histories were built and checked the same way as for NIFTY: Bank Nifty 2010–2023 (3,163 sessions); FinNifty only 2021–2023 (504 sessions).

| Index | Last 60 sessions PF | Long test PF (tuning / hold-out) | Years with positive average |
|---|---|---|---|
| Bank Nifty | 1.69 | 0.95 (0.97 / 0.93) | 8 of 14 |
| FinNifty | 0.98 | 0.92 (0.99 / 0.75) | 0 of 3 |

Five changes suited to monthly options were tried: volatility filter at 1.0 and 1.2, wider stop and trail, pullback only, and a stronger afternoon move. None gave a long-test PF above 1.02 on Bank Nifty. On FinNifty, the 1.0 volatility filter reached PF 1.13, but its hold-out average return was still negative.

The likely reason: a monthly option has much more time value and less gamma than a weekly one, so a typical intraday move earns a much smaller percentage on the premium, and costs take a bigger share. Both indices are set to `calls: false`: the dashboard shows their chart, score and option chain, but makes no calls. The daily backtest keeps tracking them.

## Real option prices, 2021–2026 (14 Dec 2026): model 2.0 fails

The history was extended to July 2026 from the Hugging Face dataset thetrademarkk/india-index-options-1m (licence CC BY-NC 4.0). It has 1-minute index prices for NIFTY, Bank Nifty and SENSEX, every minute checked against the official daily range, plus traded option prices per expiry. Each backtest call from May 2021 was re-priced with the option's own 1-minute trades. Entry and exit times come from the model; the premium stop and the best and worst points while held come from the option's own prices.

| Index | Calls priced | Real prices: made money / avg / PF | Same calls, modelled prices: avg / PF |
|---|---|---|---|
| NIFTY | 1,049 | 27% / −1.8% / **0.86** | +3.6% / 1.24 |
| SENSEX | 610 | 27% / +0.8% / **0.93** | +8.2% / 1.31 |
| Bank Nifty | 408 | 24% / −1.4% / **0.89** | −0.5% / 1.02 |

- **Real premiums cost more than the model assumed.** The median entry premium was 11% above the model for NIFTY and 18% above for SENSEX: weekly ATM options trade at a higher implied volatility than India VIX.
- **Winners are smaller with real prices.** Win : loss fell from 3.8 to 2.3 for NIFTY.
- **By year (NIFTY, real prices):** 2021 PF 1.20, 2022 0.75, 2023 0.68, 2024 1.03, 2025 0.92, 2026 0.57.
- Index-wise tuning can't fix a gap this size. The modelled backtest was optimistic for every index.

Live calls carry a "paper-trade only" warning (`model_warning` in settings.yaml) until a model passes on real prices.

**Next:** rebuild and tune on real option prices directly (tuning 2021–2024, hold-out 2025–2026). Real premiums sitting above VIX-fair value also suggests testing hedged option selling (credit spreads) on quiet days.

## Model 3.0 (14 Dec 2026): expiry-day option selling, built on real prices

**Method:**
- A 5-minute panel of real option prices (near the money, nearest expiry) was built from the 1-minute dataset: NIFTY May 2021 – Jul 2026, SENSEX Aug 2023 – Jul 2026. It is stored as release asset `data-options-v1`. The engine is `scanner/realbt.py`, run with `tools/model3_backtest.py`.
- **Costs:** every leg pays brokerage, STT, exchange and SEBI fees, stamp duty and GST, plus slippage of max(0.5%, ₹0.25) each way.
- **Capital:** maximum loss of the hedged structure plus 2% exposure margin on each short leg.
- **Selection:** choices were made on NIFTY 2021–23 and SENSEX, and NIFTY 2024–26 was held out.
- **Rejected:**
  - Option buying with model-2 signals and premium-based exits: best PF about 1.1 on both sets, not robust.
  - Straddles sold on non-expiry days: they lost at every entry time.
  - Implied-vs-realised and VIX/gap filters: no consistent help.
  - Picking the single best entry time: 10:30 had PF 2.21 on 2021–23 but 0.74 on 2024–26. Over-fitting.

**Rules:** on expiry day only.
- Iron fly at 09:20 and 10:15: ATM short, hedges 10 strikes away, +50% stop on each short leg.
- Credit spread at 13:00 when the score is beyond ±40: short 1 strike out of the money, wing 4 strikes; stop at 2× credit, target at 20% of credit.
- Everything out by 15:15.

| NIFTY + SENSEX (2 fly lots + 1 spread lot each; capital ≈ ₹3.84 lakh) | PF | Net | Max drawdown |
|---|---|---|---|
| Develop 2021–23 | 1.66 | | |
| Test 2024–26 | **1.53** | ₹2,17,895 | −₹30,451 (8% of capital) |
| Test with slippage 1% / ₹0.5 | 1.32 | ₹1,43,484 | |

| Year | Net on capital |
|---|---|
| 2021 | +7% |
| 2022 | +18% |
| 2023 | +1% |
| 2024 | +32% |
| 2025 | +20% |
| 2026 to July | +5% |

- **Per index, test period:** NIFTY PF 1.70; SENSEX PF 1.37 (2026 to July slightly negative).
- **Live:** `scanner/model3.py` opens and manages positions on expiry days. NIFTY is priced with the live NSE chain; SENSEX is sent as a plan only (no BSE chain from GitHub). Every scan saves NIFTY option prices to `data/chain_snapshots/`, so the real-price history keeps growing. Model-2 buying calls are off (`calls: false`).

## Option buying, re-tested on real prices (14 Dec 2026): no edge found

**Setups tested** (`scanner/buysignals.py`): 15- and 30-minute opening-range breakout, expiry-day afternoon breakout ("gamma blast"), gap-and-go, squeeze breakout, VWAP trend, previous-day high/low break, and afternoon trend. Each was tried as a plain buy (ATM, 1 in the money or 1 out of the money; premium stop 25–40%; trailing after +30/60/100%) and as a debit spread (bull call or bear put). Each was tried on all days, expiry day only, and non-expiry days only. That is 1,152 settings, chosen on NIFTY 2021–23 + SENSEX.

**Survivors:** settings profitable on both selection sets came from four setups: 15- and 30-minute ORB on expiry day (buying 1 in the money), gap-and-go on non-expiry days, and afternoon trend on expiry day. A debit-spread version of the 15-minute ORB also passed.

**Hold-out (NIFTY 2024–26):** all of them lost. The PFs were:
- ORB-15 expiry-day buy: 0.80 and 0.67
- ORB-30: 0.68 and 0.60
- Gap-and-go: 0.68 and 0.63
- Afternoon trend: 0.61
- ORB-15 debit spread: 0.79

**Regime filter** (buy only after a day whose realised range beat the VIX-implied range): 720 settings, none above PF 1.1 on both selection sets.

**Conclusion:** intraday option buying on NIFTY/SENSEX weekly options has no lasting edge after real prices and costs in 2021–26. The weekly premium is priced above the moves buyers capture. Not put live.

## Open items

- Check live results after about 100 calls (roughly 6–8 weeks). Compare the live premium against the modelled premium.
- Option-chain bias: once there are enough live calls, compare calls where the chain agreed with calls where it did not.
- The BSE option chain is unreachable from GitHub's servers, so SENSEX premiums are model estimates.

## Machine learning (meta-labelling, walk-forward), 14 Dec 2026

Tools: `scanner/mlfeatures.py` (about 30 features at a bar: returns, VWAP gap, trend score, RSI, realized vs implied vol,
implied move, straddle change, skew, near-strike PCR, OI and volume bias, option momentum, DTE, VIX) and `tools/ml_research.py`.

**Option buying.** 81,000 candidate buys (every 15 min, 09:30–14:30, CE/PE, NIFTY + SENSEX), each priced on real option prices
after all costs. Gradient-boosted trees were retrained each quarter on earlier data only (one-week gap). Thresholds were set on Jul 2022–Dec 2023
predictions and tested on 2024–26 data that the models never saw.
- Ranking skill is weak: Spearman 0.05–0.13 between predicted and actual return.
- ATM, 30–60 min holds: every test PF 0.74–1.05. Fails.
- ITM-1/ITM-2 strikes, held to the close: single runs reached a test PF of 1.26–1.61, but changing only the random seed or
  tree settings moved the test PF between 0.74 and 1.61. A 4-model ensemble gave a test PF of 0.97–1.12; the thresholds that were best
  on development (PF 1.72–2.51) were losses on test. With slippage at 1% the PF is 0.90–1.04. **Not a real edge, so not deployed.**

**Model 3 day filter.** The same method was used to skip the trades the model rated worst. Test PF fell from 1.35 to 1.29 / 1.23 / 1.20 / 1.15
(skipping 10/20/30/40%). The filter removes good trades as often as bad ones. **Not deployed; Model 3 stays as is.**

## Option buying, round 2: algo-platform methods, 19 Dec 2026 (`tools/buy_research2.py`)

Rules: intraday only, real option prices, all costs + 0.5% slippage per side. Chosen on data before 2024 (NIFTY 2021-05→2023 +
SENSEX 2023); tested on 2024–26 (both indices). A setting had to pass the pre-2024 screen: PF ≥ 1.2, n ≥ 60, every year positive,
NIFTY PF ≥ 1.1.

| Family | Settings | Pass pre-2024 | 2024–26 PF of those that passed |
|---|---|---|---|
| Premium momentum (AlgoTest style) | 1,440 × 3 day views | 501 | median 1.06; **expiry-day 09:20 cluster 1.3–1.7** |
| Long straddle with leg stops | 112 × 3 | 4 | 0.80–1.24 |
| Straddle-chart breakout | 288 × 3 | 16 | median 0.95 |
| OI build-up / short covering | 432 × 3 | 0 | — |
| Gamma scalping (4 straddle lots + futures hedge) | 45 × 3 | 0 | — (loses before costs: implied > realised) |

**Candidate: expiry-day premium momentum.** At 09:20 note the ATM CE and PE prices. Buy the first leg to rise 10–20%
above its price (a buy-stop order) and cancel the other. Stop 15–25%; no trail; out at 15:15.
- Centre setting (x 15%, stop 20%, ATM): DEV PF 2.12 (n 156); TEST PF 1.46 (n 250, ₹1.10 lakh at 1 lot, drawdown −₹31.6k).
  - Every test year is positive; NIFTY 1.30, SENSEX 1.62.
  - With extra slippage of +1% / +2% per side: PF 1.32 / 1.21.
- Neighbouring settings at 09:20 all have a TEST PF of 1.22–1.73. With a 09:30–09:45 reference it is weaker (0.86–1.40); with 10:00 it fails.
- Weak points:
  - Win rate 15% (average win ₹7.9k, average loss ₹1.0k). Without the top 2% of trades the PF is 0.98, so the edge is a few big trend days.
  - The longest losing streak is 26 trades.
  - Pessimistic fills (any dip below the stop inside the entry bar counts as stopped) give a TEST PF of 1.25 (NIFTY 1.01). This needs checking on 1-minute data.
  - It is not a hedge for Model 3: correlation −0.03 to 0.26, and it does not offset Model 3's worst days. Adding it to Model 3 raises profit but also the drawdown (−30k → −41k at 1 lot).
- Status: not live. Next steps: verify on 1-minute data, then a paper signal.

### 1-minute check of expiry-day premium momentum, 19 Dec 2026 (`tools/mom_1min.py`, workflow verify-1min.yml)
The test was re-run minute by minute on the 1-minute source data (NIFTY 260 and SENSEX 144 expiry days), using the same split.
The 5-minute ambiguity about entry fills is resolved.
- **Chosen setting: x 10%, stop 20%, ATM, first leg only, no re-entry.** It is the best on DEV among the fill-robust settings.
  - DEV PF 2.06 (n 156). TEST PF 1.66 with normal fills and 1.65 with pessimistic fills (n 247, ₹1.44 lakh at 1 lot).
  - Max drawdown −₹29.4k; worst trade −₹2.4k.
  - Every test year is positive (2024 +43k, 2025 +56k, 2026 H1 +45k); NIFTY 1.42, SENSEX 1.88.
  - Extra slippage of +1% / +2% per side gives PF 1.50 / 1.38.
- Sensitivity:
  - A 15% stop is fragile to fills (x 20–30% with a 15% stop: pessimistic PF 0.72–0.94).
  - A 20–25% stop is robust (pessimistic ≈ base).
  - Re-entry adds trades but weakens NIFTY.
- Profile:
  - Win rate 15%: average win ₹10.1k, average loss ₹1.0k.
  - Without the top 2% of trades PF 1.21; without the top 5% PF 0.68. The edge is a handful of strong trend expiries.
  - Longest losing streak 26 trades; 41% of months are negative.
  - Median entry is 09:21.

### All models re-tested with 1-minute trade management, 19 Dec 2026 (`tools/research_1min.py`, `tools/build_option_panel_1m.py`)
- **Method:** signals stay on 5-minute bars; entries, stops, targets, trails and exits use 1-minute real option prices. Minutes with no trade have no high or low, and only the close is carried forward.
- **Data check:** 1-minute closes match the 5-minute panel exactly. Same split: settings chosen before 2024, tested on 2024–26.
- **Model 3.0 (selling): confirmed.** 2024–26 PF 1.51 at 1-minute vs 1.53 at 5-minute (net ₹2.10 vs ₹2.18 lakh, drawdown −₹29.7k vs −₹30.5k); 2021–23 PF 1.65 vs 1.66. Every part stays profitable.
- **Round-1 buying (ORB, gap-and-go, squeeze, VWAP trend, previous-day high/low break, afternoon trend, debit spreads):** unchanged. The same 6 settings pass before 2024, with a 2024–26 median PF of 0.70.
- **Long straddle with leg stops:** unchanged. Best: expiry day, 09:20, 20% leg stop, no trail → TEST 1.23 (2025 only +₹6.6k).
- **Straddle-chart breakout:** unchanged (TEST median 1.03; 2025 negative).
- **OI build-up:** unchanged (none pass).
- **Conclusion:** price resolution was not what decided the earlier verdicts. The only buying edge is the 09:20 expiry-day move, which shows up in three related families. Premium momentum (x 10%, stop 20%) captures it best: TEST PF 1.66 at 1-minute.

## Option buying, round 3: Power of Stocks + professional/academic models, 20 Dec 2026 (`tools/buy_research3.py`)
- **Setup:** same split (chosen before 2024, tested 2024–26), real prices, all costs. Premium-managed trades use 1-minute management. Index-managed trades follow the model's own index stop/target. Full output: research/buy_research3.txt.

| Model | Pass pre-2024 | 2024–26 of those passing | Verdict |
|---|---|---|---|
| Pani 5 EMA, sell side (5-min, buy PE) | 1 / 96 | PF 0.96 | Fails |
| Pani 5 EMA, buy side (15-min, buy CE) | 0 / 96 | — | Fails |
| Pani 5 EMA, both sides together | 0 / 96 | — | Fails |
| Pani Initial Balance (first hour) breakout | 4 / 48 | PF 0.91–0.97 | Fails |
| Pani expiry-day "zero to hero" (after 12:30, cheap OTM, straddle filter) | 0 / 80 | — | Fails |
| Intraday momentum (Gao-Han-Li-Zhou; 09:45 return → buy 15:00, out 15:25) | 5 / 54 | best 1.35, but ₹15k in 2.5 years; 2024 negative; SENSEX weak | Not robust |
| NR4/NR7 + 15-min ORB (Crabel) | 0 / 32 | — | Fails |
| Dealer gamma (GEX) filter on premium momentum / ORB | 22 / 160 | median 0.90; best 1.28 (the "long gamma" expiry subset; NIFTY < 1; 2025 negative) | Not robust; adds nothing to B1 |
| Implied-move exceedance | 5 / 144 | 0.57–0.70 | Fails |
| Option volume surge (call vs put volume) | 0 / 144 | — | Fails |
| HAR-RV forecast vs implied → long straddle | 7 / 48 | best 1.44 (expiry, 09:20, 20% leg stop), but SENSEX 0.45 and 2025 negative | Not robust |
| Daily trend + VWAP pullback | 2 / 16 | 0.76–0.91 | Fails |

**Conclusion:** the settings that look partly good are almost all on expiry day near 09:20, the same effect B1 captures. None of them beats B1 (TEST PF 1.66, fill-robust, both indices and every test year positive). B1 stays the only buying model, as a paper signal.

## Option buying, rounds 4 and 5: more algo-trading models, 24 Dec 2026
Tools: `buy_research4.py` (14 families + random-entry placebo), `buy_research5.py` (7 algo families + noise-area stress), `linreg_stress.py`. Same data, costs and split.
- **Placebo:** random entries pass the pre-2024 screen 0.9% of the time; one random seed even scored TEST PF 1.34. A TEST PF around 1.3 is therefore not evidence by itself. The 2024–26 test period has now been reused many times, so it is no longer truly unseen.
- **Fail:** 5-min ORB, Supertrend (index and premium chart), 9/21 EMA, premium VWAP cross, CPR, open=high/low, VWAP fade, gap fade, max pain, Bank Nifty confirmation, 1x2 backspread, Donchian/turtle, Kalman trend, pair z-score, lead-lag, volatility regime, 5-signal vote.
- **Long 1-OTM strangle, 09:20 expiry:** TEST 1.30, but 2025 −₹24k and drawdown −₹54k. Same 09:20 effect as B1.
- **Noise area (Zarattini-Aziz-Barbon), non-expiry:** TEST 1.25, but 1.15 when 1 minute late, 1.02 with 1% extra slippage per side, 0.62 without the top 5% of trades, t-stat 1.3. Too thin after costs.
- **Regression trend (75 bars, t>12), expiry:** TEST 1.68, but neighbouring settings range 0.82–1.68, most of the profit is SENSEX 2024 (SENSEX lost in 2025 and 2026), and random-side trades at the same times give a median PF of 1.25 (95th percentile 1.72). Not proven; correlation with B1 0.41.
- **Decision:** nothing new goes live. B1 stays the only buying signal (paper).

**Live start bug (fixed 24 Dec):** the Apps Script starter only fired at minutes :00–:04 and :30–:34, so the first scan each day was 09:35 IST. On 22 Dec B1 was missed and Model 3 skipped its 09:20 tranche. It now starts at 08:50 and repeats every 30 minutes.

**SENSEX feed lag (24 Dec 2026):** Yahoo's SENSEX bars arrive about 10 minutes late, so SENSEX Model 3 alerts come late with a strike from the older price. Alerts and the dashboard now state the delay, and an entry also fires on the next bar if the planned bar is skipped. The backtest assumes on-time entries, so live SENSEX results may differ.

**SENSEX bar bug (fixed 24 Dec 2026):** Yahoo's mid-bar live quote (e.g. 15:00:39) was stored as a flat 5-minute bar: about 71 fake bars a day on 16 and 21–24 Dec. It distorted live SENSEX indicators and the trend score. `data.on_grid` now drops them and the stored history was cleaned. NIFTY, Bank Nifty and FinNifty were not affected; the backtests use a different data source.

**Upstox feed (24 Dec 2026):** `scanner/upstox.py` supplies the SENSEX option chain and live 5-minute bars when the secret UPSTOX_ANALYTICS_TOKEN is set (read-only, one-year token). `session.yml` must pass the secret to the scan step; that edit must be committed from the user account, not by Claude. Test: workflow "Upstox test".

## Option buying, round 6: "Unicorn" setups, 28 Dec 2026 (`tools/buy_research6.py`)
- **ICT Unicorn** (sweep → structure break → breaker + fair value gap overlap → buy the retest; 5 and 15-minute bars; index or premium stops): 672 settings, 17 of 2,016 views pass before 2024 (0.8%, the same as random entries). All-days 2024–26 median PF 0.85. The best on 2021–23 (PF 2.30, expiry, swing 3, with trend) gave 0.98 on 2024–26: NIFTY 1.64, SENSEX 0.26. **Fails.** Look-ahead check: 35 signals rebuilt with later bars hidden, none changed.
- **Amrit Sall proxy** (RBI, Budget, election counting; trade the reaction, exit if the move is fully given back): 37 NIFTY events. Entering 5/15/30 min after: PF 0.19 / 0.52 / 0.62. Waiting 30 min for a ≥0.3% move: PF 11 but only 5 trades, so no conclusion. The 4 Jun 2024 election-count day is missing from the data. His real method is discretionary and trades futures, so this does not judge him.
