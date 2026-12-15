# Bot tradingowy Kraken Futures — architektura i bazowy pomiar wyników

Stan na 15.12.2026. Analiza offline kodu z \`/workspace/trading-bot/LIVE\` (snapshot 15.12.2026) oraz danych konta pobranych w trybie **tylko do odczytu**.
Bot **nie był uruchamiany**; nie składano ani nie anulowano żadnych zleceń. Commit bazowy (kod w stanie otrzymanym): \`0d729a8\`.

> **Uwaga o danych lokalnych:** w snapshotcie jest tylko \`trades.sqlite\` z 10 zdarzeniami \`hours_filter\` oraz \`bot.log\` z 18.01.2026 (00:56 czasu Amsterdam), z uruchomienia bez kluczy API (\`api_key=(missing)\`). Właściwa baza produkcyjna to wg \`.env\` \`adaptive_trades.sqlite\` — **nie ma jej w kopii**. Dlatego bazowy pomiar (sekcja 7) opiera się na historii konta Kraken Futures.

---

## 1. Mapa architektury

### 1.1 Komponenty

| Plik | Rola |
|---|---|
| \`LIVE/live_bot_v20.py\` (4540 linii) | Główny bot: konfiguracja z \`.env\`, wrapper giełdy \`Exchange\`, logika \`Trader\`, pętla \`main()\`, zapis do SQLite i \`bot_status.json\`. |
| \`LIVE/adaptive_universe.py\` (1547 linii) | Moduł „Adaptive Universe” v2.0/v3.5: klasy symboli (MEGA/LARGE/MID/SMALL_CAP, STRONG/MEDIUM/STRICT), \`CapitalAllocator\`, \`SignalPriorityQueue\`, \`SignalScorer\`, \`CorrelationManager\`, \`MarketRegimeDetector\`, \`AdaptiveUniverseTrader\`. Jeśli import się powiedzie, **to on generuje sygnały i wielkość pozycji** (\`try_open\` → \`_try_open_adaptive\`, live_bot_v20.py:2561). |
| \`LIVE/live_control_api.py\` | Flask API na porcie 5002 (0.0.0.0, CORS dla wszystkich): \`/api/status\`, \`/api/positions\` (czyta pozycje z Kraken), \`/api/start\`, \`/api/stop\`, \`/api/emergency\`, \`/api/health\`. Steruje botem przez pliki \`STOP_BOT.txt\` / \`EMERGENCY_STOP.txt\`. |
| \`LIVE/live_dashboard_runner.py\` | Osobny proces: czyta \`bot_status.json\`, log bota i SQLite, sam odpytuje Kraken (saldo, pozycje, zlecenia) i wysyła przez FTP/FTPS pliki \`status_live.json\`, \`ledger_live.json\`, \`logs_live.json\`, \`bot_status_live.json\`, \`open_orders_live.json\`, \`events_live.json\` na hosting (nathub.nl). |
| \`LIVE/start_live.bat\` | Uruchamia 3 pętle auto-restartu: \`run_api_loop.bat\`, \`run_bot_loop.bat\`, \`run_dashboard_loop.bat\` (restart po 3 s, bez limitu prób). |
| \`LIVE/start_dashboard.bat\` | Starszy start API + lokalny panel HTML (\`../htmle do dashboardu/control_panel.html\` — brak w kopii). |
| Skrypty pomocnicze | \`fix_dashboard.py\`, \`fix_cors_dashboard.py\`, \`fix_table_header.py\`, \`update_dashboard_domain.py\`, \`test_ftp_connection.py\`, \`test_live_api.py\`, \`check_db.py\`, \`check_env.py\`, \`analyze_overnight_trades.py\`, \`debug_btc_rules.py\`, \`calculate_btc_affordable.py\`, \`test_btc_fractional.py\`, \`test_dynamic_sizing.py\` — narzędzia jednorazowe/diagnostyczne, nie są częścią działania bota. |

### 1.2 Procesy i wątki
- 3 niezależne procesy Pythona (bot, Control API, dashboard runner), każdy w pętli \`.bat\` z restartem.
- Bot: wątek główny + wątek-demon **watchdog** (live_bot_v20.py:4332–4350), który co 60 s sprawdza heartbeat i po 180 s bez aktualizacji zabija proces (\`os._exit(1)\`), żeby pętla \`.bat\` go zrestartowała.
- Komunikacja między procesami wyłącznie przez pliki: \`bot_status.json\`, \`STOP_BOT.txt\`, \`EMERGENCY_STOP.txt\`, SQLite, pliki logów.

### 1.3 Przepływ pętli głównej (\`main()\`, 4324–4464)
1. **Start:** \`setup_logger\` (pisze do \`BOT_LOG_FILE\` i \`*_pid<PID>.log\`), \`validate_config()\` (4466), start watchdoga, \`db_init(DB_PATH)\`, \`Exchange()\` (ccxt \`krakenfutures\`, timeout 30 s, \`load_markets\` z 3 próbami, filtr \`SYMBOLS\` minus \`BLACKLIST_SYMBOLS\`, reguły kroku/min. ilości), \`Trader(ex)\` (pobiera equity, tworzy \`AdaptiveUniverseTrader\`), \`adopt_positions()\` (2148) — jednorazowa adopcja wszystkich pozycji z giełdy, z ustawieniem SL/TP (w trybie \`algo\`: anuluje istniejące bracket'y i stawia SL).
2. **Każda iteracja** (co \`POLL_SECONDS\`):
   - kontrola połączenia \`check_connection_health()\` (1760) — w trybie zdegradowanym pomija iterację i śpi 30 s;
   - \`check_emergency_conditions()\` (2083): \`EMERGENCY_STOP.txt\` → zamknięcie wszystkiego i stop; \`STOP_BOT.txt\` → pauza; max drawdown od szczytu equity → \`emergency_shutdown\`;
   - dla każdego symbolu: \`try_open(sym)\` (2556);
   - \`manage()\` (3341): aktualizacja reżimu rynku (BTC), dzienne resety, zarządzanie pozycjami, reconcile;
   - \`heartbeat()\` (4221): zapis \`bot_status.json\`.
3. **Otwarcie pozycji — ścieżka adaptacyjna (aktywna)**, \`_try_open_adaptive\` (3049):
   filtry: godziny handlu per symbol (\`SYMBOL_HOURS\`), dzienny limit per symbol (\`symbol_stats.trades\`), wolumen 24h, \`sym_cfg.enabled\`, \`capital_allocator.can_open_position\`, spread vs \`spread_max_pct\` klasy, „trend hard block” (zmiana ostatniej świecy 1m > \`TREND_HARD_BLOCK_PCT\`), filtr kosztów (stała kalkulacja, patrz ustalenia) → \`adaptive.process_symbol\` (EMA20/EMA50, RSI) → \`adaptive.get_next_trade()\` (kolejka priorytetowa, sizing wg score i klasy) → zlecenie **market** → odczyt ceny/ilości fill → przeliczenie SL/TP/TP1 od ceny fill → w trybie \`algo\` tylko awaryjny SL na giełdzie (SL × \`EMERGENCY_SL_MULTIPLIER\`), w trybie \`native\` bracket TP+SL → zapis w \`self.open\`, \`record_trade_open\`, liczniki dzienne.
   Przed ścieżką adaptacyjną \`try_open\` wywołuje \`can_open_more(sym)\` (1940): emergency, max pozycji, jedna pozycja na symbol, cooldown po stratach, cooldown symbolu, dzienny limit, globalny odstęp między transakcjami, minimalne equity, dzienny limit strat, loss-guard/recovery, filtry v3.1.
   **Ścieżka legacy** (\`try_open\` 2566–3033) działa tylko, gdy brak \`adaptive_universe.py\`: \`gen_signal\`, filtry czasu/wolumenu/ATR/spreadu, jakość sygnału, \`compute_size\`, soft sizing, budżet sesji, weryfikacja pozycji przed transakcją, filtr poślizgu.
4. **Zarządzanie pozycją** (\`manage\`, dla \`native_brackets == False\`, czyli tryb \`algo\`):
   - wyjście czasowe „stagnacja” po \`MAX_HOLD_TIME_MINUTES\`, jeśli ruch < godziny × \`MIN_MOMENTUM_PCT_PER_HOUR\` (3482);
   - TP1 timeout po \`TP1_TIMEOUT_MINUTES\` (domyślnie 240 min) — zamyka tylko pozycje „martwe”, zyskowne przełącza na trailing (3509);
   - maks. wiek pozycji \`MAX_POSITION_AGE_HOURS\` (3574);
   - TP1: częściowe zamknięcie \`TP1_CLOSE_FRACTION\` (50%), potem SL na breakeven (3697–3873);
   - breakeven przy zysku ≥ \`BREAKEVEN_AT_PROFIT_PCT\` (3645);
   - trailing: SL = szczyt ∓ \`trail_gap\` per symbol, aktualizacja co \`TRAIL_UPDATE_MIN_SECS\`, z SL na giełdzie (cancel + nowe zlecenie) (3875–4007);
   - TP/SL programowe: \`hit_tp\`/\`hit_sl\` → \`close_all\` (3581, 4037).
5. **Zamknięcie:** \`close_all\` (3268) — sprawdza, czy pozycja jeszcze istnieje, zlecenie reduce-only **market**, wpis \`close\` w DB, cooldown symbolu, \`record_trade_close\` w module adaptacyjnym.
6. **Reconcile** (4048–4209): pobiera wszystkie pozycje z giełdy; synchronizuje rozmiar; pozycje na giełdzie nieznane botowi → auto-adopcja (\`adopt_exchange_position\`, 1788; przy przekroczeniu limitu pozycji — wymuszone zamknięcie); pozycje bota nieobecne na giełdzie → uznane za zamknięte przez SL/TP, szacowany PnL z ostatniej ceny, aktualizacja \`pnl_today\`, serii strat, statystyk symbolu, wpis \`reconcile_close\`. Okresy ochronne: 120 s po adopcji, 60 s po TP1.
7. **Reset dzienny** (UTC): \`pnl_today\` (3384), liczniki dzienne (3400), \`symbol_stats\` (3377).

### 1.4 Magazyny danych
- **SQLite** \`DB_PATH\` (domyślnie \`trades.sqlite\`; w produkcyjnym \`.env\`: \`adaptive_trades.sqlite\`): jedna tabela \`events(ts, kind, symbol, side, size, price, tp, sl, pnl, extra JSON)\` — dziennik zdarzeń (lista \`kind\` w sekcji 5).
- \`bot_status.json\` — stan dla dashboardu (equity, pozycje, konfiguracja, statystyki ochrony zysku). W kopii plik ma 0 bajtów.
- Logi: \`BOT_LOG_FILE\` (produkcja: \`live_bot.log\`), \`bot_pid<PID>.log\`.
- Stan w pamięci (pozycje, szczyt equity, serie strat, cooldowny) — **tracony przy restarcie**; pozycje są odtwarzane przez adopcję.

### 1.5 Zależności zewnętrzne
Python 3, \`ccxt\` (krakenfutures), \`python-dotenv\`, \`flask\` + \`flask-cors\` (API), \`ftplib\` (dashboard), opcjonalnie \`numpy\` (korelacje). Kraken Futures API (publiczne i prywatne), serwer FTP hostingu.

### 1.6 Parametry konfiguracyjne (nazwa → wartość domyślna w kodzie → wartość w produkcyjnym \`.env\`, bez sekretów)

| Zmienna | Domyślnie w kodzie | Produkcja (\`.env\`) |
|---|---|---|
| \`EXCHANGE\` / \`BOT_MODE\` / \`TESTNET\` | krakenfutures / live / false | krakenfutures / live / false |
| \`BOT_LOG_FILE\`, \`LOG_LEVEL\` | bot.log, INFO | live_bot.log, INFO |
| \`SYMBOLS\` | BTC, ETH, SOL, XRP, LTC, DOT, LINK, ADA, AVAX, ATOM | + UNI, DOGE, MATIC (13 symboli) |
| \`BLACKLIST_SYMBOLS\` | "" | "" |
| \`SESSION_BUDGET_USD\` / \`SESSION_BUDGET_ENFORCE\` | 900 / true | 500 / true |
| \`MAX_CAPITAL_UTILIZATION\` | 0.80 | 0.75 |
| \`MIN_POSITION_SIZE_USD\` | 30 | 150 |
| \`PER_TRADE_MAX_USD\` | 200 | 200 |
| \`MAX_NOTIONAL_PCT\` | 0.10 | — |
| \`MAX_OPEN_POSITIONS\` | 3 | 3 |
| \`ONE_POSITION_PER_SYMBOL\` | true | true |
| \`DEFAULT_LEVERAGE\` | 7 (allocator: 3) | 3 |
| \`RISK_PER_TRADE_PCT\` | 0.010 | 0.015 |
| \`BRACKET_MODE\` / \`STOP_TRIGGER\` | native / last | **algo** / last |
| \`EMERGENCY_SL_MULTIPLIER\` | 3.0 | 2.5 |
| \`USE_FIXED_TARGETS\`, \`FIXED_TP_PCT\`, \`FIXED_SL_PCT\` | true, 0.004, 0.006 | true, 0.035, 0.012 |
| \`USE_LAYERED_TP\`, \`TP1_DISTANCE_PCT\`, \`TP1_CLOSE_FRACTION\` | true, 0.008, 0.5 | true, domyślne |
| \`BREAKEVEN_AT_PROFIT_PCT\` | 0.005 | 0.008 |
| \`ADAPTIVE_TRAIL_GAP_PCT\` | 0.006 | 0.008 |
| \`TRAILING_MIN_PROFIT_PCT\` | 0.003 | 0.012 |
| \`TRAIL_UPDATE_MIN_SECS\` | 15 | 30 |
| \`TRAIL_START_AFTER_TP1\`, \`BREAKEVEN_AFTER_TP1\` | false, true | — |
| \`MAX_HOLD_TIME_MINUTES\` / \`MIN_MOMENTUM_PCT_PER_HOUR\` | 360 / 0.4 | 480 / 0.25 |
| \`TP1_TIMEOUT_MINUTES\` | 240 | — |
| \`MAX_POSITION_AGE_HOURS\` | 48 | 10 |
| \`MAX_CONSECUTIVE_LOSSES\` / \`LOSS_GUARD_COOLDOWN_MIN\` | 3 / 120 | 4 / 90 |
| \`DAILY_LOSS_LIMIT_PCT\` | 0.06 | 0.06 |
| \`MAX_DRAWDOWN_PCT\` | 0.20 | 0.12 |
| \`MIN_EQUITY_TO_TRADE\` | 50 | 150 |
| \`SOFT_SIZE_REDUCTION_PCT\` / \`MIN_SIZE_FACTOR\` | 0.15 / 0.25 | — |
| \`SYMBOL_COOLDOWN_SEC\` | 300 | 900 |
| \`MIN_TIME_BETWEEN_TRADES_SEC\` | 180 | 300 |
| \`MAX_TRADES_PER_SYMBOL_DAILY\` | 10 | 4 |
| \`MIN_SIGNAL_QUALITY\` | 0.70 | — (ścieżka legacy) |
| \`MIN_SIGNAL_SCORE\` / \`SYMBOL_SIGNAL_SCORE\` | 65 | 75 / per symbol 75–88 — **nieużywane przez kolejkę** (kolejka używa tylko \`MIN_SIGNAL_SCORE\` i \`min_signal_score\`=65) |
| \`SIGNAL_COOLDOWN_SEC\`, \`SIGNAL_VALIDITY_MINUTES\` | 60, — | 120, 5 (\`SIGNAL_VALIDITY_MINUTES\` nieużywane) |
| \`SIGNAL_EMA_SEPARATION\`, \`SIGNAL_RSI_MIN/MAX\`, \`SIGNAL_MIN_ATR_PCT\`, \`SIGNAL_PIVOT_DISTANCE_PCT\` | 0.001, 20, 80, 0.0003, 0.005 | 0.004, … (tylko ścieżka legacy) |
| \`TREND_HARD_BLOCK_PCT\` | 0.008 | 0.010 |
| \`MIN_ATR_FOR_SIGNAL_PCT\` | 0.0003 | 0.0006 (legacy) |
| \`MAX_SPREAD_PCT\` / \`MAX_SLIPPAGE_PCT\` | 0.010 / 0.003 | 0.005 / 0.004 (legacy; adaptacyjna używa spreadu klasy) |
| \`MAX_CLASS_EXPOSURE_PCT\` / \`MAX_CORRELATION\` | 0.50 / 0.75 (hardcode) | 0.65 / 0.70 (\`MAX_CORRELATION\` **nie jest czytane**) |
| \`SYMBOL_CONFIG\` | — | klasy i SL/TP/TP1 per symbol (STRONG/MEDIUM/STRICT) |
| \`SYMBOL_HOURS\` | domyślnie 7–22 UTC | wszystkie 0:24 (całodobowo) |
| \`SYMBOL_DAILY_LIMIT\`, \`SYMBOL_VOLUME_RATIO\`, \`SYMBOL_STEP\` | 4, 1.3, — | per symbol; BTC step 0.0001 |
| \`AUTO_OPEN\`, \`ADOPT_EXTERNAL_POSITIONS\`, \`CLOSE_ALL_ON_SHUTDOWN\` | true, true, false | true, true, false |
| \`POLL_SECONDS\` | 10 | 15 |
| \`DB_PATH\` | trades.sqlite | adaptive_trades.sqlite |
| \`SIGNAL_MODE\` | momentum | momentum |
| Dashboard: \`FTP_HOST/PORT/USER/PASSWORD\`, \`FTP_USE_TLS\`, \`DASHBOARD_REMOTE_DIR\`, \`USD_PLN_FALLBACK\`, \`DASHBOARD_ENABLE\`, \`PUBLISH_MIN_SECS\` | TLS false, „/”, 4.0 | port 21, TLS false, katalog „/” |

\`.env.example\` zawiera nazwy nieużywane przez kod (\`LEVERAGE\`, \`MAX_POSITIONS\`, \`LOSS_GUARD_THRESHOLD\`, \`TREND_EMA_FAST/SLOW\`) oraz **jawne dane logowania FTP** — patrz ustalenia.

### 1.7 Dashboard runner i Control API
- Bot → \`bot_status.json\` → runner → FTP → nathub.nl (\`*_live.json\`). Runner dodatkowo sam czyta konto (saldo/pozycje/zlecenia).
- Przeglądarka/panel → Control API (5002) → pliki \`STOP_BOT.txt\`/\`EMERGENCY_STOP.txt\` → bot.
- Dashboard nie działa; w kopii brak plików HTML dashboardu.

---

## 2. Strategia

- **Rynek:** Kraken Futures, kontrakty perpetual \`*/USD:USD\`. Produkcja: 13 symboli (ETH, SOL, ADA, XRP, ATOM, DOT, BTC, LTC, LINK, UNI, AVAX, DOGE, MATIC).
- **Interwał:** wyłącznie świece **1m**, 60 ostatnich (\`fetch_ohlcv\`, 2416), łącznie z bieżącą, niezamkniętą świecą.
- **Sygnał adaptacyjny** (\`adaptive_universe.py:1268–1284\`):
  - BUY: EMA20 > EMA50, 40 ≤ RSI14 ≤ 70, RSI rośnie;
  - SELL: EMA20 < EMA50, 30 ≤ RSI14 ≤ 60, RSI spada.
- **Ocena (score 0–100)** (\`SignalScorer\`, 793–977): momentum RSI (25%), wolumen (15%), trend EMA (20%), zmienność ATR (15%), wsparcie/opór (10%), świeca (10%), pora dnia (5%). Próg: \`min_signal_score\` symbolu (65) + korekta reżimu.
- **Reżim rynku** (BTC 1m, 30 świec): TRENDING / RANGING / VOLATILE / BREAKOUT / NORMAL — mnożniki rozmiaru, SL, TP, progu score (1160–1203). Reżim BREAKOUT praktycznie nie wystąpi, bo \`volume_ratio\` zawsze = 1 (patrz ustalenia).
- **Korelacja:** blokada, jeśli korelacja z otwartą pozycją > 0.75 (domyślne, stałe korelacje; \`MAX_CORRELATION\` z env ignorowane).
- **Wyjścia:** SL/TP/TP1 per klasa/symbol z \`SYMBOL_CONFIG\` (np. STRONG: SL 1.2%, TP 3.5%, TP1 1.5%), częściowe TP1 50%, breakeven, trailing, wyjścia czasowe (stagnacja, TP1 timeout, maks. wiek 10 h).
- Sygnał legacy \`gen_signal\` (2444) — wielopotwierdzeniowy (EMA separacja, RSI, świeca, ATR, pivoty) — nieużywany, gdy moduł adaptacyjny jest dostępny.

## 3. Zarządzanie ryzykiem (jak zaimplementowano)

| Element | Implementacja |
|---|---|
| Dźwignia | Nigdzie nie jest ustawiana na giełdzie (\`set_leverage\` brak). \`DEFAULT_LEVERAGE\`=3 służy tylko do przeliczeń w allocatorze; realna dźwignia = ustawienie konta/kontraktu. |
| Wielkość pozycji | Adaptacyjnie: \`min_notional × (1…3 wg score)\`, ograniczone przez \`max_notional_pct\` kapitału, dostępny kapitał i limit klasy (adaptive_universe.py:535–585). \`PER_TRADE_MAX_USD\` i \`RISK_PER_TRADE_PCT\` **nie są stosowane** w ścieżce adaptacyjnej. Kapitał allocatora = equity z chwili startu, nieaktualizowany. |
| Maks. pozycji | \`MAX_OPEN_POSITIONS\`=3 (bot i allocator), jedna pozycja na symbol. |
| Budżet sesji | \`SESSION_BUDGET_USD\` tylko w ścieżce legacy; adaptacyjna: \`MAX_CAPITAL_UTILIZATION\`. |
| Drawdown | Od szczytu equity; > \`MAX_DRAWDOWN_PCT\` (12%) → zamknięcie wszystkiego i zatrzymanie (2104–2134). Szczyt equity nie jest zapisywany — reset przy każdym restarcie. |
| Loss guard | Po \`MAX_CONSECUTIVE_LOSSES\` (4) → „recovery mode” (2 próby), potem blokada; cooldown \`LOSS_GUARD_COOLDOWN_MIN\`. |
| Dzienny limit strat | \`pnl_today\` < −6% equity → brak nowych wejść (1993). |
| Minimalne equity | < \`MIN_EQUITY_TO_TRADE\` (150) → brak nowych wejść. |
| Ochrona awaryjna | W trybie \`algo\` awaryjny SL na giełdzie w odległości 2.5 × SL. |

---

## 4. Ustalenia (błędy, ryzyka, martwy kod)

Waga: **krytyczny / wysoki / średni / niski**.

| # | Waga | Miejsce | Problem | Proponowana poprawka |
|---|---|---|---|---|
| 1 | krytyczny | live_bot_v20.py:3166–3200 | \`get_next_trade()\` zwraca **najlepszy sygnał z kolejki, dowolnego symbolu**, a zlecenie jest składane dla bieżącego \`sym\` ze stroną \`side\` bieżącego symbolu. Możliwe otwarcie symbolu na podstawie sygnału i parametrów SL/TP innego symbolu, z kierunkiem niezgodnym z jego sygnałem; sygnały zostają w kolejce do 300 s. | Wykonywać transakcję z \`trade['symbol']\`/\`trade['side']\` albo pobierać z kolejki tylko sygnał bieżącego symbolu; odrzucać, gdy symbole się różnią. |
| 2 | krytyczny | 4065–4068, 4165 | Gdy \`fetch_positions()\` w reconcile się nie powiedzie, \`exchange_positions = []\`, więc **wszystkie** śledzone pozycje (poza okresami ochronnymi) są uznawane za zamknięte i usuwane z pamięci; potem są ponownie adoptowane jako „orphany” z nowymi SL/TP liczonymi od ceny wejścia (utrata trailingu). | Przy błędzie pobierania pomijać reconcile w tej iteracji (flaga sukcesu), nie traktować błędu jak pustej listy. |
| 3 | wysoki | 3299–3318 vs 4182–4196; 3313 | \`close_all\` (zamknięcia programowe: SL/TP algo, trailing, timeouty) **nie aktualizuje** \`pnl_today\`, \`streak_losses\` ani \`symbol_stats\` — robi to tylko reconcile dla zamknięć po stronie giełdy. Dzienny limit strat i loss-guard widzą więc tylko część transakcji. Odwrotnie, \`record_trade_close\` modułu adaptacyjnego jest wołane tylko z \`close_all\`, więc zamknięcia przez giełdę nie zwalniają kapitału w allocatorze ani nie liczą się do statystyk (auto-wyłączanie symbolu < 35% WR nie działa). | Jedna funkcja \`on_position_closed(pid, exit_price, reason)\` wołana z obu ścieżek, aktualizująca wszystkie liczniki. |
| 4 | wysoki | 3467, 3422 | \`self.session_pnl\` nigdy nie jest zainicjalizowane → \`AttributeError\` przy wykryciu wypełnienia natywnego TP/SL; wyjątek przerywa \`manage()\` przed przetworzeniem \`to_close\` i reconcile. Przy \`BRACKET_MODE=native\` (domyślnym) zarządzanie pozycjami może się zatrzymać. W produkcji \`algo\` → ryzyko mniejsze, ale realne. | Usunąć linię lub zainicjalizować \`session_pnl = 0.0\`; opakować obsługę pojedynczej pozycji w try/except. |
| 5 | wysoki | 1947, 2013–2020, 4213–4217 | Blokada po stratach praktycznie nie wygasa: w \`can_open_more\` po wyczerpaniu recovery zwracane jest \`False\`, a cooldown jest ustawiany tylko gdy \`recovery_mode\` jest fałszywe; po stratach recovery \`recovery_mode\` pozostaje \`True\`. Po upływie cooldownu \`streak_losses\` nadal ≥ limitu, a recovery nie jest ponownie aktywowane (bo \`recovery_trades_remaining == 0\`), więc handel stoi do restartu. Dodatkowo po cooldownie warunek \`now >= cooldown_until\` ustawia cooldown od nowa. | Jasna maszyna stanów loss-guarda: po cooldownie reset serii i recovery; test jednostkowy sekwencji strat. |
| 6 | wysoki | 2091–2102, 4383–4386 | \`STOP_BOT.txt\` ustawia \`emergency_mode=True\`, a pętla główna przy \`emergency_mode\` **kończy proces**; pętla \`.bat\` restartuje bota, który znów się zatrzymuje — cykl restartów; po usunięciu pliku bot nie wznowi się sam w ramach procesu (dopiero po restarcie). To samo: awaryjne zatrzymanie po drawdownie/EMERGENCY jest kasowane przez auto-restart (plik EMERGENCY jest usuwany w 2076), a szczyt equity liczony od nowa. | Rozdzielić „pauza” od „stop”; stan awaryjny zapisywać trwale (plik/DB) i nie wznawiać handlu bez decyzji właściciela. |
| 7 | wysoki | 4371–4376 | W trybie zdegradowanym połączenia pętla pomija **także \`manage()\`**, czyli trailing, SL programowy i reconcile nie działają. W trybie \`algo\` zostaje tylko awaryjny SL (2.5 × SL). | W trybie zdegradowanym nadal próbować zarządzać pozycjami. |
| 8 | wysoki | 121, 556 | \`BOT_MODE\` = \`paper\` nie włącza żadnej symulacji — wyłącza tylko klucze; nie ma trybu paper. Uruchomienie „testowe” z \`BOT_MODE=live\` handluje realnie. | Dodać jawny tryb paper/dry-run albo usunąć opcję; przy braku kluczy przerwać start z błędem. |
| 9 | wysoki | 3190–3191, 776–779 | \`round_step(max(size, r.minAmt or r.step))\` i \`_round_amount\` **podnoszą** ilość do minimalnej, zamiast odrzucić; dodatkowo \`compute_size\` 1755 \`max(size, step)\`. Pozycja może przekroczyć zaplanowany nominał. | Zaokrąglać w dół i pomijać transakcję, jeśli wynik < minimum lub > limitu. |
| 10 | wysoki | 786–798, 823–837 | Ponawianie zlecenia market po \`RequestTimeout\` może **zdublować zlecenie**, jeśli pierwsze dotarło do giełdy. | \`clientOrderId\` (idempotencja) i sprawdzenie zleceń/pozycji przed ponowieniem. |
| 11 | wysoki | 3737–3738, 3781, 3592 | TP1: \`min_contract = 1.0\` i próg \`actual_filled > 0.5\` na sztywno — dla BTC (krok 0.0001) i ETH (0.001) częściowe TP1 nigdy się nie wykona lub nie zostanie wykryte. | Używać \`rule.step\`/\`minAmt\` symbolu. |
| 12 | wysoki | 850–874, 805–905 | \`create_reduce_market\` domyślnie składa **limit** przy mid (±0.02%) i od razu zwraca zlecenie; TP1 czeka do 5 s. Niewypełnione limity reduce-only zostają w arkuszu i mogą wypełnić się później. | Po czasie oczekiwania anulować niewypełniony limit i domknąć market; dla SL zawsze market. |
| 13 | wysoki | 3963–3966 vs 3934–3946 | Trailing dla SHORT: \`new_sl = max(new_sl, entry + 0.5%)\` — SL shorta nigdy nie schodzi poniżej entry +0.5%, więc trailing **nie zabezpiecza zysku** na shortach (tylko ogranicza stratę). Asymetria względem longów. | Dla shortów po breakeven pozwolić SL zejść poniżej wejścia (lustrzanie do longów). |
| 14 | średni | 2953–2964 | W ścieżce legacy po fillu TP/SL/TP1 są liczone od globalnych \`FIXED_*\`/\`TP1_DISTANCE_PCT\`, nadpisując wartości per symbol z 2676–2685. | Używać \`symbol_*_pct\`. |
| 15 | średni | 1837–1851, 2204–2219 | Adopcja używa globalnych \`FIXED_SL_PCT\`/\`FIXED_TP_PCT\` (0.012/0.035), a nie parametrów per symbol/klasę ani adaptacyjnych SL z trailingu. | Używać tej samej funkcji parametrów co przy otwarciu; zachowywać istniejące zlecenia SL. |
| 16 | średni | adaptive_universe.py:844–847, live_bot_v20.py:3358–3361 | Świece mają klucz \`"vol"\`, a scorer i detektor reżimu czytają \`"volume"\` → ocena wolumenu zawsze neutralna (60), \`vol_ratio\`=1 → reżim BREAKOUT nigdy. | Ujednolicić klucz. |
| 17 | średni | adaptive_universe.py:481, 1029, 268, 288, 306 | \`update_capital\`, \`update_correlations\`, \`adjust_for_volatility\`, \`adjust_for_volume\`, \`calculate_atr_based_sl\` nie są wywoływane — martwy kod; kapitał allocatora = equity ze startu; korelacje stałe. | Podłączyć lub usunąć. |
| 18 | średni | 3190, adaptive sizing | W ścieżce adaptacyjnej brak kontroli \`PER_TRADE_MAX_USD\`, brak weryfikacji pozycji przed transakcją, brak filtra poślizgu, brak zapisu \`entry_order\` — są tylko w legacy. | Przenieść kontrole do wspólnej funkcji wejścia. |
| 19 | średni | 3132–3147 | Filtr kosztów używa stałych (\`min(PER_TRADE_MAX, MIN_POSITION_SIZE*2)\`, TP1 0.8% × 50%), niezależnych od symbolu i realnej wielkości — w praktyce nie blokuje (koszt ≈ 0.18 vs 30% z 0.4% × notional). Nie uwzględnia реального kosztu round-trip ~0.1% + spread. | Liczyć koszt względem oczekiwanego zysku dla faktycznego TP/SL i notional. |
| 20 | średni | 3290, 4171, 4039, 3448 | PnL zamknięć liczony z ostatniej ceny tickera, bez ceny fill i (poza 3448) bez opłat; część wyjść TP1 nie ma zapisanego PnL. Dane wynikowe w DB są niepełne i obciążone błędem. | Zapisywać cenę fill i opłaty z odpowiedzi/historii transakcji. |
| 21 | średni | 2416, 2540 | Sygnały liczone na bieżącej, niezamkniętej świecy 1m — sygnał może zniknąć w trakcie minuty; dużo szumu. | Używać ostatniej zamkniętej świecy; rozważyć 5m/15m. |
| 22 | średni | 1976–1982, 2109, 4243 | Podejrzane equity < 10 USD zastępowane \`SESSION_BUDGET_USD\` — ukrywa realnie niskie saldo i może zawyżyć sizing/wyłączyć kontrolę drawdownu. | Rozróżniać błąd API od realnego salda; przy błędzie nie otwierać pozycji. |
| 23 | średni | live_dashboard_runner.py:144, 736–738 | Runner: \`TESTNET\` domyślnie \`true\` (bot: \`false\`); \`DB_PATH\` domyślnie \`journal.sqlite\`; ledger czyta tylko \`close/native_close/algo_close\`, pomija \`reconcile_close\` i \`open_adaptive\`. Możliwe puste/nieaktualne dane — prawdopodobna przyczyna problemów dashboardu (do potwierdzenia). | Wspólna konfiguracja ścieżek DB; pełna lista rodzajów zamknięć. |
| 24 | średni | live_dashboard_runner.py:161–175 | Equity w runnerze liczone z \`total.USD\`, nie z \`flex.portfolioValue\` — przy koncie multi-collateral (ALGO/XLM/XRP) pokaże 0. | Czytać \`flex.portfolioValue\` jak bot. |
| 25 | średni | live_control_api.py:23, 249, 175–227 | API sterujące nasłuchuje na 0.0.0.0, bez uwierzytelnienia, CORS dla wszystkich — każdy w sieci może wywołać emergency/stop. | Nasłuch na 127.0.0.1 + token; ograniczyć CORS. |
| 26 | średni | \`.env.example\`:35 | Plik przykładowy zawiera prawdziwie wyglądające hasło FTP (oraz użytkownika/host). Trafił do repozytorium git. | Zmienić hasło FTP, wyczyścić przykład, rozważyć usunięcie z historii przed pushem. |
| 27 | niski | live_dashboard_runner.py:344 | FTP bez TLS — dane logowania idą jawnie (produkcja: \`FTP_USE_TLS=false\`). | FTPS lub SFTP. |
| 28 | niski | 71–72 | Przy każdym restarcie powstaje nowy \`*_pid<PID>.log\` — narastająca liczba plików. | Rotacja logów (\`RotatingFileHandler\`). |
| 29 | niski | 493–535, 420–438 | \`timeout_wrapper\` (oznaczony jako deprecated) i \`db_transact\` nieużywane. | Usunąć. |
| 30 | niski | fix_dashboard.py:544 | \`fix_css_improvements\` niezdefiniowane (ruff F821) — skrypt wywali się przy uruchomieniu. | Naprawić lub usunąć skrypt. |
| 31 | niski | run_*_loop.bat | Restart bez limitu i bez backoffu; przy trwałym błędzie (np. zła konfiguracja) nieskończona pętla restartów. | Backoff i limit; alert. |

### 4.1 Wyniki lintera (ruff 0.17.7, pyflakes — zgodnie)
Wszystkie pliki kompilują się (\`py_compile\`). \`ruff check --select E9,F,B,PLE\`: 64 uwagi, żadna nie jest błędem składni.
- \`fix_dashboard.py:544\` — F821 niezdefiniowana nazwa \`fix_css_improvements\` (jedyny realny błąd).
- \`live_bot_v20.py:36\` i \`:116\` — F811 podwójny import \`threading\` / \`os\`.
- \`live_bot_v20.py:57–59\` — F401 nieużywane importy z \`adaptive_universe\`.
- \`live_bot_v20.py:44\` — F841 nieużywana zmienna \`e\`.
- \`live_dashboard_runner.py:7\` — SyntaxWarning: nieprawidłowa sekwencja \`\\.\` w docstringu.
- Pozostałe: F541 (f-string bez pól), B007, nieużywane importy w skryptach pomocniczych.
- Linter **nie wykrywa** błędów logicznych z tabeli powyżej (np. niezainicjalizowane \`self.session_pnl\`) — potrzebne są testy i analiza typów.

---

## 5. Czego brakuje do bazowego pomiaru i jakie metryki śledzić

**Brakujące dane lokalne:** produkcyjna baza \`adaptive_trades.sqlite\`, pełne logi \`live_bot.log\` (jest tylko 47 linii z 18.01.2026), historia wersji bota/konfiguracji w czasie. Tabela \`events\` nie ma identyfikatora transakcji łączącego otwarcie z zamknięciem, ceny wyjścia, opłat, funding, powodu wyjścia, MAE/MFE ani czasu trwania. Rodzaje zdarzeń zamknięcia są rozproszone (\`close\`, \`reconcile_close\`, \`native_tp\`, \`native_sl\`, \`tp1_partial\`…), a część PnL jest szacowana.

**Metryki docelowe:** liczba transakcji, win rate, profit factor, expectancy netto po opłatach i funding, PnL netto, max drawdown (USD i %), Sharpe/Sortino (dzienne), średni czas trzymania, transakcje/dzień, udział opłat w wyniku, MAE/MFE, rozkład powodów wyjścia, wyniki per symbol/kierunek/godzina/reżim, poślizg wejścia/wyjścia, uptime i liczba restartów, liczba błędów API na godzinę.

**Jak to zapisywać:**
- Nowa tabela \`trades\` (jeden wiersz na round-trip): \`trade_id, symbol, side, qty, entry_ts, exit_ts, entry_px, exit_px, gross_pnl, fees, funding, net_pnl, exit_reason, mfe_pct, mae_pct, signal_score, regime, config_version\`.
- Tabela \`equity_snapshots\` (co minutę: equity, unrealized, liczba pozycji) do drawdown i Sharpe.
- Tabela \`system_events\` (start/stop/restart/wyjątek/błąd API) do uptime i error rate.
- Uzupełniająco: okresowy odczyt account log z Kraken (jak w \`tools/fetch_account_baseline.py\`) jako źródło prawdy do uzgadniania.

---

## 6. Proponowane pierwsze zadania

1. **Poprawić dopasowanie sygnału do symbolu w ścieżce adaptacyjnej (ustalenie 1).**
   Cel: każda transakcja realizuje sygnał tego samego symbolu i kierunku. Hipoteza: część strat wynika z wejść na podstawie cudzego sygnału. Zakres: \`_try_open_adaptive\` + \`get_next_trade\`, testy jednostkowe z atrapą kolejki. Metryka sukcesu: 100% zgodności symbol/strona w testach i logach replay. Koszt: 0.5–1 dzień. Kryterium odrzucenia: jeśli logi/dane pokażą, że kolejka nigdy nie zawiera sygnału innego symbolu w momencie wykonania.
2. **Uodpornić reconcile i ujednolicić księgowanie zamknięć (ustalenia 2, 3, 4).**
   Cel: poprawny stan pozycji i liczników ryzyka. Hipoteza: błędne księgowanie zniekształca loss-guard i statystyki. Zakres: \`manage\`, \`close_all\`, reconcile, testy z atrapą giełdy. Metryka: zero fałszywych „reconcile_close” przy symulowanym błędzie API; \`pnl_today\` zgodne z sumą transakcji. Koszt: 1–2 dni. Kryterium odrzucenia: testy wykażą brak rozbieżności w obecnej wersji.
3. **Pełny dziennik transakcji i metryki (sekcja 5).**
   Cel: wiarygodny, ciągły pomiar wyników netto. Hipoteza: bez danych per transakcja nie da się ocenić zmian. Zakres: nowe tabele, zapis fill/opłat/powodu wyjścia, skrypt raportu. Metryka: zgodność sumy net_pnl z account log Kraken (±1%). Koszt: 1–2 dni. Kryterium odrzucenia: brak możliwości zapisania danych bez ryzyka dla handlu.
4. **Analiza kosztów i mikro-transakcji.**
   Cel: ustalić, ile wyniku zjadają opłaty i bardzo krótkie transakcje. Hipoteza: opłaty (162 USD) i transakcje < 1 min (275) są głównym źródłem straty. Zakres: analiza offline \`round_trips.csv\`, bez zmian w bocie. Metryka: raport PnL brutto/netto wg czasu trzymania, symbolu, kierunku. Koszt: 0.5 dnia. Kryterium odrzucenia: jeśli opłaty okażą się < 10% straty.
5. **Backtest/replay strategii na świecach 1m/5m z opłatami.**
   Cel: sprawdzić przewagę sygnału po kosztach przed zmianami parametrów. Hipoteza: sygnał EMA/RSI na 1m nie ma przewagi po kosztach. Zakres: offline'owy silnik na publicznych danych OHLCV, odwzorowanie SL/TP/trailingu. Metryka: expectancy netto i PF w okresie out-of-sample. Koszt: 2–4 dni. Kryterium odrzucenia: brak danych lub brak zgodności odtworzonych transakcji z historią konta.

Żadna zmiana nie trafia na produkcję bez testów i akceptacji właściciela.

---

## 7. Baseline — rzeczywiste wyniki konta (odczyt read-only, 15.12.2026 ok. 19:41–19:44 czasu Amsterdam)

Źródło: Kraken Futures account log (pełny, 9025 wpisów, id 1..9025), saldo, pozycje, zlecenia. Skrypty: \`tools/fetch_account_baseline.py\` (z blokadą metod składania/anulowania/edycji zleceń i ustawiania dźwigni oraz białą listą ścieżek GET), \`tools/analyze_baseline.py\`. Surowe dane: \`data/\` (gitignored).
Uwaga: \`fetch_my_trades\` zwrócił tylko 100 ostatnich fillów, dlatego round-tripy odtworzono z pełnego account logu (pozycja liczona z „position legs”).

### 7.1 Stan bieżący
- **Otwarte pozycje: 0. Otwarte zlecenia: 0.**
- Wartość portfela (flex \`portfolioValue\`): **734.70 USD**; wartość zabezpieczenia / dostępny margin: 669.71 USD; niezrealizowany PnL: 0.
- Zabezpieczenie trzymane w krypto: ALGO 2958.58 (≈292 USD), XLM 2295.26 (≈273 USD), XRP 226.16 (≈170 USD) — wynik konta w USD zależy też od kursu tych aktywów.
- Ostatni fill: 11.10.2026 21:02 (czas Amsterdam). Od tego czasu brak transakcji.

### 7.2 Wyniki całości (17.11.2025 – 11.10.2026)
| Metryka | Wartość |
|---|---|
| Fille (wykonania) | 2855 |
| Transakcje round-trip (od otwarcia do pełnego zamknięcia) | **965** |
| Win rate (netto > 0) | **28.6%** (276 wygranych / 689 przegranych) |
| PnL brutto (zrealizowany) | −41.19 USD |
| Opłaty | 162.38 USD (≈0.047% obrotu) |
| Funding | −0.47 USD |
| **PnL netto po opłatach i funding** | **−204.04 USD** |
| Profit factor (netto) | **0.609** |
| Expectancy na transakcję (netto) | **−0.211 USD** |
| Średnia wygrana / średnia przegrana | +1.15 / −0.76 USD |
| Max drawdown (krzywa zamkniętych transakcji) | 215.71 USD |
| Najdłuższa seria strat | 54 transakcje |
| Średni / mediana czasu trzymania | 88.7 min / 15.2 min |
| Transakcje trwające < 1 min | 275 (ich łączny wynik netto −20.99 USD) |
| Transakcje/dzień | 2.94 na dzień kalendarzowy okresu; 14.85 na dzień z handlem (65 dni aktywnych) |
| Sharpe / Sortino (dzienne, dni aktywne, annualizowane) | −5.70 / −6.58 |
| Long / Short | long: 476 trans., WR 26.1%, netto −174.47 USD, PF 0.46 · short: 489 trans., WR 31.1%, netto −29.10 USD, PF 0.85 |
| Średni nominał wejścia | 191.49 USD |

### 7.3 Per symbol
| Kontrakt | Trans. | Win rate | PnL brutto | Opłaty | PnL netto | PF | Expectancy |
|---|---|---|---|---|---|---|---|
| ETH | 175 | 34.3% | +35.12 | 45.95 | −10.82 | 0.905 | −0.062 |
| ADA | 122 | 39.3% | +7.28 | 25.35 | −18.09 | 0.743 | −0.148 |
| LINK | 113 | 26.5% | −1.08 | 14.65 | −15.74 | 0.656 | −0.139 |
| XRP | 111 | 25.2% | +17.63 | 17.13 | **+0.50** | 1.014 | +0.005 |
| SOL | 95 | 10.5% | −12.25 | 13.15 | −25.40 | 0.246 | −0.267 |
| DOT | 93 | 30.1% | −15.24 | 17.81 | −33.01 | 0.412 | −0.355 |
| BTC | 65 | 38.5% | +1.92 | 11.06 | −9.13 | 0.662 | −0.141 |
| AVAX | 60 | 28.3% | −28.35 | 4.66 | −33.02 | 0.209 | −0.550 |
| LTC | 46 | 10.9% | −9.69 | 4.79 | −14.49 | 0.464 | −0.315 |
| ATOM | 33 | 30.3% | −12.97 | 2.22 | −15.17 | 0.121 | −0.460 |
| DOGE | 32 | 25.0% | −20.60 | 3.40 | −24.01 | 0.407 | −0.750 |
| AAVE | 9 | 33.3% | −1.95 | 1.06 | −3.01 | 0.643 | −0.334 |
| UNI | 9 | 22.2% | −1.62 | 1.05 | −2.68 | 0.211 | −0.298 |
| FIL | 1 | 100% | +0.38 | 0.04 | +0.33 | — | +0.334 |
| SUSHI | 1 | 100% | +0.20 | 0.06 | +0.15 | — | +0.147 |

### 7.4 Per miesiąc (wg daty zamknięcia)
| Miesiąc | Trans. | Win rate | PnL netto | PF | Mediana trzymania |
|---|---|---|---|---|---|
| 2025-11 | 336 | 19.4% | −14.03 | 0.747 | 0.8 min |
| 2025-12 | 80 | 45.0% | −15.67 | 0.556 | 87.9 min |
| 2026-01 | 138 | 31.2% | **+5.91** | 1.058 | 180.3 min |
| 2026-03 | 16 | 25.0% | −6.40 | 0.599 | 232.2 min |
| 2026-04 | 137 | 40.9% | −91.89 | 0.551 | 58.6 min |
| 2026-05 | 184 | 30.4% | −56.53 | 0.280 | 6.4 min |
| 2026-10 | 74 | 21.6% | −24.97 | 0.117 | 8.0 min |

Brak transakcji w lutym i od czerwca do września 2026 oraz po 11.10.2026.

### 7.5 Wnioski z baseline
- Strategia w badanym okresie **nie ma przewagi po kosztach**: brutto −41 USD, a opłaty 162 USD zamieniają to w −204 USD. Jedynie styczeń 2026 był na plusie.
- Longi odpowiadają za większość straty (−174 USD z −204 USD).
- Dużo bardzo krótkich transakcji (275 < 1 min), szczególnie w listopadzie 2025.
- Nie da się przypisać transakcji do wersji bota ani oddzielić transakcji ręcznych — brak lokalnej bazy produkcyjnej i logów.
- Drawdown liczony na zamkniętych transakcjach; nie uwzględnia zmian wartości zabezpieczenia w ALGO/XLM/XRP.
