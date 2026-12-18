# 005 fix/reconcile-allocator-leak: usunięcie wycieku slotów w AdaptiveUniverse przy zamknięciach po stronie giełdy

Gałąź: `fix/reconcile-allocator-and-leftovers` (od `fix/drawdown-trading-pnl` 8f74b6a). Status: **przygotowane i przetestowane, NIE wdrożone**.

| Pole | Opis |
|---|---|
| **Cel** | Przywrócić ciągłość otwierania pozycji w bocie v20 po zamknięciach po stronie giełdy (stop-loss / trailing SL), usuwając wyciek slotów i kapitału w `AdaptiveUniverseTrader.capital_allocator`, który od 17.12.2026 22:31 całkowicie zamroził nowe wejścia na ponad 19 godzin. |
| **Hipoteza** | Ścieżka `RECONCILE` w `Trader.manage()` usuwa zamkniętą przez giełdę pozycję z `self.open`, ale nie wywołuje `self.adaptive.record_trade_close(...)`. Po 3 takich zamknięciach (17.12: BTC 02:48, LTC 16:21, XRP 22:31) `capital_allocator.positions` trzyma 3 pozycje-widma ($545) i blokuje wszystkie kolejne sygnały komunikatem `Max positions reached (3)` logowanym wyłącznie na poziomie `DEBUG`. Zwolnienie slotu w `RECONCILE` + defensywna synchronizacja alokatora z `self.open` usunie zamrożenie. |
| **Zakres** | Tylko `LIVE/live_bot_v20.py`: (1) wywołanie `self.adaptive.record_trade_close()` w trzecim przebiegu `RECONCILE` w `manage()`, (2) defensywna synchronizacja `capital_allocator.positions` i `adaptive.current_positions` z `self.open` po `RECONCILE`, (3) dławione logowanie blokad alokatora (co 300 s, poziom `WARNING` przy rozbieżności z `len(self.open)`). Bez zmian: limity ryzyka (`MAX_OPEN_POSITIONS=3`, `MAX_DRAWDOWN_PCT=0.12`, `DAILY_LOSS_LIMIT_PCT=0.06`, cooldown 900 s), logika sygnałów, `CLOSE_ALL_ON_SHUTDOWN=false`, `session_pnl`. |
| **Metryka sukcesu** | (1) `pytest tests`: 100% przechodzi (w tym nowe testy regresyjne w `test_005_reconcile_allocator_leak.py`). (2) Replay 1m Kraken Futures (15–18.12.2026): zamiast zamrożenia po 3 zamknięciach SL (0 wejść 18.12) bot utrzymuje ciągłość otwierania pozycji każdego dnia (16–17 wejść/dobę w symulacji). (3) Na żywo po wdrożeniu: po każdym wpisie `RECONCILE: Position ... closed by exchange` pojawia się `💰 Deallocated`, a przy 0 otwartych pozycji `capital_allocator` nie blokuje wejść. |
| **Koszt** | ok. 35 linii w `LIVE/live_bot_v20.py` (+ testy i dokumentacja). Zero dodatkowych wywołań API giełdy, zero wpływu na czas pętli (~2,5 s). |
| **Kryterium odrzucenia** | Wycofujemy (przywrócenie backupu `8f74b6a`), jeśli: po wdrożeniu pojawią się wyjątki w `manage()` lub `_try_open_adaptive()`; bot przekroczy `MAX_OPEN_POSITIONS=3` na giełdzie; alokator zdealokuje nadal otwartą pozycję; lub po 30 kolejnych transakcjach na żywo PF spadnie poniżej 0,85 (osobna ocena samej jakości sygnału). |

## Dowody z logu na żywo (16–18.12.2026)
Od restartu 16.12 o 17:56:26 (`AdaptiveUniverseTrader initialized with 12 symbols`) dokładnie 3 pozycje zamknęły się po stronie giełdy (`RECONCILE`):
1. `BTC/USD:USD` ($189, otwarta 17.12 01:00:20) → `RECONCILE` 17.12 02:48:36 (+3,98 USD) — **brak `Deallocated`**.
2. `LTC/USD:USD` ($181, otwarta 17.12 15:54:11) → `RECONCILE` 17.12 16:21:35 (−0,44 USD) — **brak `Deallocated`**.
3. `XRP/USD:USD` ($175, otwarta 17.12 16:31:49; log linii 8782 potwierdza `Notional: $545` = 189 + 181 + 175 mimo tylko 1 otwartej pozycji) → `RECONCILE` 17.12 22:31:22 (+1,29 USD) — **brak `Deallocated`**.

Po 17.12 22:31:22 `capital_allocator.positions` liczył 3/3 sloty i odrzucał każdy z 1 016 sygnałów z `score >= 75` wygenerowanych przez rynek na świecach 1m między 17.12 22:31 a 18.12 17:25.

## Uwaga o jakości samego sygnału (uczciwy backtest)
- Replay 1m (15–18.12.2026, 11 aktywnych symboli):
  - Z błędem alokatora (`A_buggy`): 3 transakcje 15.12 i trwałe zamrożenie (0 transakcji 16–18.12).
  - Po naprawie alokatora (`B_fix_alloc_only`): 66 transakcji (17/16/17/16 dziennie), WR 34,8%, PF 0,81, netto −14,60 USD.
  - Testowana dodatkowo poprawka klucza `vol`→`volume` w `SignalScorer` obniżyła PF do 0,72 (odrzucona).
- Backtest 30-dniowy na świecach 15m (18.11–18.12.2026, podział 50/50 in-sample / out-of-sample):
  - Bazowy sygnał EMA20/50 + RSI: Half1 PF 0,87 (WR 35,7%), Half2 PF 1,00 (WR 41,3%).
  - Filtr trendu 1h (EMA80/200) i separacja EMA 0,3% poprawiały Half2 (PF 1,10), ale pogarszały Half1 (PF 0,75) — dlatego nie zostały dodane bez dalszych badań.
