"""Shared pytest setup.

Imports LIVE/live_bot_v20.py WITHOUT touching the real LIVE/.env (python-dotenv is
stubbed) and with logs redirected to a temp dir. No network: ccxt is imported but
never instantiated; all exchange access goes through fake objects.
"""
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIVE = os.path.join(ROOT, "LIVE")
if LIVE not in sys.path:
    sys.path.insert(0, LIVE)

# Never load real keys from LIVE/.env during tests.
_fake_dotenv = types.ModuleType("dotenv")
_fake_dotenv.load_dotenv = lambda *a, **k: False
sys.modules["dotenv"] = _fake_dotenv

_tmp = tempfile.mkdtemp(prefix="botlogs_")
os.environ["BOT_LOG_FILE"] = os.path.join(_tmp, "bot.log")
for _k in ("KRAKENF_API_KEY", "KRAKENF_SECRET", "FTP_PASSWORD"):
    os.environ.pop(_k, None)
