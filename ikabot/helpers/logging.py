"""
This module will set up proper ikabot logging when imported.
"""

import logging
import logging.handlers
import os

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

from ikabot.config import LOGS_DIRECTORY_FILE, DEFAULT_LOG_LEVEL

UNKNOWN_PLAYER = "unknown"
# the name is kept in the environment so that the background tasks inherit it: they are
# spawned (not forked) on Windows and macOS, which re-imports this module from scratch
PLAYER_ENV_VAR = "IKABOT_PLAYER"

class PlayerNameFilter(logging.Filter):
    """Adds the name of the logged in player to every record, so that logs written by
    several accounts running at the same time can be told apart. The name is unknown
    until the login finishes, so records written before that are marked as such"""

    def filter(self, record):
        record.player = os.environ.get(PLAYER_ENV_VAR) or UNKNOWN_PLAYER
        return True

# TODO wrap logging functions to remove cookies from logs, or add a filter
class IkabotLogger(logging.Logger):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
logging.setLoggerClass(IkabotLogger)    

class SharedRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """RotatingFileHandler for a log file that several ikabot processes write at once.

    Each process has its own handler. When one of them rotates the file, the others still
    hold the old file, now renamed or deleted, and a task forked from the menu inherits the
    menu's handle. A plain RotatingFileHandler measures that old file, so every one of those
    processes rotates again on its next record: the log is rotated each time a task starts
    and the oldest file is lost every time. This handler first moves to the file currently
    at the log path, and only rotates when that file is the one that is full. Where the
    system allows it, a lock file keeps two processes from rotating at the same time.
    """

    _lockFile = None
    _lockPid = None

    def emit(self, record):
        lock = self._processLock()
        if lock is None:
            return super().emit(record)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
        except OSError:
            return super().emit(record)
        try:
            super().emit(record)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)

    def _processLock(self):
        if fcntl is None:
            return None
        # a forked task shares its parent's lock file, and so its lock: it opens its own
        if self._lockPid != os.getpid():
            try:
                self._lockFile = open(self.baseFilename + ".lock", "a")
            except OSError:
                self._lockFile = None
            self._lockPid = os.getpid()
        return self._lockFile

    def shouldRollover(self, record):
        if self.stream is not None and not self._writesCurrentFile():
            self.stream.close()
            self.stream = None  # the parent class opens the file at the log path again
        return super().shouldRollover(record)

    def _writesCurrentFile(self):
        try:
            return os.path.samestat(os.fstat(self.stream.fileno()), os.stat(self.baseFilename))
        except OSError:
            return False

# Create custom file logger
rotatingFileHandler = SharedRotatingFileHandler(
                filename=LOGS_DIRECTORY_FILE,
                encoding="utf-8",
                maxBytes=10 * 1024 * 1024, #max logfile size is 10 MB
                backupCount=10, # max number of log files is 10
                    )
rotatingFileHandler.addFilter(PlayerNameFilter())
logConfig = {
    'format': '%(asctime)s - %(player)s - pid=%(process)d - %(name)s - %(levelname)s - %(message)s',
    'level': DEFAULT_LOG_LEVEL,
    'force': True,
    'handlers': [rotatingFileHandler]
    }
logging.basicConfig(**logConfig)

# Make sure to set all loggers to propagate and clear their handlers (only use the root logger)
for name in logging.root.manager.loggerDict:
    logging.getLogger(name).propagate = True
    logging.getLogger(name).handlers.clear()
    
def getLogger(name: str) -> IkabotLogger:
    """Convenience function to get a logger by name"""
    return logging.getLogger(name)

def setLoggedInPlayer(username: str) -> None:
    """Sets the player name that will be written in every log record from now on, in this
    process and in every background task started after this call
    Parameters
    ----------
    username : str
        name of the logged in player
    """
    os.environ[PLAYER_ENV_VAR] = username if username else UNKNOWN_PLAYER
