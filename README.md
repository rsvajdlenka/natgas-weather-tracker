# NatGas Weather Desk (USA GFS & ECMWF vs. NG=F)

Plne autonómna webová aplikácia na sledovanie a vyhodnocovanie zmien predpovedí počasia v USA (**GFS 16 dní**, **ECMWF IFS 15 dní**, AI model **ECMWF AIFS 15 dní** a sezónny výhľad **ECMWF SEAS5 na dni 16–30**) v kontexte ceny zemného plynu (**Henry Hub Natural Gas Futures `NG=F`**).

Navrhnuté pre bezplatné nasadenie na **GitHub Actions + GitHub Pages** bez potreby platených API kľúčov.

## Architektúra

- `scripts/fetch_and_analyze.py` – Python pipeline, ktorý v jednom hromadnom (batch) volaní na Open-Meteo stiahne predpovede pre **50 vážených uzlov v USA** (súčet váh = `1.0`), vypočíta vážené **HDD / CDD / TDD** pre obchodné okná **Dni 1–7**, **Dni 8–15**, **Spolu 15d** a **Spolu 16d**, vyhodnotí **Run-to-Run deltu** (voči predošlému behu a spred 24h), stiahne cenu `NG=F` cez `yfinance` a uloží `data/latest.json` + `data/history.json` (zrkadlené do `docs/data/` pre GitHub Pages).
- `.github/workflows/update_data.yml` – GitHub Actions workflow spúšťaný každých 6 hodín (`30 1,7,13,19 * * *` UTC, krátko po dobehnutí 00z/06z/12z/18z behov) a manuálne cez `workflow_dispatch`.
- `docs/index.html`, `docs/app.js`, `docs/styles.css` – Tmavý (dark-mode) responzívny trading dashboard (Tailwind CSS + Chart.js cez CDN) servovaný cez GitHub Pages zo zložky `/docs`.

## Lokálne spustenie

```bash
pip install -r requirements.txt
python3 scripts/fetch_and_analyze.py
python3 -m http.server 8000 --directory docs
```

Následne otvor `http://localhost:8000` v prehliadači.
