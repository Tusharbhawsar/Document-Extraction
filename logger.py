import logging
import contextvars
import os
import socket
import datetime
import sys
from logging.handlers import RotatingFileHandler

# Context variable for tracking request_id
request_id_ctx = contextvars.ContextVar("request_id", default=None)

class ContextFilter(logging.Filter):
    def filter(self, record):
        record.request_id = request_id_ctx.get() or "-"
        record.machinename = socket.gethostname()
        return True

def setup_logger(name):
    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    log_format = (
        "%(asctime)s|%(levelname)s|%(module)s|%(lineno)d|%(request_id)s|%(message)s"
    )
    formatter = logging.Formatter(log_format, datefmt="%Y-%m-%d %H:%M:%S")

    log_dir = "/var/log/microservices"
    os.makedirs(log_dir, exist_ok=True)
    log_filename_date = datetime.datetime.now().strftime("%Y-%m-%d")
    logfile_path = os.path.join(
        log_dir, f"{socket.gethostname()}--{name}--{log_filename_date}.log"
    )

    file_handler = RotatingFileHandler(
        logfile_path, maxBytes=5_000_000, backupCount=20
    )
    file_handler.setLevel(logging.DEBUG)
    # Ensure file is written in UTF-8 to avoid encoding issues
    try:
        file_handler.setEncoding("utf-8")
    except Exception:
        # Some handlers may not support setEncoding in older envs; ignore safely
        pass
    file_handler.setFormatter(formatter)

    # Create a safe console handler that avoids crashing on Windows consoles
    class SafeStreamHandler(logging.StreamHandler):
        def emit(self, record):
            try:
                super().emit(record)
            except UnicodeEncodeError:
                try:
                    msg = self.format(record)
                    # write using a replace strategy to avoid raising
                    stream = self.stream or sys.stdout
                    stream.write(msg.encode(stream.encoding or "utf-8", errors="replace").decode(stream.encoding or "utf-8", errors="replace") + self.terminator)
                except Exception:
                    # last resort: write ascii-safe fallback
                    try:
                        stream = self.stream or sys.stdout
                        stream.write((record.getMessage() + self.terminator).encode("ascii", errors="replace").decode("ascii"))
                    except Exception:
                        pass

    console_handler = SafeStreamHandler(sys.stdout)
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)

    # Remove duplicate handlers agar pehle se hai to
    if logger.hasHandlers():
        logger.handlers.clear()
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    logger.addFilter(ContextFilter())
    return logger
