"""Hardcoded risk constants, stablecoin lists, chains, symbol normalization."""

from __future__ import annotations

MAX_RISK_PER_TRADE = 0.045
MAX_PORTFOLIO_HEAT = 0.120
MAX_OPEN_POSITIONS = 3
MIN_FREE_CASH_RATIO = 0.50
ISOLATED_LEVERAGE = 10.0
LIQ_BUFFER_MULT = 1.15
LIQ_PRICE_BUFFER = 0.025

CENTRALIZED_STABLES: frozenset[str] = frozenset(
    {
        "USDC",
        "USDT",
        "USDT0",
        "USDBC",
        "USDC.E",
        "USDT.E",
        "RLUSD",
        "USDS",
        "STUSDS",
        "FDUSD",
        "PYUSD",
        "TUSD",
        "USDE",
    }
)

DECENTRALIZED_STABLES: frozenset[str] = frozenset(
    {
        "DAI",
        "LUSD",
        "DUSD",
        "BOLD",
        "CRVUSD",
        "SCRVUSD",
        "GHO",
        "SGHO",
        "DOLA",
        "SDOLA",
    }
)

ALL_STABLES: frozenset[str] = CENTRALIZED_STABLES | DECENTRALIZED_STABLES

GECKO_NETWORKS: list[str] = [
    "hyperevm",
    "base",
    "arbitrum",
    "avax",
    "eth",
    "solana",
    "optimism",
    "sonic",
    "unichain",
    "bsc",
]

DEFILLAMA_CHAIN_NAMES: frozenset[str] = frozenset(
    {
        "Hyperliquid",
        "HyperEVM",
        "Base",
        "Arbitrum",
        "Avalanche",
        "Ethereum",
        "Solana",
        "Optimism",
        "Sonic",
        "Unichain",
        "Berachain",
        "BSC",
    }
)

VE33_DEX_KEYWORDS: tuple[str, ...] = (
    "nest",
    "aerodrome",
    "velodrome",
    "slipstream",
    "pharaoh",
    "shadow",
    "ramses",
    "thena",
    "equalizer",
    "lynex",
    "swapx",
)

MAX_LP_ALLOCATION = 0.15

VFAT_SUPPORTED_DEX_KEYWORDS: tuple[str, ...] = (
    "aerodrome",
    "velodrome",
    "slipstream",
    "projectx",
    "project-x",
    "project x",
    "nest",
    "hyperswap",
    "kittenswap",
    "pharaoh",
    "blackhole",
    "hybra",
    "ultrasolid",
    "shadow",
    "ramses",
    "thena",
    "swapx",
    "pancake",
    "uniswap",
    "camelot",
)

# GeckoTerminal network -> dex slugs to always scan
GECKO_PRIORITY_DEXES: list[tuple[str, str]] = [
    ("base", "aerodrome-slipstream"),
    ("hyperevm", "project-x"),
    ("hyperevm", "nest-exchange"),
    ("avax", "pharaoh-exchange"),
    ("arbitrum", "camelot-v3"),
]

CLMM_PROJECT_KEYWORDS: tuple[str, ...] = (
    "projectx",
    "project-x",
    "nest",
    "hyperswap",
    "kittenswap",
    "hybra",
    "ultrasolid",
    "blackhole",
    "aerodrome",
    "velodrome",
    "uniswap",
    "pharaoh",
    "shadow",
    "pancakeswap",
    "camelot",
    "ramses",
    "swapx",
    "slipstream",
)

EMERGING_CHAIN_BONUS: frozenset[str] = frozenset(
    {"hyperevm", "sonic", "unichain", "berachain", "hyperliquid", "hyperevm"}
)

TVL_TRAP_MIN = 50_000.0
TVL_GEM_MAX = 3_000_000.0
TVL_SWEET_LOW = 75_000.0
TVL_SWEET_HIGH = 2_500_000.0

TRAP_APR_MAX = 500.0
VOL_MIN_CLMM_USD = 10_000.0
TVL_MIN_LENDING_USD = 250_000.0
MIN_EFFECTIVE_APR_LENDING = 4.0
ALPHA_VOL_TVL_LOW = 0.3
ALPHA_VOL_TVL_HIGH = 8.0
APR_SCORE_CLMM_LOW = 15.0
APR_SCORE_CLMM_HIGH = 250.0
APR_SCORE_LEND_LOW = 5.0
APR_SCORE_LEND_HIGH = 20.0
TRAP_VOL_TVL_MAX = 12.0
TRAP_TX_MIN = 120
TRAP_FEE_APR_MIN = 12.0
TRAP_REWARD_APR_HIGH = 40.0

FEE_APR_GEM_MIN = 25.0
ALPHA_GEM_MIN = 60

FUNDING_WARN_APR = -15.0
DELTA_DRIFT_ALERT = 7.0
NEAR_BOUND_PCT = 1.5

GAMMA_DRAG: dict[str, float] = {
    "volatile_stable": 0.14,
    "volatile_volatile": 0.09,
    "stable_stable": 0.0,
}

PERP_TICKER_MAP: dict[str, str] = {
    "WETH": "ETH",
    "UETH": "ETH",
    "STETH": "ETH",
    "WSTETH": "ETH",
    "CBETH": "ETH",
    "WBTC": "BTC",
    "CBBTC": "BTC",
    "UBTC": "BTC",
    "BTC.B": "BTC",
    "WHYPE": "HYPE",
    "KHYPE": "HYPE",
    "WAVAX": "AVAX",
    "SAVAX": "AVAX",
    "WSOL": "SOL",
    "USOL": "SOL",
    "WS": "S",
    "WBERA": "BERA",
    "ETH": "ETH",
    "BTC": "BTC",
    "HYPE": "HYPE",
    "AVAX": "AVAX",
    "SOL": "SOL",
    "S": "S",
    "BERA": "BERA",
}

HEDGEABLE_TICKERS: frozenset[str] = frozenset(
    {"ETH", "BTC", "HYPE", "AVAX", "SOL", "S", "BERA"}
)


def normalize_symbol(raw: str) -> str:
    s = raw.strip().upper().replace(".", "")
    return s


def perp_ticker(symbol: str) -> str | None:
    sym = normalize_symbol(symbol)
    mapped = PERP_TICKER_MAP.get(sym, sym)
    if mapped in HEDGEABLE_TICKERS:
        return mapped
    return None


def is_stable(symbol: str) -> bool:
    return normalize_symbol(symbol) in ALL_STABLES


def is_freeze_stable(symbol: str) -> bool:
    return normalize_symbol(symbol) in CENTRALIZED_STABLES


def is_decentral_stable(symbol: str) -> bool:
    return normalize_symbol(symbol) in DECENTRALIZED_STABLES


def is_ve33_dex(dex: str, project: str = "", name: str = "") -> bool:
    blob = f"{dex} {project} {name}".lower()
    return any(k in blob for k in VE33_DEX_KEYWORDS)


def is_vfat_supported_dex(dex: str, project: str = "", name: str = "") -> bool:
    blob = f"{dex} {project} {name}".lower()
    return any(k in blob for k in VFAT_SUPPORTED_DEX_KEYWORDS)


def effective_apr_for_pool(pool: dict) -> float:
    base = float(pool.get("fee_apr") or pool.get("apy_base") or 0)
    reward = float(pool.get("reward_apr") or pool.get("apy_reward") or 0)
    if is_ve33_dex(
        str(pool.get("dex") or ""),
        str(pool.get("source") or ""),
        str(pool.get("name") or ""),
    ):
        return base + reward
    return base + reward if reward > 0 else base


_FEE_LABELS: tuple[tuple[str, float], ...] = (
    ("0.001%", 0.00001),
    ("0.002%", 0.00002),
    ("0.005%", 0.00005),
    ("0.173%", 0.00173),
    ("0.45%", 0.0045),
    ("0.24%", 0.0024),
    ("0.01%", 0.0001),
    ("0.05%", 0.0005),
    ("0.30%", 0.003),
    ("0.3%", 0.003),
    ("1.00%", 0.01),
    ("1.0%", 0.01),
    ("1%", 0.01),
)


def parse_fee_tier_detailed(text: str) -> tuple[float, bool]:
    """Return (decimal fee, estimated). Unknown tiers use 0.01% and estimated=True."""
    blob = (text or "").lower().replace(" ", "")
    for label, val in sorted(_FEE_LABELS, key=lambda x: -len(x[0])):
        if label.replace(" ", "") in blob:
            return val, False
    return 0.0001, True


def parse_fee_tier_from_name(name: str, is_major_pair: bool = False) -> float:
    dec, _est = parse_fee_tier_detailed(name)
    return dec