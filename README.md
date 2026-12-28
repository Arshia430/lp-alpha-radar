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

- Background scan cache: GeckoTerminal + DefiLlama + VFAT + Lighter + Hyperliquid
- Scan traffic is capped: one VFAT opportunities page per chain, fewer Gecko networks, no heavy `/v4/farms` fallback after HTTP 429, and recent good data kept marked stale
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

## Phone alerts

Set `NTFY_ENABLED=true` and a private `NTFY_TOPIC`. Optional `NTFY_TOKEN` is sent as a bearer token. Alerts are deduplicated with a cooldown. SQLite and `data/alert_state.json` can reset on free hosts; export positions and set `ALERT_POSITIONS_JSON` if the disk is ephemeral. A reset may resend one alert.

## Wallet import

`POST /api/wallet/import` accepts a public address in the JSON body. The address is sent to VFAT and public RPC providers. Results are not stored in SQLite and are not listed for other visitors.