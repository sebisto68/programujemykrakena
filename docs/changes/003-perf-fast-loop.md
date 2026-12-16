# 003 perf/fast-loop: krótsza iteracja pętli głównej

- **Cel:** mediana czasu iteracji (bez sleep) <= 20 s (było ok. 40-68 s przy POLL_SECONDS=15).
- **Hipoteza:** iterację zjadają sekwencyjne, zdublowane wywołania API (ccxt rateLimit 600 ms/wywołanie).
- **Zakres:** tylko pobieranie danych i pomiar czasu. Bez zmian w sygnałach, ryzyku, sizingu i logice zleceń.
- **Metryka sukcesu:** mediana iteracji <= 20 s, mniej ostrzeżeń "Slow iteration", brak nowych błędów API / rate limitów.
- **Koszt:** ok. 230 linii w LIVE/live_bot_v20.py + 16 testów.
- **Kryterium odrzucenia:** poprawa < 30% albo więcej błędów API / rate limitów -> rollback (PERF_CACHE_ENABLED=false w .env albo przywrócenie backupu).

## Profil przed (tools/perf_harness.py, Mac, prawdziwe publiczne API, prywatne wywołania zastubowane, 0 pozycji, 13 symboli)
| wywołanie | liczba/iterację | czas |
|---|---|---|
| fetch_ticker | 60 | 32,6 s |
| fetch_ohlcv | 36 | 22,3 s |
| fetch_balance | 14 | 11,3 s |
| fetch_positions | 2 | 1,5 s |
| **razem** | 112 | **67,7 s** |

Przyczyna: dla każdego symbolu ten sam ticker 4x (volume, last price, est_atr, spread), OHLCV 60 świec 2x + 10 świec 1x, fetch_balance w can_open_more() dla każdego symbolu.

## Zmiany
- CachedExchangeProxy (owija ccxt w Exchange.x): ticker -> jeden fetch_tickers() na iterację; OHLCV -> jeden fetch na (symbol, tf) na iterację, mniejsze limity wycinane dokładnie jak okno ccxt; fetch_balance -> raz na iterację (TTL 10 s). Pozostałe wywołania (pozycje, zlecenia, my_trades) delegowane 1:1, bez cache. Każde create_/cancel_/edit_ czyści cache.
- Dane rynkowe mają timeout 10 s (PERF_MD_TIMEOUT_MS); wywołania prywatne / zlecenia zachowują 30 s (krótszy timeout przy zleceniach groziłby duplikatem przez retry).
- manage() (SL/TP/trailing) zawsze dostaje świeże ceny (cache tickerów czyszczony przed manage()).
- create_reduce_market (smart limit) używa surowego ccxt -> zawsze świeży bid/ask.
- Log "PERF iter" co 10 iteracji lub gdy > 20 s: czas, mediana, liczba wywołań i trafień cache.
- Wyłącznik: PERF_CACHE_ENABLED=false.

## Profil po (ten sam harness)
13-15 wywołań, 9,4-11,8 s na iterację (-83%).
