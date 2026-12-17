"""Log format: one JSON object per line, metadata only."""

from __future__ import annotations

import json
import logging

from chat_api.logs import JsonFormatter, configure_logging


def test_extra_fields_become_json_keys_and_exceptions_keep_only_their_class() -> None:
    record = logging.makeLogRecord({"name": "chat_api", "levelname": "INFO", "msg": "chat turn", "status": "ok"})
    try:
        raise ValueError("customer said 4165550123")
    except ValueError:
        import sys

        record.exc_info = sys.exc_info()

    line = json.loads(JsonFormatter().format(record))

    assert line["message"] == "chat turn"
    assert line["status"] == "ok"
    assert line["error"] == "ValueError"
    assert "4165550123" not in json.dumps(line)


def test_configure_logging_installs_one_json_handler() -> None:
    root = logging.getLogger()
    saved = root.handlers[:], root.level, logging.getLogger("azure").level
    try:
        configure_logging()

        assert len(root.handlers) == 1
        assert isinstance(root.handlers[0].formatter, JsonFormatter)
        assert logging.getLogger("azure").level == logging.WARNING
    finally:
        root.handlers[:] = saved[0]
        root.setLevel(saved[1])
        logging.getLogger("azure").setLevel(saved[2])
