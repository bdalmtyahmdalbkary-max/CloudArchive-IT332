"""Logging setup shared by the application and the background threads.

One format for every line: the node identity is included whenever it is known,
because a two-container deployment produces interleaved logs and "which node
said this" is the first question during a failure investigation.
"""

import logging
import sys

_FORMAT = "%(asctime)s %(levelname)-7s [%(name)s] %(message)s"


def setup_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    if root.handlers:
        # Reconfiguring on every create_app call would duplicate handlers in tests.
        root.setLevel(level)
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(_FORMAT))
    root.addHandler(handler)
    root.setLevel(level)
    # boto/urllib3 log every retry at DEBUG; keep them quiet unless asked.
    logging.getLogger("botocore").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def node_logger(name: str, node_id: str) -> logging.LoggerAdapter:
    """Logger that prefixes each line with the node identity."""
    return logging.LoggerAdapter(logging.getLogger(name), {"node": node_id})