# Interference check: td-bot vs live_bot_v20 (15.12.2026)

Findings from live_bot_v20.py (the owner's bot):
1. **Adopts ANY position on the account, any symbol.** adopt_positions() (startup, line ~2156) and the
   reconcile pass every cycle (line ~4058-4148) call fetch_positions() with NO symbol filter and auto-adopt
   every "orphan" position via adopt_exchange_position(). The comment says so explicitly: "MUST adopt ALL
   existing positions (ignore blacklist!)". The reconcile auto-adopt is NOT gated by ADOPT_EXTERNAL_POSITIONS.
2. On adoption in BRACKET_MODE=algo it **cancels all reduce-only orders on that symbol** (i.e. td-bot's SL/TP),
   places its own SL (1.x% fixed) and manages/trails/partially closes the position with its own logic.
3. If it already holds MAX_OPEN_POSITIONS (3), an adopted orphan is **force-closed at market**.
4. It has no cancel_all / close_all-on-account call; close_all(pid) and emergency_shutdown() act only on positions
   it tracks — but every td-bot position becomes "tracked" after adoption, so this does not help.
5. Its drawdown guard (MAX_DRAWDOWN_PCT=0.12 from peak) uses ACCOUNT equity -> td-bot losses count against it
   and could trigger its emergency_shutdown (which closes all positions it tracks).

Conclusion: there is no symbol choice that keeps td-bot positions out of its reach. **td-bot must not trade live
on the same account until one of these changes is made** (owner's decision):
- A (best): separate Kraken Futures sub-account with its own API key for td-bot. Full isolation, also separates
  the equity drawdown guards.
- B: change live_bot_v20 so it only adopts/reconciles symbols in its own universe (self.ex.symbols) and never
  touches orders whose cliOrdId starts with "tdb-". Then td-bot trades only symbols outside his universe.
  Remaining risk: his drawdown guard still sees td-bot losses (td-bot kill switch -30 USD ~ 4% of equity).
