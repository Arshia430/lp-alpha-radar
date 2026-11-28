"""Strict on-chain address validation."""

from __future__ import annotations

import re

EVM_RE = re.compile(r"^0x[a-fA-F0-9]{40}$")
UNIV4_POOL_RE = re.compile(r"^0x[a-fA-F0-9]{64}$")
SOLANA_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

SOLANA_CHAINS = frozenset({"solana"})
EVM_CHAINS = frozenset(
    {
        "eth",
        "ethereum",
        "base",
        "arbitrum",
        "avax",
        "avalanche",
        "optimism",
        "bsc",
        "sonic",
        "unichain",
        "hyperevm",
        "berachain",
        "monad",
    }
)


def is_valid_evm_address(addr: str | None) -> bool:
    return bool(addr and EVM_RE.match(str(addr).strip()))


def is_valid_univ4_pool_id(addr: str | None) -> bool:
    return bool(addr and UNIV4_POOL_RE.match(str(addr).strip()))


def is_valid_solana_address(addr: str | None) -> bool:
    return bool(addr and SOLANA_RE.match(str(addr).strip()))


def is_defillama_uuid(addr: str | None) -> bool:
    return bool(addr and UUID_RE.match(str(addr).strip()))


def is_valid_pool_contract(chain: str, addr: str | None) -> bool:
    if not addr or not str(addr).strip():
        return False
    s = str(addr).strip()
    if is_defillama_uuid(s):
        return False
    if "-" in s and not s.startswith("0x"):
        return False
    cl = (chain or "").lower()
    if cl in SOLANA_CHAINS:
        return is_valid_solana_address(s)
    if is_valid_univ4_pool_id(s):
        return True
    return is_valid_evm_address(s)


def sanitize_pool_address(chain: str, addr: str | None) -> str | None:
    if is_valid_pool_contract(chain, addr):
        return str(addr).strip()
    return None