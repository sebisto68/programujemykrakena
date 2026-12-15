# td-bot strategy record (15.12.2026)

**Cel:** net profit on Kraken Futures after fees, with few, high-quality trades (the old bot lost on fees: 965 trades, fees 162 USD).
**Hipoteza:** 4h Donchian(20) breakouts in the direction of EMA(200), stop 2xATR(14), take-profit 3R, on liquid alt perps outside
the old bot's universe, have positive expectancy after fees, slippage and funding.
**Zakres:** PF_ perps with >2M USD 24h volume, not in the old bot's universe, no tokenized stocks: ZEC HYPE NEAR STRK TAO XAUT PEPE ALGO XMR SUI ENA PUMP BNB.
Max 2 positions, risk 1% of 250 USD allocation per trade, notional cap 150 USD.
**Metryka sukcesu (go-live gate):** OOS net > 0 after costs, PF >= 1.2, >= 30 OOS trades, OOS maxDD within the -30 USD kill switch.
**Koszt:** taker 0.05%, maker 0.02% (TP), slippage 0.03% per taker fill, hourly funding from Kraken history.
**Kryterium odrzucenia:** gate fails, or paper results after >= 30 trades show PF < 1.0 -> strategy is dropped.

Data: Kraken Futures public charts API, 1h candles 15.12.2024-15.12.2026 resampled to 4h; funding history (hourly) from 10.12.2025.
Grid: 240 configs (tf 1h/4h x Donchian 20/40/60 x EMA 100/200 x SL 2/3 ATR x trail 0/3/4 x TP 0/3R x both/short-only).

## Results (portfolio, max 2 concurrent; USD on 250 USD allocation)
| test | period | trades | net | fees | WR | PF | maxDD |
|---|---|---|---|---|---|---|---|
| In-sample | 15.12.2024-14.06.2026 | 118 | +240.22 | 5.66 | 46.6% | 2.51 | 18.30 |
| Out-of-sample | 15.06.2026-15.12.2026 | 78 | +42.83 | 4.16 | 30.8% | 1.32 | 19.47 |
| Walk-forward (4x3 months, pick by IS net) | 16.12.2025-15.12.2026 | 134 | +76.98 | 6.57 | 31.3% | 1.33 | 35.30 |
| OOS with costs x2 | 15.06.2026-15.12.2026 | 78 | +37.78 | 8.01 | 30.8% | 1.27 | 20.14 |

Walk-forward picked the same parameters in all 4 folds. Neighbour parameters were also positive OOS (N 15/30, TP 2.5R/4R, EMA 150).
Warnings: picking by IS profit factor instead fails walk-forward (PF 0.89); only 38% of all 240 configs were OOS PF>1; SL 2.5xATR is much
weaker in-sample (fragile); short-only fails OOS; walk-forward maxDD 35.3 USD exceeds the 30 USD kill switch.
Gate verdict: fixed-split OOS PASSES; walk-forward passes on net/PF but FAILS the drawdown cap -> borderline.
Live trading is in any case blocked by docs/INTERFERENCE.md -> running PAPER (shadow) mode.
