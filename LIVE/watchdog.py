#!/usr/bin/env python3
"""External watchdog for live_bot_v20.py (runs alongside run_bot_loop.sh).

Checks heartbeat freshness strictly from bot_status.json (timestamp / last_heartbeat /
iteration_count / mtime) and/or the newest bot log file mtime — NEVER from SQLite DB
heartbeats (which are only logged while positions are open).

Safety guarantees (QRM-7 hardened):
- Strict process matching: escaped pattern, excludes py_compile/pytest/-c/linters,
  and verifies process cwd or script path is inside work_dir.
- Startup grace computed from bot.pid mtime AND/OR OS process start time (robust even
  when bot.pid is absent).
- Cooldown persisted to watchdog_state.json across watchdog restarts.
- Kills ONLY the hung live_bot_v20.py process (SIGTERM, then SIGKILL after grace).
- Never spawns a second instance, never closes positions, never touches orders.
"""
import argparse
import datetime as dt
import glob as glob_mod
import json
import logging
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple


EXCLUDED_CMD_TOKENS = (
    "py_compile",
    "pytest",
    "unittest",
    "ruff",
    "flake8",
    "mypy",
)


@dataclass
class WatchdogConfig:
    work_dir: str
    status_file: str
    log_glob: str
    pid_file: str
    stop_file: str
    alert_file: str
    watchdog_log: str
    state_file: str = ""
    check_interval_sec: int = 60
    max_stale_sec: int = 600
    startup_grace_sec: int = 180
    cooldown_sec: int = 300
    kill_grace_sec: int = 15
    process_pattern: str = "live_bot_v20.py"

    def __post_init__(self) -> None:
        if not self.state_file:
            self.state_file = os.path.join(self.work_dir, "logs", "watchdog_state.json")


def config_from_env(work_dir: Optional[str] = None) -> WatchdogConfig:
    base = os.path.abspath(work_dir or os.getenv("WATCHDOG_DIR") or os.getcwd())
    return WatchdogConfig(
        work_dir=base,
        status_file=os.getenv("WATCHDOG_STATUS_FILE", os.path.join(base, "bot_status.json")),
        log_glob=os.getenv("WATCHDOG_LOG_GLOB", os.path.join(base, "logs", "bot_stdout_*.log")),
        pid_file=os.getenv("WATCHDOG_PID_FILE", os.path.join(base, "bot.pid")),
        stop_file=os.getenv("WATCHDOG_STOP_FILE", os.path.join(base, "STOP_LOOP")),
        alert_file=os.getenv("WATCHDOG_ALERT_FILE", os.path.join(base, "logs", "watchdog_alerts.jsonl")),
        watchdog_log=os.getenv("WATCHDOG_LOG_FILE", os.path.join(base, "logs", "watchdog.log")),
        state_file=os.getenv("WATCHDOG_STATE_FILE", os.path.join(base, "logs", "watchdog_state.json")),
        check_interval_sec=int(os.getenv("WATCHDOG_INTERVAL_SEC", "60")),
        max_stale_sec=int(os.getenv("WATCHDOG_MAX_STALE_SEC", "600")),
        startup_grace_sec=int(os.getenv("WATCHDOG_STARTUP_GRACE_SEC", "180")),
        cooldown_sec=int(os.getenv("WATCHDOG_COOLDOWN_SEC", "300")),
        kill_grace_sec=int(os.getenv("WATCHDOG_KILL_GRACE_SEC", "15")),
        process_pattern=os.getenv("WATCHDOG_PROCESS_PATTERN", "live_bot_v20.py"),
    )


def _is_within_dir(path: str, work_dir: str) -> bool:
    if not path or not work_dir:
        return False
    try:
        real_p = os.path.realpath(path)
        real_w = os.path.realpath(work_dir)
        return os.path.commonpath([real_p, real_w]) == real_w
    except ValueError:
        return False


def is_matching_bot_process(
    cmdline: str,
    cwd: Optional[str],
    work_dir: str,
    process_pattern: str = "live_bot_v20.py",
) -> bool:
    """Strictly verify that a process is the real live_bot_v20.py running inside work_dir."""
    if not cmdline or not cmdline.strip():
        return False
    try:
        tokens = shlex.split(cmdline)
    except ValueError:
        tokens = cmdline.split()
    if not tokens:
        return False

    exe_name = os.path.basename(tokens[0]).lower()
    if not exe_name.startswith("python"):
        return False

    # Exclude python -c / -m py_compile / pytest / linters
    for i, tok in enumerate(tokens[1:], start=1):
        low = tok.lower()
        if low in ("-c", "-m"):
            if low == "-c":
                return False
            if i + 1 < len(tokens):
                mod = tokens[i + 1].lower()
                if any(ex in mod for ex in EXCLUDED_CMD_TOKENS):
                    return False
        base_tok = os.path.basename(low)
        if any(ex == base_tok or ex in base_tok for ex in EXCLUDED_CMD_TOKENS):
            return False

    # Must match escaped process_pattern as a script argument (not arbitrary substring)
    escaped_pat = re.escape(process_pattern)
    script_token: Optional[str] = None
    for tok in tokens[1:]:
        if tok.startswith("-"):
            continue
        if re.search(rf"(?:^|/){escaped_pat}$", tok):
            script_token = tok
            break
    if script_token is None:
        return False

    # Verify process cwd is inside work_dir (and if script is absolute, also verify its path)
    cwd_ok = bool(cwd and _is_within_dir(cwd, work_dir))
    if os.path.isabs(script_token):
        script_ok = _is_within_dir(script_token, work_dir)
        return script_ok and (cwd is None or cwd_ok)
    return cwd_ok


def _parse_status_file(status_file: str) -> Tuple[Optional[float], Optional[int], str]:
    """Return (latest_ts, iteration_count, source_label) from bot_status.json."""
    if not status_file or not os.path.isfile(status_file):
        return None, None, "status_missing"
    mtime = os.path.getmtime(status_file)
    iteration_count: Optional[int] = None
    best_ts: float = mtime
    source = "bot_status.json:mtime"
    try:
        with open(status_file, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            if isinstance(data.get("iteration_count"), (int, float)):
                iteration_count = int(data["iteration_count"])
            ts_val = data.get("timestamp")
            if isinstance(ts_val, (int, float)) and ts_val > 0:
                best_ts = max(best_ts, float(ts_val))
                source = "bot_status.json:timestamp"
            hb_str = data.get("last_heartbeat")
            if isinstance(hb_str, str) and hb_str.strip():
                try:
                    parsed = dt.datetime.strptime(hb_str.strip(), "%Y-%m-%d %H:%M:%S").replace(
                        tzinfo=dt.timezone.utc
                    )
                    hb_ts = parsed.timestamp()
                    if hb_ts > best_ts:
                        best_ts = hb_ts
                        source = "bot_status.json:last_heartbeat"
                except ValueError:
                    pass
    except Exception:
        pass
    return best_ts, iteration_count, source


def _latest_log_mtime(log_glob: str, work_dir: str) -> Tuple[Optional[float], str]:
    """Return (mtime, path) of the newest matching bot log file (bot_stdout_*.log or bot.log)."""
    candidates: List[str] = []
    if log_glob:
        candidates.extend(glob_mod.glob(log_glob))
    fallback_log = os.path.join(work_dir, "bot.log")
    if os.path.isfile(fallback_log):
        candidates.append(fallback_log)
    best_ts: Optional[float] = None
    best_path = ""
    for path in candidates:
        try:
            mt = os.path.getmtime(path)
            if best_ts is None or mt > best_ts:
                best_ts = mt
                best_path = path
        except OSError:
            continue
    return best_ts, (f"log:{os.path.basename(best_path)}" if best_path else "log_missing")


def get_freshest_heartbeat(cfg: WatchdogConfig) -> Tuple[Optional[float], str, Optional[int]]:
    """Inspect bot_status.json and bot log mtime (never SQLite DB) and return freshest timestamp."""
    st_ts, iters, st_src = _parse_status_file(cfg.status_file)
    log_ts, log_src = _latest_log_mtime(cfg.log_glob, cfg.work_dir)

    candidates: List[Tuple[float, str]] = []
    if st_ts is not None:
        candidates.append((st_ts, st_src))
    if log_ts is not None:
        candidates.append((log_ts, log_src))

    if not candidates:
        return None, "none", iters
    best_ts, best_src = max(candidates, key=lambda x: x[0])
    return best_ts, best_src, iters


def _default_pid_cmdline(pid: int) -> str:
    try:
        out = subprocess.check_output(
            ["ps", "-p", str(pid), "-o", "args="],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )
        return out.strip()
    except Exception:
        return ""


def _default_pid_cwd(pid: int) -> Optional[str]:
    proc_cwd = f"/proc/{pid}/cwd"
    if os.path.exists(proc_cwd):
        try:
            return os.readlink(proc_cwd)
        except OSError:
            pass
    # macOS fallback via lsof
    try:
        out = subprocess.check_output(
            ["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )
        for line in out.splitlines():
            if line.startswith("n"):
                return line[1:].strip()
    except Exception:
        pass
    return None


def _default_pid_start_time(pid: int) -> Optional[float]:
    """Return process start timestamp (epoch seconds) using ps etimes/lstart."""
    try:
        out = subprocess.check_output(
            ["ps", "-p", str(pid), "-o", "etimes="],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).strip()
        if out.isdigit():
            return time.time() - float(int(out))
    except Exception:
        pass
    try:
        out = subprocess.check_output(
            ["ps", "-p", str(pid), "-o", "lstart="],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).strip()
        if out:
            parsed = dt.datetime.strptime(out, "%a %b %d %H:%M:%S %Y")
            return parsed.timestamp()
    except Exception:
        pass
    return None


def _default_find_bot_pids(pattern: str) -> List[int]:
    try:
        escaped = re.escape(pattern)
        out = subprocess.check_output(
            ["pgrep", "-f", f"python[^ ]* .*{escaped}"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )
        pids = []
        for line in out.splitlines():
            line = line.strip()
            if line.isdigit():
                pid = int(line)
                if pid != os.getpid():
                    pids.append(pid)
        return pids
    except Exception:
        return []


def _default_pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class BotWatchdog:
    def __init__(
        self,
        cfg: WatchdogConfig,
        *,
        now_fn: Callable[[], float] = time.time,
        sleep_fn: Callable[[float], None] = time.sleep,
        kill_fn: Callable[[int, int], None] = os.kill,
        pid_alive_fn: Callable[[int], bool] = _default_pid_alive,
        pid_cmdline_fn: Callable[[int], str] = _default_pid_cmdline,
        pid_cwd_fn: Callable[[int], Optional[str]] = _default_pid_cwd,
        pid_start_time_fn: Callable[[int], Optional[float]] = _default_pid_start_time,
        find_pids_fn: Callable[[str], List[int]] = _default_find_bot_pids,
        logger: Optional[logging.Logger] = None,
    ):
        self.cfg = cfg
        self.now_fn = now_fn
        self.sleep_fn = sleep_fn
        self.kill_fn = kill_fn
        self.pid_alive_fn = pid_alive_fn
        self.pid_cmdline_fn = pid_cmdline_fn
        self.pid_cwd_fn = pid_cwd_fn
        self.pid_start_time_fn = pid_start_time_fn
        self.find_pids_fn = find_pids_fn
        self.log = logger or logging.getLogger("v20.watchdog")
        self.last_kill_ts: float = self._load_last_kill_ts()
        self.last_iteration_count: Optional[int] = None

    def _load_last_kill_ts(self) -> float:
        if not self.cfg.state_file or not os.path.isfile(self.cfg.state_file):
            return 0.0
        try:
            with open(self.cfg.state_file, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("last_kill_ts"), (int, float)):
                return float(data["last_kill_ts"])
        except Exception:
            pass
        return 0.0

    def _save_last_kill_ts(self, ts: float) -> None:
        if not self.cfg.state_file:
            return
        try:
            os.makedirs(os.path.dirname(self.cfg.state_file), exist_ok=True)
            tmp = f"{self.cfg.state_file}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"last_kill_ts": float(ts)}, fh)
            os.replace(tmp, self.cfg.state_file)
        except OSError as e:
            self.log.error("Failed to persist watchdog state %s: %s", self.cfg.state_file, e)

    def _pid_matches(self, pid: int) -> bool:
        if pid == os.getpid() or not self.pid_alive_fn(pid):
            return False
        cmd = self.pid_cmdline_fn(pid)
        cwd = self.pid_cwd_fn(pid)
        return is_matching_bot_process(cmd, cwd, self.cfg.work_dir, self.cfg.process_pattern)

    def resolve_target_pid(self) -> Tuple[Optional[int], Optional[float]]:
        """Return (pid, started_ts) for ONLY the live_bot_v20.py process inside work_dir."""
        if self.cfg.pid_file and os.path.isfile(self.cfg.pid_file):
            try:
                raw = open(self.cfg.pid_file, "r", encoding="utf-8").read().strip()
                if raw.isdigit():
                    pid = int(raw)
                    if self._pid_matches(pid):
                        pid_mtime = os.path.getmtime(self.cfg.pid_file)
                        proc_start = self.pid_start_time_fn(pid)
                        started = max(pid_mtime, proc_start) if proc_start is not None else pid_mtime
                        return pid, started
                    elif pid != os.getpid() and self.pid_alive_fn(pid):
                        self.log.warning(
                            "PID %d from %s failed strict match for %s in %s - refusing to target",
                            pid, self.cfg.pid_file, self.cfg.process_pattern, self.cfg.work_dir,
                        )
            except OSError:
                pass

        # Fallback: strict process search
        for pid in self.find_pids_fn(self.cfg.process_pattern):
            if self._pid_matches(pid):
                return pid, self.pid_start_time_fn(pid)
        return None, None

    def _append_alert(self, record: dict) -> None:
        if not self.cfg.alert_file:
            return
        try:
            os.makedirs(os.path.dirname(self.cfg.alert_file), exist_ok=True)
            with open(self.cfg.alert_file, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError as e:
            self.log.error("Failed to write alert file %s: %s", self.cfg.alert_file, e)

    def _terminate_pid(self, pid: int) -> str:
        """Send SIGTERM, wait kill_grace_sec, then SIGKILL only if still alive."""
        try:
            self.kill_fn(pid, signal.SIGTERM)
        except ProcessLookupError:
            return "already_exited"
        except OSError as e:
            self.log.error("Failed to send SIGTERM to PID %d: %s", pid, e)
            return f"sigterm_error:{e}"

        deadline = self.now_fn() + max(0, self.cfg.kill_grace_sec)
        while self.pid_alive_fn(pid) and self.now_fn() < deadline:
            self.sleep_fn(1.0)

        if self.pid_alive_fn(pid):
            try:
                self.kill_fn(pid, signal.SIGKILL)
                return "sigkill"
            except ProcessLookupError:
                return "sigterm"
            except OSError as e:
                self.log.error("Failed to send SIGKILL to PID %d: %s", pid, e)
                return f"sigkill_error:{e}"
        return "sigterm"

    def check_once(self) -> str:
        """Perform one watchdog check. Returns an action status string."""
        now = self.now_fn()

        if self.cfg.stop_file and os.path.exists(self.cfg.stop_file):
            self.log.debug("STOP_LOOP present - watchdog idle")
            return "stopped_by_flag"

        pid, started_ts = self.resolve_target_pid()
        if pid is None:
            self.log.debug("No running %s process found in %s", self.cfg.process_pattern, self.cfg.work_dir)
            return "no_process"

        # Startup grace period (from bot.pid mtime and/or OS process start time)
        if started_ts is not None:
            proc_age = now - started_ts
            if proc_age < self.cfg.startup_grace_sec:
                self.log.debug(
                    "PID %d within startup grace (%.0fs < %ds) - skipping",
                    pid, proc_age, self.cfg.startup_grace_sec,
                )
                return "startup_grace"

        # Cooldown after a previous kill (persisted across watchdog restarts)
        if self.last_kill_ts > 0 and (now - self.last_kill_ts) < self.cfg.cooldown_sec:
            remaining = self.cfg.cooldown_sec - (now - self.last_kill_ts)
            self.log.debug("Watchdog cooldown active (%.0fs remaining)", remaining)
            return "cooldown"

        hb_ts, hb_src, iters = get_freshest_heartbeat(self.cfg)
        if iters is not None:
            self.last_iteration_count = iters

        if hb_ts is None:
            self.log.warning("PID %d running but no bot_status.json or log file found yet", pid)
            return "no_heartbeat_source"

        age_sec = now - hb_ts
        if age_sec <= self.cfg.max_stale_sec:
            self.log.debug(
                "Healthy PID %d: heartbeat age=%.0fs (source=%s, iter=%s)",
                pid, age_sec, hb_src, iters,
            )
            return "healthy"

        # Heartbeat stale -> kill ONLY the hung bot PID (run_bot_loop.sh will restart it)
        self.log.warning(
            "STALE HEARTBEAT: PID %d stale for %.0fs (> %ds, source=%s, iter=%s) -> terminating bot process only",
            pid, age_sec, self.cfg.max_stale_sec, hb_src, iters,
        )
        method = self._terminate_pid(pid)
        self.last_kill_ts = self.now_fn()
        self._save_last_kill_ts(self.last_kill_ts)

        alert = {
            "timestamp_utc": dt.datetime.fromtimestamp(self.last_kill_ts, dt.timezone.utc).isoformat(),
            "event": "watchdog_kill",
            "pid": pid,
            "method": method,
            "stale_sec": round(age_sec, 1),
            "max_stale_sec": self.cfg.max_stale_sec,
            "source": hb_src,
            "iteration_count": iters,
        }
        self._append_alert(alert)
        self.log.warning("Watchdog terminated PID %d via %s; alert logged to %s", pid, method, self.cfg.alert_file)
        return f"killed:{method}"

    def run_forever(self) -> None:
        self.log.info(
            "Watchdog started: dir=%s interval=%ds max_stale=%ds grace=%ds cooldown=%ds",
            self.cfg.work_dir,
            self.cfg.check_interval_sec,
            self.cfg.max_stale_sec,
            self.cfg.startup_grace_sec,
            self.cfg.cooldown_sec,
        )
        while True:
            try:
                self.check_once()
            except Exception as e:
                self.log.exception("Watchdog check failed: %s", e)
            self.sleep_fn(self.cfg.check_interval_sec)


def _setup_logging(log_file: str) -> logging.Logger:
    logger = logging.getLogger("v20.watchdog")
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
    if log_file:
        os.makedirs(os.path.dirname(log_file), exist_ok=True)
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    return logger


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="External heartbeat watchdog for live_bot_v20.py")
    parser.add_argument("--dir", dest="work_dir", default=None, help="Bot working directory")
    parser.add_argument("--once", action="store_true", help="Run a single check and exit")
    args = parser.parse_args(argv)

    cfg = config_from_env(args.work_dir)
    logger = _setup_logging(cfg.watchdog_log)
    wd = BotWatchdog(cfg, logger=logger)
    if args.once:
        res = wd.check_once()
        logger.info("Watchdog --once result: %s", res)
        return 0
    wd.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
