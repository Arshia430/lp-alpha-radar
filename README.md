---
title: LP Alpha Radar
emoji: 📊
colorFrom: green
colorTo: gray
sdk: docker
app_port: 7860
pinned: false
---

# lp-alpha-radar

Quantitative DeFi LP + perp hedge terminal (FastAPI, SQLite). The dashboard stays read-only: it never asks for private keys or places trades. Optional ntfy alerts can be enabled with environment variables.

## Local (Windows PowerShell)

```powershell
cd C:\Users\arshia\Downloads\curser\lp-alpha-radar
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
python app.py
```

Open http://127.0.0.1:8000

Optional SOCKS proxy:

```env
PROXY_URL=socks5://127.0.0.1:1080
```

## Tests

```powershell
python -m pytest tests -q
```

## GitHub push

```powershell
cd C:\Users\arshia\Downloads\curser\lp-alpha-radar
git init
git add .
git commit -m "lp-alpha-radar cloud-ready terminal"
git branch -M main
git remote add origin https://github.com/YOUR_USER/lp-alpha-radar.git
git push -u origin main
```

## Render.com

1. Create a **New Web Service** from your GitHub repo (or use **Blueprint** with `render.yaml` in the repo root).
2. Runtime: Python 3.11.
3. Build: `pip install -r requirements.txt`
4. Start: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
5. Health check path: `/api/health`

Or connect the repo in Render; it will read `render.yaml` automatically.

## Hugging Face Spaces

1. Create a new **Docker** Space.
2. Push this repo (README frontmatter sets `app_port: 7860`).
3. HF builds `Dockerfile` and runs uvicorn on port `7860`.
4. Use **Export/Import JSON** on Tab 3 for positions — SQLite may reset on free ephemeral disks.

## Features

- Persian right-to-left interface
- Wide-range ranking across every network VFAT covers: each pool's APR is converted to the same ±25%, ±50%, or full range, then the expected loss from price movement is subtracted
- Background scan cache: GeckoTerminal + DefiLlama + VFAT + Lighter + Hyperliquid
- Scan traffic is capped: a few VFAT queries cover all networks (one page per chain only if they fail), fewer Gecko networks, no heavy `/v4/farms` fallback after HTTP 429, and recent good data kept marked stale
- Direct LP fee APR and staked gauge APR stay on separate routes
- VFAT price bands converted from tick offsets; CLMM range simulator uses concentrated IL
- Optional quality filter for stale, new, thin, estimated-fee, and APR-spike pools
- On-demand 7D historical replay versus holding the tokens
- Simple plan flow: pick a pool, enter an amount, see a recommended lower/upper price and net profit
- Range suggestions from recent volatility, with 30 and 90 day historical comparisons
- LP + short hedge replay on Hyperliquid or Lighter, with funding, fees, and liquidation risk
- Rebalance advice when a position is out of range
- Read-only public wallet import with provider disclosure
- Optional ntfy alerts for range, liquidity, funding, and hedge drift
- Contract inspector with explorer / DexScreener / Gecko links
- V3 hedge calculator with GO/NO-GO risk gates
- Ratio-priced volatile/volatile position monitor (e.g. HYPE/ETH)

## How the wide-range ranking works

`app/core/wide.py` holds the whole model:

```text
apr(width)  = safe_apr * conc(width) / conc(quoted band)
drag(width) = sigma^2 / 8 * conc(width)
net(width)  = apr(width) - drag(width)
```

`safe_apr` is the lower of today's APR and last week's. `conc` is liquidity compared with a full-range position. `sigma` is 30-day realized volatility of the pair. Fee and gauge routes are never added together, because a staked position earns only one of them.

The liquidity at the current price can change several-fold within minutes, so the server also compares each pool with its own readings from the last 24 hours. A pool whose income rate moved by more than 1.5x gets the `unstable` warning. This needs the server to stay awake: after a restart the history starts again.

Net is an estimate measured against holding the two tokens. It does not protect against the tokens themselves falling. A pool with any warning (APR spike or fade, thin liquidity, unchecked token, estimated fees, new pool, and so on) never enters the "no warnings" list.

| Endpoint | Returns |
| --- | --- |
| `GET /api/wide` | The ranking. Sends an ETag, so an unchanged list costs an empty 304 |
| `GET /api/pools` | Short rows for the pool list |
| `GET /api/pool?uid=` | One full pool record |
| `POST /api/plan` | A plan. Accepts `pool_uid` with `range_id` or `width_pct` |

## Phone alerts

Set `NTFY_ENABLED=true` and a private `NTFY_TOPIC`. Optional `NTFY_TOKEN` is sent as a bearer token. Alerts are deduplicated with a cooldown. SQLite and `data/alert_state.json` can reset on free hosts; export positions and set `ALERT_POSITIONS_JSON` if the disk is ephemeral. A reset may resend one alert.

## Wallet import

`POST /api/wallet/import` accepts a public address in the JSON body. The address is sent to VFAT and public RPC providers. Results are not stored in SQLite and are not listed for other visitors. Each open position also gets an estimated monthly fee income: the pool's recent fee APR, scaled to that position's own range. A staked position, or one whose price is outside its range, is shown as zero. Gauge rewards are not counted as fees.