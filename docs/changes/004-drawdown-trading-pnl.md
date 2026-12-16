# 004 fix/drawdown-trading-pnl: limit obsunięcia liczony od wyniku z transakcji

Gałąź: `fix/drawdown-trading-pnl` (od `perf/fast-loop` 868bc90). Status: **przygotowane, NIE wdrożone**.

| Pole | Opis |
|---|---|
| **Cel** | Limit obsunięcia (`MAX_DRAWDOWN_PCT=0.12`) i baza dziennego limitu strat (`DAILY_LOSS_LIMIT_PCT=0.06`) mają zależeć od wyniku bota z transakcji po opłatach, a nie od wartości całego konta (`flex.portfolioValue`), która zmienia się też razem z cenami monet zabezpieczenia (ALGO/XLM/XRP). |
| **Hipoteza** | Na koncie multi-collateral `portfolioValue = balanceValue + totalUnrealized`, a `balanceValue = suma(ilość × cena)` monet zabezpieczenia. Opłaty, zrealizowany PnL, funding i spread konwersji zmieniają **ilości** monet, a rynek zmienia tylko ich **ceny**. Rozdzielenie efektu ilości od efektu ceny między kolejnymi odczytami salda daje wynik tradingowy po kosztach, niezależny od wyceny zabezpieczenia. |
| **Zakres** | Tylko `LIVE/live_bot_v20.py`: nowa klasa `TradingPnlLedger` + `flex_collateral_snapshot()`, kontrola drawdownu w `check_emergency_conditions()`, baza dziennego limitu strat w `can_open_more()`, przełącznik `DRAWDOWN_BASIS` (domyślnie `trading_pnl`, `equity` = stare zachowanie). Bez zmian: strategia, sizing, progi 12% / 6%, akcja po przekroczeniu (dotychczasowe `emergency_shutdown`), `session_pnl`, ścieżka `close_all`, minimalne equity, loss-guard serii strat. |
| **Metryka sukcesu** | (1) `pytest tests`: 39/39 (27 dotychczasowych + 12 nowych). (2) Po wdrożeniu: w logu linia `📐 TRADING-PNL drawdown basis initialized`; przy ruchu cen zabezpieczenia o X% „Current drawdown (trading PnL)” nie zmienia się o X%. (3) Brak zatrzymania awaryjnego wywołanego wyłącznie zmianą cen ALGO/XLM/XRP. (4) Brak nowych błędów / dodatkowych wywołań API (saldo z cache perf). (5) Odtworzenie realnych sald 15.12 18:43 UTC → 16.12 07:02 UTC zgadza się z dziennikiem konta (zrealizowany PnL −0,8993, opłaty 1,0206, funding −0,0079, niezrealizowany −2,5237) z dokładnością do 0,05 USD. |
| **Koszt** | ok. 190 linii w 1 pliku (+ testy ~230 linii, dokument). Brak nowych endpointów: `fetch_balance` jest już pobierane i cache'owane w iteracji (perf 868bc90); przy wyłączonym cache +1–2 odczyty salda na iterację. Ryzyko obliczeniowe: wpłaty/wypłaty/transfery i ręczne konwersje między monetami zabezpieczenia zmieniają ilości i zostaną policzone jak wynik tradingowy. |
| **Kryterium odrzucenia** | Wycofujemy (`DRAWDOWN_BASIS=equity` w .env albo przywrócenie backupu), jeśli: ledger nie inicjalizuje się lub stale wraca do kontroli equity (ostrzeżenie „flex collateral snapshot unavailable”); wynik tradingowy w logu rozjeżdża się z dziennikiem konta Kraken o więcej niż ~1 USD dziennie bez wpłat/wypłat; wystąpi zatrzymanie awaryjne bez realnej straty tradingowej ≥ 12%; pojawią się wyjątki w `check_emergency_conditions()` / `can_open_more()`. |

## Jak było (868bc90)
- `Trader.__init__`: `peak_equity = current_equity` (portfolioValue) przy każdym starcie.
- `check_emergency_conditions()` co iterację: `equity = fetch_balance_usd()` (= `flex.portfolioValue`); aktualizuje szczyt; `(peak − equity)/peak > 12%` → `emergency_shutdown()` (zamyka śledzone pozycje przez `close_all(pid)` i zatrzymuje proces). Equity < 10 USD = podejrzane, kontrola pomijana.
- `portfolioValue` zawiera wycenę ALGO/XLM/XRP, więc spadek tych monet o 12% mógł zatrzymać bota bez strat tradingowych, a wzrost mógł ukryć straty.
- Dzienny limit strat: `pnl_today < −6% × equity` → brak nowych wejść (baza = equity). `pnl_today` zeruje się o północy UTC i przy restarcie.
- `session_pnl`: używane tylko w linii ~3675 (`+= pnl`), nigdy nie inicjalizowane → `AttributeError` przy natywnym fillu TP/SL (przy `BRACKET_MODE=algo` ta ścieżka nie działa). Poprawka celowo odroczona.
- Restart: szczyt equity i stan zatrzymania są w pamięci → restart resetuje szczyt (znany problem nr 6 w ARCHITECTURE_AND_BASELINE.md).

## Jak jest (ta gałąź)
- Migawka z `fetch_balance`: ilości i ceny (value/quantity) każdej waluty w `flex.currencies`, `portfolioValue`, `totalUnrealized`.
- Między migawkami: efekt ilości = Σ (q_now − q_prev) × p_now → księgowany jako zrealizowany wynik po kosztach (opłaty, PnL, funding, spread konwersji 0,5%). Efekt ceny jest pomijany.
- **trading equity = baza + zrealizowany wynik + (unrealized_now − unrealized_start)**; baza = portfolioValue z pierwszej poprawnej migawki procesu.
- Drawdown = (szczyt trading equity − trading equity) / szczyt; > 12% → dotychczasowe `emergency_shutdown` (bez nowej ścieżki zamykania).
- Dzienny limit strat: `pnl_today < −6% × baza` (baza tradingowa zamiast equity). Samo `pnl_today` bez zmian.
- Gdy brak danych flex (albo brak wycenionych walut): powrót do starej kontroli equity, ostrzeżenie najwyżej raz na 5 min. Podejrzane portfolioValue < 10 USD nie aktualizuje ledgera.
- `DRAWDOWN_BASIS=equity` przywraca dokładnie stare zachowanie.

## Restart
Nowa miara **nie przetrwa restartu**: baza i szczyt są w pamięci, jak dotychczasowy szczyt equity. Po restarcie baza = aktualne portfolioValue, szczyt = baza. Trwałość stanu to osobne zadanie (poza zakresem).

## Znane ograniczenia
- Wpłaty/wypłaty/transfery na konto futures oraz ręczne konwersje między monetami zabezpieczenia są liczone jak wynik (tak samo stara kontrola equity reagowała na wpłaty/wypłaty).
- Niezrealizowany PnL pochodzi z giełdy (`totalUnrealized`), więc jest po cenach mark.
- `pnl_today` nadal jest szacunkiem bota (bez opłat w części ścieżek); zmieniono tylko bazę procentową.

## Testy (`tests/test_004_drawdown_trading_pnl.py`, 12)
snapshot z realnej struktury flex; spadek cen zabezpieczenia −20% zmienia equity, ale NIE uruchamia drawdownu; wzrost zabezpieczenia +15% nie ukrywa straty tradingowej −13% (uruchamia); strata zrealizowana −11% nie uruchamia, −12,5% uruchamia; strata niezrealizowana −13% uruchamia; pomiar od szczytu trading equity; opłaty płacone przez konwersję XRP→USD są liczone; odtworzenie realnych sald 15.12→16.12 zgodne z dziennikiem konta; brak flex → stara kontrola equity; `DRAWDOWN_BASIS=equity` → stare zachowanie; dzienny limit strat liczony od bazy tradingowej; `session_pnl` nadal niezainicjalizowane, `CLOSE_ALL_ON_SHUTDOWN=false`, nowy kod nie wywołuje `close_all`.
