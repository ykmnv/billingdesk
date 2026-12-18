"""Log scrubbing: tokens in URLs never reach the logs."""
import logging
import re

_PATTERNS = [
    (re.compile(r"(/invite/)[^/\s\"]+"), r"\1[redacted]"),
    (re.compile(r"(/reset/)[^/\s\"]+/[^/\s\"]+"), r"\1[redacted]"),
    (re.compile(r"(/imports/)[0-9a-f-]{36}"), r"\1[draft]"),
]


class ScrubFilter(logging.Filter):
    def filter(self, record):
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover
            return True
        scrubbed = message
        for pattern, repl in _PATTERNS:
            scrubbed = pattern.sub(repl, scrubbed)
        if scrubbed != message:
            record.msg, record.args = scrubbed, ()
        return True
