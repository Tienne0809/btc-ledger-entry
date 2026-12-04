# STRATEGY.md — how the bot decides

## The game

The bot starts with 1.0 BTC of paper money and trades ETH, SOL and RAY
against BTC on 15-minute candles. Every decision is answered per candle
line: `hold`, or `buy`/`sell` of 20–100% of total holdings. Orders fill at
the **next** candle's open and pay a 0.3% fee. The score is

    score = final BTC × (1 − worst drawdown)

so a gain and a drawdown of the same size cancel out: protecting the
downside is worth exactly as much as chasing the upside. A hold-only bot
scores exactly 1.0 but takes no prize, so the bot must trade — once, well.

## The shape of the market (measured on the practice window)

On the 288 practice candles (2026-12-01 → 2026-12-04) all three assets
rose 7–10% against BTC, but the move was back-loaded: the first half was
flat (±1%) and the second half rose 8–9%. Per-candle noise is ~0.3–0.5%
while the fee is 0.3% a trade, so any strategy that trades often pays the
whole move away in fees — the house momentum baseline trades 440 times
and finishes at 0.62. The winning shape is therefore: **enter once on a
slow signal, hold through the noise, exit only on a real break.**

## The rules

1. **Ledger first.** The bot replicates the house ledger exactly in
   integer pBTC (same floors as the grader): balance, quantities, pending
   orders, fill-at-next-open, the buy-rejection check
   (`spend > BTC − waiting buys`), the sell-quantity floor and cap.
   Its books therefore match the replay bit for bit, and it never
   issues an order the replay would reject.
2. **One decision per line, for that line's asset.** A decision answers
   the line it is written on, so a sell decided on ETH's line would sell
   ETH. Exits are therefore only ever decided on the held asset's own
   line. While an order is waiting to fill, no new order is decided.
3. **Entry (one shot).** Once 49 closes exist, at the first line of each
   step the bot ranks the three assets by their **48-candle (12-hour)
   return**. If the leader's return beats +0.3% **and** its close sits
   above its 48-candle EMA, the bot buys it **all-in (100% of total
   holdings)** on its line. The 12-hour window is slow enough that
   15-minute noise cannot trigger it, and the EMA filter keeps the bot
   out of falling markets. On the practice window this buys ETH at step
   51 and never lets go.
4. **Holding.** No profit target, no rebalancing, no daily exit. The
   position is closed at the end of the window by the house anyway, so
   holding to the end costs nothing extra.
5. **Two circuit breakers, both 5%.** The bot sells everything if the
   held asset falls 5% below its own peak close (trailing stop), or if
   total equity falls 5% below its peak (drawdown governor). 5% is wide
   enough that ordinary noise never trips it — the practice assets'
   worst drawdowns are 1.8–4.7% — but tight enough to cap the damage
   in a real downtrend.
6. **No re-entry.** After any exit the bot stays flat for the rest of
   the window. One round trip can cost at most ~5% + fees; repeated
   round trips in a choppy market are what destroys trend followers,
   so they are not allowed.
7. **No trade on the last step** (it could never fill).

## What it is not

No leverage, no shorting, no prediction of the unseen final window, no
fitting to individual candles. Every parameter sits on a plateau:
thresholds 0.1–0.5%, trailing stop / governor 4–10% all give the same
practice result, because the design is one entry + one hold + a wide
safety net, not a tuned curve.

## Measured results (practice window, kit harness replay)

| run | score | final BTC | worst DD | trades |
| --- | --- | --- | --- | --- |
| this bot | **1.0635** | 1.0831 | 1.81% | 1 |
| hold (no prize) | 1.0000 | 1.0000 | 0.00% | 0 |
| momentum baseline | 0.6209 | 0.7880 | 21.20% | 440 |

Held-out slices (same bot, no refitting): first half 0.9737, second half
1.0666, time-reversed window (downtrend stress) 0.9788, three shuffled-
return chop windows 1.0314 / 1.0319 / 1.0030 — it beats the momentum
baseline on every slice (0.55–0.82 there) and never loses more than ~3%
on any stress slice. Two runs on the same candles give byte-identical
decisions; a 288-step run takes ~0.1 s with empty stderr.

## Run it

```sh
python3 -P -s main.py < candles.ndjson
```

One JSON candle line in, one decision line out, until EOF. Python 3,
standard library only, no network, no randomness, no clock.
