"""Airdrop module settings. Independent of DeFi risk constants."""

from __future__ import annotations

FETCH_TIMEOUT_SEC = 8.0
CACHE_TTL_SEC = 600
TARGET_CHAINS = frozenset({"arbitrum", "monad", "hyperevm"})
DEFILLAMA_PROTOCOLS_URL = "https://api.llama.fi/protocols"
