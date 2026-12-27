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

Quantitative DeFi LP + perp hedge terminal (FastAPI, Tailwind CDN, SQLite). All alerts stay in the dashboard — no Telegram or external notifications.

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
- Direct LP fee APR and staked gauge APR stay on separate routes
- VFAT price bands converted from tick offsets; CLMM range simulator uses concentrated IL
- Optional quality filter for stale, new, thin, estimated-fee, and APR-spike pools
- On-demand 7D historical replay versus holding the tokens
- Contract inspector with explorer / DexScreener / Gecko links
- V3 hedge calculator with GO/NO-GO risk gates
- Ratio-priced volatile/volatile position monitor (e.g. HYPE/ETH)