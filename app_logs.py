"""Daily, application-owned logs. Timestamps and retention use IST."""
import logging
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
RETENTION_DAYS = 30
MAX_VIEW_BYTES = 256 * 1024
logger = logging.getLogger("prosper")


class DailyLogs(logging.Handler):
    def __init__(self, directory: Path):
        super().__init__()
        self.directory = directory
        self.setFormatter(logging.Formatter("%(levelname)s %(message)s"))

    def _files(self):
        if not self.directory.exists():
            return []
        files = []
        for folder in self.directory.iterdir():
            try:
                day = date.fromisoformat(folder.name)
            except ValueError:
                continue
            if day.isoformat() != folder.name or folder.is_symlink() or not folder.is_dir():
                continue
            path = folder / "app.log"
            if not path.is_symlink() and path.is_file():
                files.append((day, path))
        return sorted(files, reverse=True)

    def emit(self, record):
        try:
            now = datetime.fromtimestamp(record.created, IST)
            with self.lock:
                folder = self.directory / now.date().isoformat()
                folder.mkdir(parents=True, exist_ok=True)
                path = folder / "app.log"
                if folder.is_symlink() or path.is_symlink():
                    raise OSError("Log path must not be a symlink")
                with path.open("a", encoding="utf-8") as output:
                    output.write(f"{now:%Y-%m-%d %H:%M:%S.%f %Z} {self.format(record)}\n")
        except Exception:
            self.handleError(record)

    def days(self):
        with self.lock:
            return [day.isoformat() for day, _ in self._files()]

    def read(self, day):
        with self.lock:
            for file_day, path in self._files():
                if file_day.isoformat() == day:
                    with path.open("rb") as stream:
                        stream.seek(0, 2)
                        size = stream.tell()
                        stream.seek(max(0, size - MAX_VIEW_BYTES))
                        return stream.read().decode("utf-8", errors="replace"), size > MAX_VIEW_BYTES
        raise FileNotFoundError("Log date not found")

    def delete(self, before=None):
        removed = 0
        with self.lock:
            for day, path in self._files():
                if before is not None and day >= before:
                    continue
                path.unlink()
                removed += 1
                if not any(path.parent.iterdir()):
                    path.parent.rmdir()
        return removed

    def cleanup(self):
        cutoff = datetime.now(IST).date() - timedelta(days=RETENTION_DAYS - 1)
        return self.delete(before=cutoff)


def configure(directory):
    handler = DailyLogs(directory)
    handler.cleanup()
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for existing in list(logger.handlers):
        if isinstance(existing, DailyLogs):
            logger.removeHandler(existing)
            existing.close()
    logger.addHandler(handler)

    def maintain():
        while True:
            threading.Event().wait(3600)
            try:
                handler.cleanup()
            except OSError:
                logger.error("Automatic log cleanup failed")

    threading.Thread(target=maintain, daemon=True, name="log-cleanup").start()
    return handler
