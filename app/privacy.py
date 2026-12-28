"""Redact wallet addresses from logs and keep wallet responses private."""

from __future__ import annotations

import hashlib
import logging
import re
from typing import Any

_ADDR_RE = re.compile(r"0x[a-fA-F0-9]{40}")
_HASH_RE = re.compile(r"0x[a-fA-F0-9]{64}")


def redact_text(value: str) -> str:
    text = _HASH_RE.sub("0x[tx]", value)
    return _ADDR_RE.sub("0x[address]", text)


def address_fingerprint(address: str) -> str:
    return hashlib.sha256(address.strip().lower().encode("utf-8")).hexdigest()[:16]


class RedactAddressFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_text(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: redact_text(v) if isinstance(v, str) else v for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(redact_text(a) if isinstance(a, str) else a for a in record.args)
        return True


def install_privacy_logging() -> None:
    filt = RedactAddressFilter()
    for name in (
        "",
        "uvicorn",
        "uvicorn.access",
        "uvicorn.error",
        "lp_alpha",
        "lp_alpha.http",
        "httpx",
        "httpcore",
    ):
        logging.getLogger(name).addFilter(filt)


def private_headers() -> dict[str, str]:
    return {
        "Cache-Control": "private, no-store",
        "Referrer-Policy": "no-referrer",
        "Pragma": "no-cache",
    }


def strip_address_fields(payload: dict[str, Any]) -> dict[str, Any]:
    """Drop raw wallet fields from a response copy used in logs or shared caches."""
    blocked = {"address", "wallet", "adminAddress", "ownerAddress", "account"}
    return {k: v for k, v in payload.items() if k not in blocked}
