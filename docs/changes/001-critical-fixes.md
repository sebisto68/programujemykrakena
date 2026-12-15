# 001 — Poprawki krytyczne v20 (gałąź `fix/critical-v20`)

Data: 15.12.2026 · Autor: Developer (zespół TRADING DIRECTOR) · Commit z poprawkami: `aec04c7` (baza: `main` = `20011e7`)

Status: **gotowe do przeglądu, NIE wdrożone.** Bot działający na żywo nadal używa niezmienionego v20. Wdrożenie wymaga akceptacji właściciela.

---

## Zmiana 001 — wejście adaptacyjne tylko na sygnale własnego symbolu

**Problem (live_bot_v20.py, `_try_open_adaptive`, dawniej ok. linii 3166–3200).** `self.adaptive.get_next_trade()` zdejmował z kolejki najlepszy sygnał **dowolnego** symbolu (sygnały żyją 300 s, więc w kolejce zostają sygnały z wcześniej sprawdzanych symboli). Kod składał potem zlecenie na symbolu, który akurat był iterowany (`sym`), w kierunku wyliczonym dla `sym` (`side`), ale z SL/TP/TP1 i nominałem z sygnału **innego** symbolu. Do tego sygnał innego symbolu był „zużywany” (i wpadał w cooldown), więc jego własne wejście przepadało.

| Pole | Treść |
|---|---|
| **Cel** | Każde zlecenie adaptacyjne jest składane wyłącznie na symbolu, do którego należy sygnał, w kierunku tego sygnału i z jego własnymi parametrami (SL/TP/TP1/nominał). |
| **Hipoteza** | Część strat (win rate 28,6%, PF 0,61) wynika z wejść z cudzymi parametrami: np. SL dobrany dla innej zmienności albo nominał innej klasy symbolu. Po poprawce rozkład SL/TP w otwartych pozycjach będzie zgodny z konfiguracją danego symbolu, a odsetek szybkich stopów (< 1 min) spadnie. |
| **Zakres** | `LIVE/adaptive_universe.py`: `SignalPriorityQueue.get_best_signal(symbol=None)` i `AdaptiveUniverseTrader.get_next_trade(symbol=None)` z opcjonalnym filtrem symbolu (wywołanie bez argumentu działa jak dawniej). `LIVE/live_bot_v20.py`: `get_next_trade(symbol=sym)` plus bezpiecznik: jeśli `trade['symbol'] != sym` albo `trade['side'] != side`, wejście jest pomijane z ostrzeżeniem `ADAPTIVE SKIP`. Pozostała logika (filtry, rozmiar, bracket'y) bez zmian. |
| **Metryka sukcesu** | (1) Testy `tests/test_001_*` przechodzą (5/5). (2) Na demo/live przez 7 dni: 0 przypadków, w których SL/TP otwartej pozycji odbiega od `sl_pct`/`tp_pct` jej symbolu (sprawdzane z logów `ADAPTIVE TRADE` vs `OPEN`). (3) 0 logów `ADAPTIVE SKIP … signal mismatch` przy normalnej pracy albo pojedyncze (to oznacza, że bezpiecznik zadziałał zamiast złego zlecenia). |
| **Koszt** | ~1 h pracy dewelopera, 58 zmienionych linii w 2 plikach. Brak dodatkowych zapytań do API. Efekt uboczny: sygnały innych symboli nie są już „wyjadane”, tylko czekają do wygaśnięcia (300 s), więc mogą trochę częściej wpływać na kontrolę korelacji w `check_emergency_conditions` (zmniejszenie pozycji o 50%, gdy dwa najlepsze sygnały są silnie skorelowane). |
| **Kryterium odrzucenia** | Wycofujemy, jeśli: liczba wejść adaptacyjnych spadnie o ponad 50% bez poprawy expectancy na transakcję po 7 dniach, albo pojawią się wyjątki w `_try_open_adaptive` / `get_next_trade`, albo którykolwiek test regresyjny zacznie padać. |

## Zmiana 002 — nieudane `fetch_positions()` nie oznacza „brak pozycji”

**Problem (live_bot_v20.py, `Trader.manage()`, blok reconcile, dawniej ok. linii 4048–4068).** Po timeoucie albo błędzie sieci `exchange_positions = []`. Trzecie przejście reconcile uznawało wtedy każdą śledzoną pozycję (poza okresami ochronnymi 120 s / 60 s) za zamkniętą przez giełdę: usuwało ją z pamięci, doliczało szacowany PnL do `pnl_today`, ruszało `streak_losses` i recovery. W następnym cyklu ta sama pozycja wracała jako „orphan” i była adoptowana z **nowym** SL/TP, bez stanu trailing (`peak_price`, `trailing_active`, TP1).

| Pole | Treść |
|---|---|
| **Cel** | Chwilowy błąd API nie zmienia stanu pozycji w bocie. Reconcile działa tylko na prawdziwej odpowiedzi giełdy. |
| **Hipoteza** | Błędy sieci Kraken (częste przy 24/7) powodowały fałszywe zamknięcia i ponowne adopcje. To psuło trailing, liczniki dzienne/serii i potrafiło poluzować SL. Po poprawce logi `RECONCILE: … closed by exchange`, po których w ciągu 2 cykli pojawia się `ORPHAN ADOPTED` dla tego samego symbolu, znikną. |
| **Zakres** | Tylko blok reconcile w `manage()`: flaga `fetch_ok` (True tylko przy udanym wywołaniu, które nie zwróciło `None`). Przy błędzie: ostrzeżenie `RECONCILE SKIPPED … (N consecutive)`, licznik `self.reconcile_fetch_failures`, `return` (pomijamy reconcile i sprawdzenie cooldownu w tym cyklu; cooldown sprawdzi się w następnym udanym cyklu). Po powrocie łączności log `Reconcile fetch recovered` i zerowanie licznika. Udany pusty wynik (`[]`) nadal poprawnie zamyka pozycje. |
| **Metryka sukcesu** | (1) Testy `tests/test_002_*` przechodzą (6/6). (2) Przez 7 dni: 0 par „reconcile_close, a potem orphan adopted” dla tego samego symbolu w ciągu 5 min; `pnl_today` zgodne z historią konta Kraken z dokładnością do opłat. (3) Licznik `reconcile_fetch_failures` widoczny w logach; maksymalna seria < 10 (5 min). |
| **Koszt** | ~1 h, 26 linii w 1 pliku. Brak dodatkowych zapytań do API. Ryzyko: przy długiej awarii API bot nie wykryje zamknięć przez giełdę, dopóki API nie wróci. To akceptowalne, bo wtedy i tak nie może bezpiecznie działać. Eskalacja przy długiej serii (np. alert/pauza wejść) to osobne zadanie. |
| **Kryterium odrzucenia** | Wycofujemy, jeśli pozycja zamknięta na giełdzie zostaje w pamięci bota dłużej niż 2 udane cykle reconcile albo pojawią się wyjątki w bloku reconcile. |

## Nie zmienione: `self.session_pnl` (ok. linii 3467)

`self.session_pnl` nie jest inicjalizowane w `Trader.__init__`. Przy wykryciu natywnego fill'a TP/SL rzuca to `AttributeError`, który łapie `except` (log na poziomie DEBUG), więc `to_close.append(pid)` **nigdy się nie wykonuje**. Tę pozycję później sprząta reconcile z szacowanym PnL. Dodanie `self.session_pnl = 0.0` **nie jest trywialne ani bezpieczne**, bo zmienia zachowanie:
- zaczyna działać ścieżka `close_all(pid)`. Jeśli sprawdzenie pozycji w `close_all` się nie uda, wysyła zlecenie reduce-only na pozycję, która już może być zamknięta;
- `pnl_today` dostaje PnL z fill'a, a reconcile może doliczyć go drugi raz (`close_all` przy braku pozycji robi `return` bez usuwania jej z pamięci). Uwaga: już dziś `pnl_today += pnl` wykonuje się **przed** wyjątkiem, więc PnL natywnych zamknięć prawdopodobnie jest liczony podwójnie (fill + szacunek z reconcile).

Proponuję osobne zadanie 002 (ścieżka natywnych zamknięć + jedno źródło prawdy dla PnL) z własnymi testami.

## Wyniki testów

Środowisko: Python 3.13 (`.venv-lint`), pytest, ruff 0.17.7. Testy używają fałszywych obiektów giełdy, bez sieci. `python-dotenv` jest podmieniony w `tests/conftest.py`, więc prawdziwy `LIVE/.env` nie jest wczytywany.

| Kod | Wynik `pytest tests` |
|---|---|
| Stary (`main`, v20 bez zmian) | **10 failed, 1 passed** (błąd odtworzony: zlecenie `SOL buy` z nominałem i SL od ETH; zlecenie mimo braku własnego sygnału; po błędzie fetch pozycja usunięta z pamięci). Jedyny zaliczony test to `test_successful_empty_fetch_still_reconciles_closure`, czyli zachowanie, które ma zostać bez zmian. |
| Nowy (`fix/critical-v20`) | **11 passed** |

Testy:
- `test_001_adaptive_symbol_mismatch.py`: `test_order_uses_own_symbol_signal_and_params`, `test_no_order_when_only_other_symbols_signal`, `test_side_mismatch_is_skipped`, `test_queue_filters_by_symbol_and_keeps_others`, `test_queue_symbol_expired_signal_returns_none`
- `test_002_reconcile_fetch_failure.py`: `test_failed_fetch_keeps_tracked_positions` ×3 (NetworkError, RequestTimeout, ExchangeNotAvailable), `test_none_result_treated_as_failure`, `test_consecutive_failures_counted_and_reset`, `test_successful_empty_fetch_still_reconciles_closure`

Statyczne sprawdzenia:
- `python -m py_compile` dla `LIVE/live_bot_v20.py`, `LIVE/adaptive_universe.py` i `tests/*.py`: OK.
- `ruff check tests/`: All checks passed.
- `ruff check --select E9,F63,F7,F82` (błędy składni i niezdefiniowane nazwy) na obu plikach LIVE: All checks passed.
- Pełny `ruff check` na plikach LIVE: kod bazowy miał już 549 i 92 uwagi. Poprawka dodaje tylko uwagi stylu zgodne z konwencją reszty pliku: 3× LOG015 (root logger) w `live_bot_v20.py`, oraz 1× LOG015 i 2× UP045 (`Optional[...]`) w `adaptive_universe.py`. Żadnych nowych błędów logicznych.

## Podsumowanie diffu (`main..fix/critical-v20`)

```
 LIVE/adaptive_universe.py                  |  32 ++++++-
 LIVE/live_bot_v20.py                       |  26 ++++-
 tests/conftest.py                          |  25 +++++
 tests/test_001_adaptive_symbol_mismatch.py | 147 +++++++++++++++++++++++++++++
 tests/test_002_reconcile_fetch_failure.py  | 101 ++++++++++++++++++++
 5 files changed, 327 insertions(+), 4 deletions(-)
```

- `adaptive_universe.py`: `get_best_signal(self, symbol=None)`. Z `symbol` zdejmuje wszystkie sygnały tego symbolu, zwraca najlepszy ważny, oznacza symbol jako przetworzony, a sygnały innych symboli zostawia w kopcu. `get_next_trade(self, symbol=None)` przekazuje filtr dalej.
- `live_bot_v20.py` (`_try_open_adaptive`): `get_next_trade(symbol=sym)` plus bezpiecznik symbol/kierunek (`ADAPTIVE SKIP`).
- `live_bot_v20.py` (`manage`, reconcile): `fetch_ok`, `RECONCILE SKIPPED` i `return` przy błędzie, licznik `reconcile_fetch_failures` z resetem po powrocie łączności.

## Wdrożenie (po akceptacji właściciela)
1. Przegląd diffu i wyników testów.
2. Test na koncie demo Kraken Futures (`TESTNET=true`) przez min. 24 h. Sprawdzamy logi `ADAPTIVE TRADE`/`OPEN`, `RECONCILE SKIPPED` i `ADAPTIVE SKIP`.
3. Dopiero potem podmiana pliku w instancji live, przy jednym działającym procesie bota.
