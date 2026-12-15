# 🚀 INSTRUKCJA URUCHOMIENIA BOTA LIVE

## ⚠️ UWAGA: TO JEST HANDEL NA ŻYWYM KONCIE!

## Krok 1: Uzupełnij klucze API

Edytuj plik `LIVE\.env` i wpisz swoje klucze do Kraken Futures LIVE:

```
KRAKENF_API_KEY=twój_klucz_api
KRAKENF_SECRET=twój_secret
```

## Krok 2: Sprawdź limity

Domyślne ustawienia (bezpieczne na start):
- `SESSION_BUDGET_USD=50` - maksymalnie $50 na sesję
- `PER_TRADE_MAX_USD=10` - maksymalnie $10 na transakcję
- `LEVERAGE=5` - dźwignia 5x
- `MAX_POSITIONS=2` - maksymalnie 2 pozycje jednocześnie

**Możesz zmienić w pliku `.env` przed uruchomieniem.**

## Krok 3: Uruchom system LIVE

Kliknij dwukrotnie:
```
LIVE\start_live.bat
```

Otworzy się 4 okna:
1. **LIVE Control API** (port 5002)
2. **LIVE Bot v20** (główny bot handlujący)
3. **LIVE Dashboard Runner** (publikuje dane do dashboardu)
4. **Okno BAT** (pokaż status)

## Krok 4: Monitoruj dashboard

1. Otwórz: https://www.nathub.nl/
2. **Kliknij przycisk "💰 LIVE (PRODUKCJA)"** w górnej części strony
3. Zobaczysz dane z live bota

## Przełączanie między DEMO i LIVE

Dashboard zapamiętuje wybrany tryb. Kliknij:
- **📊 DEMO (TESTNET)** - żeby zobaczyć dane z testów
- **💰 LIVE (PRODUKCJA)** - żeby zobaczyć live trading

Oba boty mogą działać jednocześnie!

## Zatrzymanie systemu LIVE

### Opcja 1: Zamknij okna
Zamknij wszystkie 3 okna Python (Control API, Bot, Runner)

### Opcja 2: Komenda
```
taskkill /F /FI "WINDOWTITLE eq LIVE*"
```

### Opcja 3: Panel kontrolny (jeśli jesteś na localhost)
1. Otwórz http://localhost:5002
2. Kliknij **STOP BOT**

## Pliki LIVE

- `live_journal.db` - baza danych z transakcjami LIVE
- `live_bot.log` - logi bota LIVE
- `bot_status.json` - status bota (lokalny)
- `.env` - konfiguracja LIVE

## Pliki na FTP (dashboard)

Bot LIVE publikuje osobne pliki:
- `events_live.json`
- `bot_status_live.json`
- `ledger_live.json`
- `logs_live.json`
- `status_live.json`
- `open_orders_live.json`

Bot DEMO publikuje pliki bez `_live`:
- `events.json`
- `bot_status.json`
- itd.

## Bezpieczeństwo

✅ **Ustawione zabezpieczenia:**
- Max drawdown 10%
- Loss guard po 3 stratach
- Stop loss na każdej pozycji
- Take profit na każdej pozycji
- Leverage ograniczone do 5x
- Max 2 pozycje jednocześnie

⚠️ **Pamiętaj:**
- Start z małym kapitałem ($50)
- Monitoruj pierwsze 24h
- Sprawdzaj logi regularnie
- Nie zostawiaj bez nadzoru przez długi czas

## Emergency Stop

W razie problemów:
1. **Dashboard:** Kliknij 🚨 EMERGENCY STOP (jeśli jesteś na localhost)
2. **Plik:** Stwórz plik `EMERGENCY_STOP.txt` w katalogu `LIVE\`
3. **Terminal:** Zamknij okno z botem

Bot zamknie wszystkie pozycje i zatrzyma się.

## Wsparcie

W razie problemów sprawdź:
1. `live_bot.log` - logi bota
2. F12 Console na dashboardzie - błędy JavaScript
3. Czy klucze API są poprawne
4. Czy masz środki na koncie Kraken Futures

---

**POWODZENIA! 🚀💰**
