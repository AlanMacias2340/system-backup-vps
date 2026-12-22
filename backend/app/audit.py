from __future__ import annotations

import logging


_logger = logging.getLogger("backup_manager.audit")
_logger.setLevel(logging.INFO)
_logger.propagate = False
if not _logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    _logger.addHandler(_handler)


def audit(event: str, **fields: object) -> None:
    safe_fields = []
    for key, value in fields.items():
        safe_value = "".join(char for char in str(value) if char.isprintable())[:160]
        safe_fields.append(f"{key}={safe_value!r}")
    _logger.info("audit event=%s %s", event, " ".join(safe_fields))
