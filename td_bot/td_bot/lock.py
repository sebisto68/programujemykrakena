"""Single-instance lock: fcntl lock on a file + stored PID check."""
import fcntl, os


class AlreadyRunning(RuntimeError):
    pass


class InstanceLock:
    def __init__(self, path):
        self.path = path
        self.fh = None

    def acquire(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self.fh = open(self.path, "a+")
        try:
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.fh.seek(0)
            pid = self.fh.read().strip()
            self.fh.close(); self.fh = None
            raise AlreadyRunning(f"another td-bot holds {self.path} (pid {pid})")
        self.fh.seek(0); self.fh.truncate(); self.fh.write(str(os.getpid())); self.fh.flush()
        return self

    def release(self):
        if self.fh:
            try:
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
            finally:
                self.fh.close(); self.fh = None
