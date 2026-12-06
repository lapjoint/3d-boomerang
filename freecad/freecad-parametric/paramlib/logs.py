"""Logging, shared by the front end and the worker."""

import logging

log = logging.getLogger("parametric")


class MessageFormatter(logging.Formatter):
    """INFO messages as they are, the other levels with a prefix on every
    line ("debug: ...", "warning: ...", "error: ...")."""

    def format(self, record):
        text = super().format(record)
        if record.levelno == logging.INFO:
            return text
        prefix = record.levelname.lower() + ": "
        return "\n".join(prefix + line for line in text.splitlines())


def log_level(verbosity):
    """-v/-q count to a level: 0 is INFO, 1 DEBUG, -1 WARNING, -2 ERROR."""
    return max(logging.DEBUG, min(logging.ERROR, logging.INFO - 10 * verbosity))


def setup_logging(stream, verbosity):
    """Send our log messages to ``stream``, independent of the root logger
    (which FreeCAD or an add-on may have configured)."""
    for handler in list(log.handlers):
        log.removeHandler(handler)
    handler = logging.StreamHandler(stream)
    handler.setFormatter(MessageFormatter())
    log.addHandler(handler)
    log.setLevel(log_level(verbosity))
    log.propagate = False
