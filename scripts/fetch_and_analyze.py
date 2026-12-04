#!/usr/bin/env python3
"""
US Weather (GFS & ECMWF) & Natural Gas (NG=F) Data Pipeline.

Fetches 50 population- and natural-gas-demand-weighted US nodes in single batch
Open-Meteo API calls for maximum forecast horizons (GFS 16d, ECMWF IFS 15d,
optional ECMWF AIFS 15d, optional ECMWF SEAS5 Days 16-30), calculates US-weighted
HDD/CDD/TDD across key trading windows (Days 1-7, Days 8-15, Total 15d, Total 16d),
computes run-to-run deltas and trading signals, pulls Henry Hub Natural Gas futures
(NG=F) via yfinance, and updates data/latest.json + data/history.json (plus mirrored
copies under docs/data/ for GitHub Pages hosting).
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import shutil
import socket
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests
import urllib3.util.connection as urllib3_cn
import yfinance as yf

# GitHub Actions (Azure) runners frequently hit IPv6 PMTU blackholing against
# Open-Meteo's Hetzner endpoints; forcing IPv4 eliminates 35s read timeouts.
urllib3_cn.allowed_gai_family = lambda: socket.AF_INET

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S UTC",
)
logger = logging.getLogger("natgas_weather")

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
DOCS_DATA_DIR = ROOT_DIR / "docs" / "data"
LATEST_PATH = DATA_DIR / "latest.json"
HISTORY_PATH = DATA_DIR / "history.json"

OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_PREV_RUNS_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
OPEN_METEO_SEASONAL_URL = "https://seasonal-api.open-meteo.com/v1/seasonal"

BASE_TEMP_F = 65.0
MAX_HISTORY_RUNS = 120  # 30 days of 6-hourly runs

# 50 major US population & natural gas demand nodes spanning all 6 EIA gas regions.
# raw_weight reflects metro population (millions) adjusted by regional heating/power
# gas consumption intensity; weights are normalized precisely to 1.0 below.
RAW_US_NODES: list[dict[str, Any]] = [
    # Northeast (9 nodes)
    {"city": "New York", "state": "NY", "region": "Northeast", "lat": 40.7128, "lon": -74.0060, "raw_weight": 24.50},
    {"city": "Washington DC", "state": "DC", "region": "Northeast", "lat": 38.9072, "lon": -77.0369, "raw_weight": 7.36},
    {"city": "Philadelphia", "state": "PA", "region": "Northeast", "lat": 39.9526, "lon": -75.1652, "raw_weight": 7.44},
    {"city": "Boston", "state": "MA", "region": "Northeast", "lat": 42.3601, "lon": -71.0589, "raw_weight": 6.13},
    {"city": "Baltimore", "state": "MD", "region": "Northeast", "lat": 39.2904, "lon": -76.6122, "raw_weight": 3.22},
    {"city": "Pittsburgh", "state": "PA", "region": "Northeast", "lat": 40.4406, "lon": -79.9959, "raw_weight": 3.00},
    {"city": "Providence", "state": "RI", "region": "Northeast", "lat": 41.8240, "lon": -71.4128, "raw_weight": 2.04},
    {"city": "Hartford", "state": "CT", "region": "Northeast", "lat": 41.7658, "lon": -72.6734, "raw_weight": 1.50},
    {"city": "Buffalo", "state": "NY", "region": "Northeast", "lat": 42.8864, "lon": -78.8784, "raw_weight": 1.56},
    # Midwest (12 nodes)
    {"city": "Chicago", "state": "IL", "region": "Midwest", "lat": 41.8781, "lon": -87.6298, "raw_weight": 12.22},
    {"city": "Detroit", "state": "MI", "region": "Midwest", "lat": 42.3314, "lon": -83.0458, "raw_weight": 5.59},
    {"city": "Minneapolis", "state": "MN", "region": "Midwest", "lat": 44.9778, "lon": -93.2650, "raw_weight": 5.00},
    {"city": "St. Louis", "state": "MO", "region": "Midwest", "lat": 38.6270, "lon": -90.1994, "raw_weight": 3.22},
    {"city": "Cincinnati", "state": "OH", "region": "Midwest", "lat": 39.1031, "lon": -84.5120, "raw_weight": 2.76},
    {"city": "Kansas City", "state": "MO", "region": "Midwest", "lat": 39.0997, "lon": -94.5786, "raw_weight": 2.64},
    {"city": "Columbus", "state": "OH", "region": "Midwest", "lat": 39.9612, "lon": -82.9988, "raw_weight": 2.75},
    {"city": "Indianapolis", "state": "IN", "region": "Midwest", "lat": 39.7684, "lon": -86.1581, "raw_weight": 2.63},
    {"city": "Cleveland", "state": "OH", "region": "Midwest", "lat": 41.4993, "lon": -81.6944, "raw_weight": 2.63},
    {"city": "Milwaukee", "state": "WI", "region": "Midwest", "lat": 43.0389, "lon": -87.9065, "raw_weight": 2.08},
    {"city": "Louisville", "state": "KY", "region": "Midwest", "lat": 38.2527, "lon": -85.7585, "raw_weight": 1.54},
    {"city": "Omaha", "state": "NE", "region": "Midwest", "lat": 41.2565, "lon": -95.9345, "raw_weight": 1.25},
    # South Central (7 nodes)
    {"city": "Dallas", "state": "TX", "region": "South Central", "lat": 32.7767, "lon": -96.7970, "raw_weight": 8.91},
    {"city": "Houston", "state": "TX", "region": "South Central", "lat": 29.7604, "lon": -95.3698, "raw_weight": 8.25},
    {"city": "San Antonio", "state": "TX", "region": "South Central", "lat": 29.4241, "lon": -98.4936, "raw_weight": 2.70},
    {"city": "Austin", "state": "TX", "region": "South Central", "lat": 30.2672, "lon": -97.7431, "raw_weight": 2.50},
    {"city": "Oklahoma City", "state": "OK", "region": "South Central", "lat": 35.4676, "lon": -97.5164, "raw_weight": 1.65},
    {"city": "Memphis", "state": "TN", "region": "South Central", "lat": 35.1495, "lon": -90.0490, "raw_weight": 1.30},
    {"city": "New Orleans", "state": "LA", "region": "South Central", "lat": 29.9511, "lon": -90.0715, "raw_weight": 1.00},
    # Southeast (11 nodes)
    {"city": "Atlanta", "state": "GA", "region": "Southeast", "lat": 33.7490, "lon": -84.3880, "raw_weight": 6.62},
    {"city": "Miami", "state": "FL", "region": "Southeast", "lat": 25.7617, "lon": -80.1918, "raw_weight": 5.27},
    {"city": "Tampa", "state": "FL", "region": "Southeast", "lat": 27.9506, "lon": -82.4572, "raw_weight": 2.81},
    {"city": "Charlotte", "state": "NC", "region": "Southeast", "lat": 35.2271, "lon": -80.8431, "raw_weight": 2.80},
    {"city": "Orlando", "state": "FL", "region": "Southeast", "lat": 28.5383, "lon": -81.3792, "raw_weight": 2.38},
    {"city": "Nashville", "state": "TN", "region": "Southeast", "lat": 36.1627, "lon": -86.7816, "raw_weight": 2.21},
    {"city": "Virginia Beach", "state": "VA", "region": "Southeast", "lat": 36.8529, "lon": -75.9780, "raw_weight": 1.71},
    {"city": "Raleigh", "state": "NC", "region": "Southeast", "lat": 35.7796, "lon": -78.6382, "raw_weight": 1.50},
    {"city": "Jacksonville", "state": "FL", "region": "Southeast", "lat": 30.3322, "lon": -81.6557, "raw_weight": 1.45},
    {"city": "Richmond", "state": "VA", "region": "Southeast", "lat": 37.5407, "lon": -77.4360, "raw_weight": 1.37},
    {"city": "Birmingham", "state": "AL", "region": "Southeast", "lat": 33.5186, "lon": -86.8104, "raw_weight": 1.05},
    # Mountain (4 nodes)
    {"city": "Phoenix", "state": "AZ", "region": "Mountain", "lat": 33.4484, "lon": -112.0740, "raw_weight": 4.85},
    {"city": "Denver", "state": "CO", "region": "Mountain", "lat": 39.7392, "lon": -104.9903, "raw_weight": 3.75},
    {"city": "Las Vegas", "state": "NV", "region": "Mountain", "lat": 36.1699, "lon": -115.1398, "raw_weight": 2.19},
    {"city": "Salt Lake City", "state": "UT", "region": "Mountain", "lat": 40.7608, "lon": -111.8910, "raw_weight": 1.63},
    # Pacific (7 nodes)
    {"city": "Los Angeles", "state": "CA", "region": "Pacific", "lat": 34.0522, "lon": -118.2437, "raw_weight": 10.88},
    {"city": "San Francisco", "state": "CA", "region": "Pacific", "lat": 37.7749, "lon": -122.4194, "raw_weight": 4.14},
    {"city": "Seattle", "state": "WA", "region": "Pacific", "lat": 47.6062, "lon": -122.3321, "raw_weight": 4.00},
    {"city": "Riverside", "state": "CA", "region": "Pacific", "lat": 33.9806, "lon": -117.3755, "raw_weight": 4.00},
    {"city": "San Diego", "state": "CA", "region": "Pacific", "lat": 32.7157, "lon": -117.1611, "raw_weight": 2.64},
    {"city": "Portland", "state": "OR", "region": "Pacific", "lat": 45.5152, "lon": -122.6784, "raw_weight": 2.50},
    {"city": "Sacramento", "state": "CA", "region": "Pacific", "lat": 38.5816, "lon": -121.4944, "raw_weight": 2.16},
]


def build_normalized_nodes() -> list[dict[str, Any]]:
    """Return the 50 US nodes sorted by descending weight with sum(weight) == 1.0."""
    assert len(RAW_US_NODES) == 50, f"Expected 50 nodes, got {len(RAW_US_NODES)}"
    total_raw = sum(n["raw_weight"] for n in RAW_US_NODES)
    nodes = sorted(RAW_US_NODES, key=lambda n: n["raw_weight"], reverse=True)
    normalized: list[dict[str, Any]] = []
    running = 0.0
    for idx, n in enumerate(nodes):
        w = round(n["raw_weight"] / total_raw, 8)
        running += w
        normalized.append(
            {
                "rank": idx + 1,
                "city": n["city"],
                "state": n["state"],
                "region": n["region"],
                "lat": n["lat"],
                "lon": n["lon"],
                "weight": w,
            }
        )
    # Absorb tiny rounding residual into the top node so sum is exact 1.0
    residual = round(1.0 - running, 8)
    normalized[0]["weight"] = round(normalized[0]["weight"] + residual, 8)
    weight_sum = sum(n["weight"] for n in normalized)
    assert abs(weight_sum - 1.0) < 1e-9, f"Weights do not sum to 1.0: {weight_sum}"
    return normalized


def create_http_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": "natgas-weather-tracker/1.0 (+github-actions)",
            "Accept": "application/json",
            "Connection": "close",
        }
    )
    return session


OPEN_METEO_META_URLS = {
    "gfs": "https://api.open-meteo.com/data/ncep_gfs025/static/meta.json",
    "ecmwf": "https://api.open-meteo.com/data/ecmwf_ifs025/static/meta.json",
    "aifs": "https://api.open-meteo.com/data/ecmwf_aifs025_single/static/meta.json",
}


def http_get_json(
    session: requests.Session,
    url: str,
    params: dict[str, Any] | None = None,
    timeout: int | tuple[int, int] = (25, 60),
    retries: int = 3,
) -> Any:
    """GET JSON with polite backoff on transient network/5xx errors (no retry on 429/400)."""
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            resp = session.get(url, params=params, timeout=timeout)
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code in (400, 404, 429):
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:220]}")
            last_err = RuntimeError(f"HTTP {resp.status_code}: {resp.text[:220]}")
        except requests.RequestException as exc:
            last_err = exc
        if attempt < retries:
            sleep_s = 3 * (2 ** (attempt - 1))
            logger.warning("Request retry %d/%d after error (sleep %ds): %s", attempt, retries, sleep_s, last_err)
            time.sleep(sleep_s)
    raise RuntimeError(f"Failed GET {url}: {last_err}")


def fetch_open_meteo_meta(session: requests.Session) -> dict[str, Any]:
    """
    Query Open-Meteo's lightweight static meta.json endpoints (0 API rate-limit cost)
    to inspect the exact initialization & availability timestamps of GFS and ECMWF runs.
    """
    meta: dict[str, Any] = {}
    for key, url in OPEN_METEO_META_URLS.items():
        try:
            data = http_get_json(session, url, params=None, timeout=(15, 25), retries=2)
            init_ts = data.get("last_run_initialisation_time")
            avail_ts = data.get("last_run_availability_time")
            if init_ts and avail_ts:
                init_dt = datetime.fromtimestamp(init_ts, timezone.utc)
                avail_dt = datetime.fromtimestamp(avail_ts, timezone.utc)
                meta[key] = {
                    "init_utc": init_dt.isoformat(),
                    "avail_utc": avail_dt.isoformat(),
                    "cycle": f"{init_dt.hour:02d}z",
                    "run_tag": init_dt.strftime("%Y-%m-%dT%HZ"),
                }
        except Exception as exc:
            logger.warning("Could not fetch meta.json for %s (non-fatal): %s", key, exc)
    return meta


def has_newer_model_run(live_meta: dict[str, Any], saved_meta: dict[str, Any] | None) -> list[str]:
    """Return list of model keys ('gfs', 'ecmwf') whose live meta.json is newer than saved_meta."""
    if not saved_meta:
        return ["gfs", "ecmwf"]
    updated: list[str] = []
    for key in ("gfs", "ecmwf"):
        live_m = live_meta.get(key)
        saved_m = saved_meta.get(key) if isinstance(saved_meta, dict) else None
        if not live_m:
            continue
        if not saved_m:
            updated.append(key)
            continue
        if live_m.get("init_utc", "") > saved_m.get("init_utc", "") or live_m.get("avail_utc", "") > saved_m.get("avail_utc", ""):
            updated.append(key)
    return updated


def wait_for_new_model_run(
    session: requests.Session,
    saved_meta: dict[str, Any] | None,
    max_wait_minutes: int = 30,
    poll_interval_seconds: int = 60,
) -> tuple[dict[str, Any], list[str]]:
    """
    Poll Open-Meteo's static meta.json every minute until either GFS or ECMWF
    publishes a newer run than saved_meta (up to max_wait_minutes).
    """
    deadline = time.monotonic() + max_wait_minutes * 60
    attempt = 0
    while True:
        attempt += 1
        live_meta = fetch_open_meteo_meta(session)
        if not live_meta:
            logger.warning("meta.json unavailable; proceeding with standard fetch.")
            return live_meta, ["gfs", "ecmwf"]

        updated = has_newer_model_run(live_meta, saved_meta)
        if updated:
            logger.info(
                "New model run detected on poll #%d: %s (GFS=%s avail %s | ECMWF=%s avail %s)",
                attempt,
                ",".join(updated),
                live_meta.get("gfs", {}).get("run_tag"),
                live_meta.get("gfs", {}).get("avail_utc"),
                live_meta.get("ecmwf", {}).get("run_tag"),
                live_meta.get("ecmwf", {}).get("avail_utc"),
            )
            if attempt > 1:
                # Brief pause so Open-Meteo CDN edge caches finish propagating the fresh run
                time.sleep(15)
            return live_meta, updated

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            logger.info(
                "No new GFS/ECMWF run appeared within %d min (latest still GFS=%s, ECMWF=%s).",
                max_wait_minutes,
                live_meta.get("gfs", {}).get("run_tag"),
                live_meta.get("ecmwf", {}).get("run_tag"),
            )
            return live_meta, []

        sleep_s = min(poll_interval_seconds, max(5, int(remaining)))
        logger.info(
            "Poll #%d: no new run yet (GFS=%s, ECMWF=%s). Rechecking in %ds (%.0fm left)...",
            attempt,
            live_meta.get("gfs", {}).get("run_tag"),
            live_meta.get("ecmwf", {}).get("run_tag"),
            sleep_s,
            remaining / 60.0,
        )
        time.sleep(sleep_s)


def calc_degree_days(t_max: float | None, t_min: float | None) -> tuple[float, float, float, float] | None:
    """Return (avg_temp_f, hdd, cdd, tdd) from daily Tmax and Tmin in Fahrenheit."""
    if t_max is None or t_min is None:
        return None
    if math.isnan(t_max) or math.isnan(t_min):
        return None
    t_avg = (t_max + t_min) / 2.0
    hdd = max(0.0, BASE_TEMP_F - t_avg)
    cdd = max(0.0, t_avg - BASE_TEMP_F)
    tdd = hdd + cdd
    return t_avg, hdd, cdd, tdd


def fetch_open_meteo_batch(
    session: requests.Session,
    nodes: list[dict[str, Any]],
    model_id: str,
    forecast_days: int,
) -> list[dict[str, Any]]:
    """Fetch daily Tmax/Tmin (°F) for all 50 US nodes in 1 batch call (with 2x25 and 5x10 fallbacks)."""
    def _fetch_slice(sub_nodes: list[dict[str, Any]], retries: int) -> list[dict[str, Any]]:
        lats = ",".join(f"{n['lat']:.4f}" for n in sub_nodes)
        lons = ",".join(f"{n['lon']:.4f}" for n in sub_nodes)
        params = {
            "latitude": lats,
            "longitude": lons,
            "daily": "temperature_2m_max,temperature_2m_min",
            "temperature_unit": "fahrenheit",
            "models": model_id,
            "forecast_days": forecast_days,
            "timezone": "UTC",
        }
        data = http_get_json(session, OPEN_METEO_FORECAST_URL, params, timeout=(25, 60), retries=retries)
        if isinstance(data, dict) and len(sub_nodes) == 1:
            return [data]
        if not isinstance(data, list) or len(data) != len(sub_nodes):
            raise RuntimeError(f"Unexpected batch response length for {model_id}: {type(data)}")
        return data

    logger.info("Fetching %s (%d days) for %d US nodes in 1 batch call...", model_id, forecast_days, len(nodes))
    try:
        return _fetch_slice(nodes, retries=2)
    except Exception as exc:
        logger.warning("Single 50-node batch failed for %s (%s); retrying in 2x25 batches...", model_id, exc)
        try:
            mid = len(nodes) // 2
            return _fetch_slice(nodes[:mid], retries=2) + _fetch_slice(nodes[mid:], retries=2)
        except Exception as exc2:
            logger.warning("2x25 batch failed for %s (%s); falling back to 5x10 chunks...", model_id, exc2)
            out: list[dict[str, Any]] = []
            for start in range(0, len(nodes), 10):
                out.extend(_fetch_slice(nodes[start:start + 10], retries=3))
                time.sleep(0.5)
            return out


def analyze_model_batch(
    nodes: list[dict[str, Any]],
    batch_payload: list[dict[str, Any]],
    model_name: str,
    model_id: str,
    max_days: int,
) -> dict[str, Any]:
    """Compute daily weighted US HDD/CDD/TDD, trading windows, and per-city 15d metrics."""
    times = batch_payload[0]["daily"]["time"][:max_days]
    num_days = len(times)

    daily_rows: list[dict[str, Any]] = []
    # Per-city accumulators over first 15 days (or available days)
    city_days_limit = min(15, num_days)
    city_metrics: list[dict[str, Any]] = [
        {"hdd_15d": 0.0, "cdd_15d": 0.0, "tdd_15d": 0.0, "temp_sum": 0.0, "valid_days": 0}
        for _ in nodes
    ]

    for d_idx in range(num_days):
        w_temp = 0.0
        w_hdd = 0.0
        w_cdd = 0.0
        w_tdd = 0.0
        valid_weight = 0.0

        for c_idx, node in enumerate(nodes):
            daily = batch_payload[c_idx]["daily"]
            tmax_list = daily.get("temperature_2m_max", [])
            tmin_list = daily.get("temperature_2m_min", [])
            tmax = tmax_list[d_idx] if d_idx < len(tmax_list) else None
            tmin = tmin_list[d_idx] if d_idx < len(tmin_list) else None
            dd = calc_degree_days(tmax, tmin)
            if dd is None:
                continue
            t_avg, hdd, cdd, tdd = dd
            w = node["weight"]
            w_temp += w * t_avg
            w_hdd += w * hdd
            w_cdd += w * cdd
            w_tdd += w * tdd
            valid_weight += w

            if d_idx < city_days_limit:
                cm = city_metrics[c_idx]
                cm["hdd_15d"] += hdd
                cm["cdd_15d"] += cdd
                cm["tdd_15d"] += tdd
                cm["temp_sum"] += t_avg
                cm["valid_days"] += 1

        if valid_weight <= 0.0:
            continue

        # Re-normalize only if a city had a missing value on an edge day
        scale = 1.0 / valid_weight
        daily_rows.append(
            {
                "day": d_idx + 1,
                "date": times[d_idx],
                "avg_temp_f": round(w_temp * scale, 2),
                "hdd": round(w_hdd * scale, 2),
                "cdd": round(w_cdd * scale, 2),
                "tdd": round(w_tdd * scale, 2),
            }
        )

    def sum_window(start_idx: int, end_idx: int) -> dict[str, float]:
        subset = daily_rows[start_idx:end_idx]
        if not subset:
            return {"hdd": 0.0, "cdd": 0.0, "tdd": 0.0, "avg_temp_f": 0.0, "days": 0}
        return {
            "hdd": round(sum(r["hdd"] for r in subset), 2),
            "cdd": round(sum(r["cdd"] for r in subset), 2),
            "tdd": round(sum(r["tdd"] for r in subset), 2),
            "avg_temp_f": round(sum(r["avg_temp_f"] for r in subset) / len(subset), 2),
            "days": len(subset),
        }

    windows: dict[str, Any] = {
        "days_1_7": sum_window(0, 7),
        "days_8_15": sum_window(7, 15),
        "total_15d": sum_window(0, 15),
    }
    if len(daily_rows) >= 16:
        windows["total_16d"] = sum_window(0, 16)
    else:
        windows["total_16d"] = None

    per_city_summary = []
    for c_idx, cm in enumerate(city_metrics):
        vd = max(1, cm["valid_days"])
        per_city_summary.append(
            {
                "avg_temp_f": round(cm["temp_sum"] / vd, 1),
                "hdd_15d": round(cm["hdd_15d"], 1),
                "cdd_15d": round(cm["cdd_15d"], 1),
                "tdd_15d": round(cm["tdd_15d"], 1),
            }
        )

    return {
        "name": model_name,
        "model_id": model_id,
        "horizon_days": len(daily_rows),
        "start_date": daily_rows[0]["date"] if daily_rows else None,
        "end_date": daily_rows[-1]["date"] if daily_rows else None,
        "windows": windows,
        "daily": daily_rows,
        "_per_city": per_city_summary,
    }


def fetch_seasonal_week3_4(
    session: requests.Session,
    nodes: list[dict[str, Any]],
    ref_15d_avg_temp: float | None,
) -> dict[str, Any]:
    """Fetch 30-day seasonal outlook (ECMWF SEAS5 ensemble mean) for Days 16-30."""
    lats = ",".join(f"{n['lat']:.4f}" for n in nodes)
    lons = ",".join(f"{n['lon']:.4f}" for n in nodes)
    params = {
        "latitude": lats,
        "longitude": lons,
        "daily": "temperature_2m_max,temperature_2m_min",
        "temperature_unit": "fahrenheit",
        "models": "ecmwf_seas5",
        "forecast_days": 30,
        "timezone": "UTC",
    }
    try:
        logger.info("Fetching ECMWF SEAS5 30-day seasonal outlook (Days 16-30)...")
        data = http_get_json(session, OPEN_METEO_SEASONAL_URL, params, timeout=45, retries=2)
        if not isinstance(data, list) or len(data) != len(nodes):
            raise RuntimeError("Invalid seasonal batch payload")

        times = data[0]["daily"]["time"]
        num_days = min(30, len(times))
        if num_days <= 15:
            return {"available": False, "reason": "Insufficient seasonal days"}

        max_keys = [k for k in data[0]["daily"].keys() if k.startswith("temperature_2m_max")]
        min_keys = [k for k in data[0]["daily"].keys() if k.startswith("temperature_2m_min")]

        daily_w34: list[dict[str, Any]] = []
        for d_idx in range(15, num_days):
            w_temp = 0.0
            w_hdd = 0.0
            w_cdd = 0.0
            w_tdd = 0.0
            valid_weight = 0.0

            for c_idx, node in enumerate(nodes):
                daily = data[c_idx]["daily"]
                tmax_vals = [
                    daily[k][d_idx]
                    for k in max_keys
                    if d_idx < len(daily.get(k, [])) and daily[k][d_idx] is not None
                ]
                tmin_vals = [
                    daily[k][d_idx]
                    for k in min_keys
                    if d_idx < len(daily.get(k, [])) and daily[k][d_idx] is not None
                ]
                if not tmax_vals or not tmin_vals:
                    continue
                t_max_mean = sum(tmax_vals) / len(tmax_vals)
                t_min_mean = sum(tmin_vals) / len(tmin_vals)
                dd = calc_degree_days(t_max_mean, t_min_mean)
                if dd is None:
                    continue
                t_avg, hdd, cdd, tdd = dd
                w = node["weight"]
                w_temp += w * t_avg
                w_hdd += w * hdd
                w_cdd += w * cdd
                w_tdd += w * tdd
                valid_weight += w

            if valid_weight <= 0:
                continue
            scale = 1.0 / valid_weight
            daily_w34.append(
                {
                    "day": d_idx + 1,
                    "date": times[d_idx],
                    "avg_temp_f": round(w_temp * scale, 2),
                    "hdd": round(w_hdd * scale, 2),
                    "cdd": round(w_cdd * scale, 2),
                    "tdd": round(w_tdd * scale, 2),
                }
            )

        if not daily_w34:
            return {"available": False, "reason": "No valid seasonal data"}

        def agg(rows: list[dict[str, Any]]) -> dict[str, float]:
            if not rows:
                return {"hdd": 0.0, "cdd": 0.0, "tdd": 0.0, "avg_temp_f": 0.0, "days": 0}
            return {
                "hdd": round(sum(r["hdd"] for r in rows), 2),
                "cdd": round(sum(r["cdd"] for r in rows), 2),
                "tdd": round(sum(r["tdd"] for r in rows), 2),
                "avg_temp_f": round(sum(r["avg_temp_f"] for r in rows) / len(rows), 2),
                "days": len(rows),
            }

        week3 = agg(daily_w34[:7])   # Days 16-22
        week4 = agg(daily_w34[7:])   # Days 23-30
        total_16_30 = agg(daily_w34)
        temp_diff = (
            round(total_16_30["avg_temp_f"] - ref_15d_avg_temp, 2)
            if ref_15d_avg_temp is not None
            else None
        )

        return {
            "available": True,
            "model": "ECMWF SEAS5",
            "model_id": "ecmwf_seas5",
            "ensemble_members": len(max_keys),
            "start_date": daily_w34[0]["date"],
            "end_date": daily_w34[-1]["date"],
            "week3": week3,
            "week4": week4,
            "total_16_30": total_16_30,
            "vs_15d_avg_temp_diff_f": temp_diff,
            "daily": daily_w34,
        }
    except Exception as exc:
        logger.warning("Seasonal Week 3-4 API unavailable (non-fatal): %s", exc)
        return {"available": False, "reason": str(exc)}


def fetch_previous_runs_backfill(
    session: requests.Session,
    nodes: list[dict[str, Any]],
    ng_history_14d: list[dict[str, Any]],
    now_utc: datetime,
    days_back: int = 5,
) -> list[dict[str, Any]]:
    """
    Use Open-Meteo Previous Runs API (hourly temperature_2m_previous_day1..N)
    to immediately bootstrap recent daily model history when history.json is new.
    Aggregates hourly values per UTC day into daily Tmax/Tmin (°F) so the exact
    same HDD/CDD/TDD formula applies. Gracefully returns [] on 429/errors.
    """
    lats = ",".join(f"{n['lat']:.4f}" for n in nodes)
    lons = ",".join(f"{n['lon']:.4f}" for n in nodes)
    hourly_param = ",".join(f"temperature_2m_previous_day{k}" for k in range(1, days_back + 1))

    model_payloads: dict[str, list[dict[str, Any]]] = {}
    for key, model_id, fdays in [("gfs", "gfs_seamless", 16), ("ecmwf", "ecmwf_ifs025", 15)]:
        params = {
            "latitude": lats,
            "longitude": lons,
            "hourly": hourly_param,
            "temperature_unit": "fahrenheit",
            "models": model_id,
            "forecast_days": fdays,
            "past_days": days_back,
            "timezone": "UTC",
        }
        try:
            logger.info("Bootstrapping previous %d daily runs for %s via previous-runs-api...", days_back, model_id)
            payload = http_get_json(session, OPEN_METEO_PREV_RUNS_URL, params, timeout=45, retries=1)
            if isinstance(payload, list) and len(payload) == len(nodes):
                model_payloads[key] = payload
        except Exception as exc:
            logger.warning("Previous Runs API backfill skipped for %s (non-fatal): %s", model_id, exc)
            return []

    if "gfs" not in model_payloads or "ecmwf" not in model_payloads:
        return []

    # Map date -> NG=F closing price for historical alignment
    price_by_date = {row["date"]: row["close"] for row in ng_history_14d}
    sorted_price_dates = sorted(price_by_date.keys())

    def closest_ng_price(date_str: str) -> float | None:
        if date_str in price_by_date:
            return price_by_date[date_str]
        earlier = [d for d in sorted_price_dates if d <= date_str]
        if earlier:
            return price_by_date[earlier[-1]]
        return price_by_date[sorted_price_dates[0]] if sorted_price_dates else None

    # Pre-group hourly indices by YYYY-MM-DD for each model
    day_index_groups: dict[str, list[tuple[str, list[int]]]] = {}
    for key in ("gfs", "ecmwf"):
        times = model_payloads[key][0]["hourly"]["time"]
        grouped: dict[str, list[int]] = {}
        for idx, ts in enumerate(times):
            day_str = ts[:10]
            grouped.setdefault(day_str, []).append(idx)
        day_index_groups[key] = [(d, idxs) for d, idxs in sorted(grouped.items()) if len(idxs) >= 18]

    backfilled: list[dict[str, Any]] = []
    # Build chronological runs from oldest (days_back ago) to newest (1 day ago)
    for k in range(days_back, 0, -1):
        run_dt = (now_utc - timedelta(days=k)).replace(hour=12, minute=0, second=0, microsecond=0)
        run_date_str = run_dt.strftime("%Y-%m-%d")
        col = f"temperature_2m_previous_day{k}"

        entry_models: dict[str, dict[str, Any]] = {}
        valid_entry = True

        for key, max_horizon in [("gfs", 16), ("ecmwf", 15)]:
            payload = model_payloads[key]
            day_groups = [dg for dg in day_index_groups[key] if dg[0] >= run_date_str][:max_horizon]
            if len(day_groups) < 14:
                valid_entry = False
                break

            daily_dd = []
            daily_map: dict[str, dict[str, float]] = {}
            for day_date, hr_indices in day_groups:
                w_temp = w_hdd = w_cdd = w_tdd = valid_w = 0.0
                for c_idx, node in enumerate(nodes):
                    series = payload[c_idx]["hourly"].get(col, [])
                    day_vals = [series[i] for i in hr_indices if i < len(series) and series[i] is not None]
                    if len(day_vals) < 12:
                        continue
                    dd = calc_degree_days(max(day_vals), min(day_vals))
                    if dd is None:
                        continue
                    t_avg, hdd, cdd, tdd = dd
                    w = node["weight"]
                    w_temp += w * t_avg
                    w_hdd += w * hdd
                    w_cdd += w * cdd
                    w_tdd += w * tdd
                    valid_w += w
                if valid_w > 0:
                    sc = 1.0 / valid_w
                    h_val = round(w_hdd * sc, 2)
                    c_val = round(w_cdd * sc, 2)
                    t_val = round(w_temp * sc, 1)
                    daily_dd.append((w_hdd * sc, w_cdd * sc, w_tdd * sc))
                    daily_map[day_date] = {"h": h_val, "c": c_val, "t": t_val}

            if len(daily_dd) < 14:
                valid_entry = False
                break

            def sum_slice(s: int, e: int) -> tuple[float, float, float]:
                sl = daily_dd[s:e]
                return (
                    round(sum(x[0] for x in sl), 2),
                    round(sum(x[1] for x in sl), 2),
                    round(sum(x[2] for x in sl), 2),
                )

            d17 = sum_slice(0, 7)
            d815 = sum_slice(7, 15)
            d15 = sum_slice(0, 15)
            d16 = sum_slice(0, 16) if len(daily_dd) >= 16 else (None, None, None)

            entry_models[key] = {
                "days_1_7_hdd": d17[0],
                "days_8_15_hdd": d815[0],
                "total_15d_hdd": d15[0],
                "total_16d_hdd": d16[0],
                "days_1_7_cdd": d17[1],
                "days_8_15_cdd": d815[1],
                "total_15d_cdd": d15[1],
                "days_1_7_tdd": d17[2],
                "days_8_15_tdd": d815[2],
                "total_15d_tdd": d15[2],
                "total_16d_tdd": d16[2],
                "daily": daily_map,
            }

        if valid_entry:
            backfilled.append(
                {
                    "timestamp_utc": run_dt.isoformat(),
                    "run_id": f"{run_date_str}T12Z",
                    "run_cycle": "12z",
                    "source": "previous_runs_backfill",
                    "ng_price": closest_ng_price(run_date_str),
                    "ng_change_pct": None,
                    "gfs": entry_models["gfs"],
                    "ecmwf": entry_models["ecmwf"],
                }
            )

    logger.info("Successfully backfilled %d historical runs via previous-runs-api.", len(backfilled))
    return backfilled


def is_nymex_ng_market_open(now_utc: datetime, last_intraday_utc: datetime | None) -> bool:
    """
    NYMEX Natural Gas Futures (NG=F) trade electronically Sunday 18:00 ET through
    Friday 17:00 ET, with a daily 60-minute maintenance break 17:00-18:00 ET.
    Also detects US holidays by checking staleness of the latest intraday bar.
    """
    et = now_utc.astimezone(ZoneInfo("America/New_York"))
    wd = et.weekday()  # Mon=0 .. Sun=6
    hour = et.hour

    # Saturday: closed all day
    if wd == 5:
        return False
    # Sunday: closed until 18:00 ET
    if wd == 6 and hour < 18:
        return False
    # Friday: closed from 17:00 ET onwards
    if wd == 4 and hour >= 17:
        return False
    # Mon-Thu daily settlement/maintenance break 17:00-18:00 ET
    if wd in (0, 1, 2, 3) and hour == 17:
        return False

    # Holiday check: if intraday bar is older than 3 hours during normal hours, treat as closed
    if last_intraday_utc is not None:
        age_minutes = (now_utc - last_intraday_utc).total_seconds() / 60.0
        if age_minutes > 180:
            return False

    return True


def fetch_natural_gas_data(now_utc: datetime, existing_latest: dict[str, Any] | None) -> dict[str, Any]:
    """Fetch Henry Hub Natural Gas Futures (NG=F) quote and 14-day history via yfinance."""
    logger.info("Fetching Natural Gas futures (NG=F) via yfinance...")
    try:
        ticker = yf.Ticker("NG=F")
        daily_df = ticker.history(period="1mo", interval="1d", auto_adjust=False)
        if daily_df is None or daily_df.empty:
            raise RuntimeError("Empty daily history returned by yfinance for NG=F")

        daily_df = daily_df.dropna(subset=["Close"])
        # Build 14-day history (last 14 trading sessions)
        tail_df = daily_df.tail(14)
        history_14d: list[dict[str, Any]] = []
        for ts, row in tail_df.iterrows():
            history_14d.append(
                {
                    "date": ts.strftime("%Y-%m-%d"),
                    "open": round(float(row["Open"]), 3),
                    "high": round(float(row["High"]), 3),
                    "low": round(float(row["Low"]), 3),
                    "close": round(float(row["Close"]), 3),
                    "volume": int(row["Volume"]) if not math.isnan(float(row["Volume"])) else 0,
                }
            )

        # Fetch 14-day hourly intraday bars for exact release-time matching & post-run reaction analysis
        history_hourly: list[dict[str, Any]] = []
        try:
            hourly_df = ticker.history(period="14d", interval="1h", auto_adjust=False)
            if hourly_df is not None and not hourly_df.empty:
                hourly_df = hourly_df.dropna(subset=["Close"])
                for ts, row in hourly_df.tail(260).iterrows():
                    utc_iso = ts.to_pydatetime().astimezone(timezone.utc).replace(microsecond=0).isoformat()
                    history_hourly.append(
                        {
                            "t": utc_iso,
                            "c": round(float(row["Close"]), 3),
                            "h": round(float(row["High"]), 3),
                            "l": round(float(row["Low"]), 3),
                        }
                    )
        except Exception as hr_exc:
            logger.debug("Hourly NG=F fetch failed (non-fatal): %s", hr_exc)

        # Also check 15m intraday bars for freshest live quote & holiday/market status check
        last_intraday_utc: datetime | None = None
        intraday_price: float | None = None
        intraday_high: float | None = None
        intraday_low: float | None = None
        try:
            intra_df = ticker.history(period="5d", interval="15m", auto_adjust=False)
            if intra_df is not None and not intra_df.empty:
                intra_df = intra_df.dropna(subset=["Close"])
                if not intra_df.empty:
                    last_ts = intra_df.index[-1]
                    last_intraday_utc = last_ts.to_pydatetime().astimezone(timezone.utc)
                    intraday_price = float(intra_df["Close"].iloc[-1])
                    # Current trading session date (ET) high/low
                    latest_day = last_ts.date()
                    same_day = intra_df[intra_df.index.date == latest_day]
                    if not same_day.empty:
                        intraday_high = float(same_day["High"].max())
                        intraday_low = float(same_day["Low"].min())
        except Exception as intra_exc:
            logger.debug("Intraday NG=F fetch fallback to daily: %s", intra_exc)

        latest_daily = daily_df.iloc[-1]
        prev_daily = daily_df.iloc[-2] if len(daily_df) >= 2 else latest_daily

        price = intraday_price if intraday_price is not None else float(latest_daily["Close"])
        prev_close = float(prev_daily["Close"])
        day_low = min(float(latest_daily["Low"]), intraday_low) if intraday_low is not None else float(latest_daily["Low"])
        day_high = max(float(latest_daily["High"]), intraday_high) if intraday_high is not None else float(latest_daily["High"])

        change_abs = price - prev_close
        change_pct = (change_abs / prev_close * 100.0) if prev_close else 0.0
        market_open = is_nymex_ng_market_open(now_utc, last_intraday_utc)
        quote_time = (
            last_intraday_utc.isoformat()
            if last_intraday_utc is not None
            else daily_df.index[-1].to_pydatetime().astimezone(timezone.utc).isoformat()
        )

        return {
            "ticker": "NG=F",
            "name": "Henry Hub Natural Gas Futures",
            "unit": "$/MMBtu",
            "price": round(price, 3),
            "prev_close": round(prev_close, 3),
            "change_abs": round(change_abs, 3),
            "change_pct": round(change_pct, 2),
            "day_low": round(day_low, 3),
            "day_high": round(day_high, 3),
            "market_open": market_open,
            "market_status": "Market Open" if market_open else "Market Closed",
            "quote_time_utc": quote_time,
            "history_14d": history_14d,
            "history_hourly": history_hourly,
        }
    except Exception as exc:
        logger.warning("yfinance NG=F fetch failed: %s", exc)
        if existing_latest and existing_latest.get("natural_gas"):
            cached = dict(existing_latest["natural_gas"])
            cached["market_open"] = False
            cached["market_status"] = "Market Closed"
            cached.setdefault("history_hourly", [])
            return cached
        return {
            "ticker": "NG=F",
            "name": "Henry Hub Natural Gas Futures",
            "unit": "$/MMBtu",
            "price": None,
            "prev_close": None,
            "change_abs": None,
            "change_pct": None,
            "day_low": None,
            "day_high": None,
            "market_open": False,
            "market_status": "Market Closed",
            "quote_time_utc": now_utc.isoformat(),
            "history_14d": [],
            "history_hourly": [],
        }


def determine_season_mode(now_utc: datetime, total_15d_hdd: float, total_15d_cdd: float) -> tuple[str, str]:
    """Determine dominant gas demand season and primary degree-day metric."""
    month = now_utc.month
    if month in (11, 12, 1, 2, 3) or total_15d_hdd >= total_15d_cdd * 1.35:
        return "heating", "hdd"
    if month in (6, 7, 8, 9) or total_15d_cdd >= total_15d_hdd * 1.35:
        return "cooling", "cdd"
    return "shoulder", "tdd"


def classify_signal(delta_value: float | None, season_mode: str) -> dict[str, str]:
    """Classify run-to-run change as Bullish, Bearish, or Neutral for Natural Gas."""
    if delta_value is None:
        return {
            "bias": "Neutral",
            "label_sk": "Prvý beh (bez delty)",
            "reason_sk": "Čaká sa na ďalší beh modelu pre výpočet zmeny.",
        }
    if abs(delta_value) < 1.0:
        return {
            "bias": "Neutral",
            "label_sk": "Neutrálny (bez zmeny)",
            "reason_sk": "Zmena pod 1.0 DD – minimálny dopad na dopyt po plyne.",
        }
    if delta_value > 0:
        if season_mode == "heating":
            reason = "Ochladenie (nárast HDD) – vyšší dopyt po vykurovaní."
        elif season_mode == "cooling":
            reason = "Oteplenie (nárast CDD) – vyšší dopyt po klimatizácii."
        else:
            reason = "Nárast TDD – vyšší celkový energetický dopyt."
        return {"bias": "Bullish", "label_sk": "Bullish (vyšší dopyt)", "reason_sk": reason}
    else:
        if season_mode == "heating":
            reason = "Oteplenie (pokles HDD) – nižší dopyt po vykurovaní."
        elif season_mode == "cooling":
            reason = "Ochladenie (pokles CDD) – nižší dopyt po chladení."
        else:
            reason = "Pokles TDD – miernejšie počasie, nižší dopyt."
        return {"bias": "Bearish", "label_sk": "Bearish (nižší dopyt)", "reason_sk": reason}


def get_synoptic_cycle(now_utc: datetime) -> tuple[str, str]:
    """
    Map current UTC time to the exact GFS/ECMWF model release window:
      05:xx UTC -> 00z GFS | 07:xx UTC -> 00z EC | 11:xx UTC -> 06z GFS
      17:xx UTC -> 12z GFS | 19:xx UTC -> 12z EC | 23:xx UTC -> 18z GFS
    """
    h = now_utc.hour
    date_str = now_utc.strftime("%Y-%m-%d")
    if 4 <= h < 7:
        return "00z GFS", f"{date_str}T00Z-GFS"
    if 7 <= h < 10:
        return "00z EC", f"{date_str}T00Z-EC"
    if 10 <= h < 16:
        return "06z GFS", f"{date_str}T06Z-GFS"
    if 16 <= h < 19:
        return "12z GFS", f"{date_str}T12Z-GFS"
    if 19 <= h < 22:
        return "12z EC", f"{date_str}T12Z-EC"
    # 22..23 UTC -> same day 18z GFS; 00..03 UTC -> previous day 18z GFS
    if h < 4:
        prev_date = (now_utc - timedelta(days=1)).strftime("%Y-%m-%d")
        return "18z GFS", f"{prev_date}T18Z-GFS"
    return "18z GFS", f"{date_str}T18Z-GFS"


def compute_deltas_for_model(
    current_windows: dict[str, Any],
    history_runs: list[dict[str, Any]],
    model_key: str,
    now_utc: datetime,
    current_run_id: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compute deltas vs previous actually-changed run and vs run closest to 24h ago."""
    cur_hdd = current_windows["total_15d"]["hdd"]
    cur_cdd = current_windows["total_15d"]["cdd"]
    earlier = [
        r for r in history_runs
        if r.get("run_id") != current_run_id
        and isinstance(r.get(model_key), dict)
        and r[model_key].get("data_changed") is not False
        and (
            abs(float(r[model_key].get("total_15d_hdd", -999)) - cur_hdd) > 0.02
            or abs(float(r[model_key].get("total_15d_cdd", -999)) - cur_cdd) > 0.02
        )
    ]

    def diff_against(ref_run: dict[str, Any] | None) -> dict[str, Any]:
        if ref_run is None:
            return {
                "available": False,
                "ref_timestamp_utc": None,
                "ref_run_cycle": None,
                "hours_ago": None,
                "days_1_7_hdd": None,
                "days_8_15_hdd": None,
                "total_15d_hdd": None,
                "total_16d_hdd": None,
                "days_1_7_cdd": None,
                "days_8_15_cdd": None,
                "total_15d_cdd": None,
                "days_1_7_tdd": None,
                "days_8_15_tdd": None,
                "total_15d_tdd": None,
                "total_16d_tdd": None,
            }
        ref_m = ref_run[model_key]
        ref_dt = datetime.fromisoformat(ref_run["timestamp_utc"])
        hrs = round((now_utc - ref_dt).total_seconds() / 3600.0, 1)

        def sub(cur_val: float | None, ref_val: float | None) -> float | None:
            if cur_val is None or ref_val is None:
                return None
            return round(cur_val - ref_val, 2)

        cur_16 = current_windows.get("total_16d")
        return {
            "available": True,
            "ref_timestamp_utc": ref_run["timestamp_utc"],
            "ref_run_cycle": ref_run.get("run_cycle"),
            "hours_ago": hrs,
            "days_1_7_hdd": sub(current_windows["days_1_7"]["hdd"], ref_m.get("days_1_7_hdd")),
            "days_8_15_hdd": sub(current_windows["days_8_15"]["hdd"], ref_m.get("days_8_15_hdd")),
            "total_15d_hdd": sub(current_windows["total_15d"]["hdd"], ref_m.get("total_15d_hdd")),
            "total_16d_hdd": sub(cur_16["hdd"] if cur_16 else None, ref_m.get("total_16d_hdd")),
            "days_1_7_cdd": sub(current_windows["days_1_7"]["cdd"], ref_m.get("days_1_7_cdd")),
            "days_8_15_cdd": sub(current_windows["days_8_15"]["cdd"], ref_m.get("days_8_15_cdd")),
            "total_15d_cdd": sub(current_windows["total_15d"]["cdd"], ref_m.get("total_15d_cdd")),
            "days_1_7_tdd": sub(current_windows["days_1_7"]["tdd"], ref_m.get("days_1_7_tdd")),
            "days_8_15_tdd": sub(current_windows["days_8_15"]["tdd"], ref_m.get("days_8_15_tdd")),
            "total_15d_tdd": sub(current_windows["total_15d"]["tdd"], ref_m.get("total_15d_tdd")),
            "total_16d_tdd": sub(cur_16["tdd"] if cur_16 else None, ref_m.get("total_16d_tdd")),
        }

    prev_run = earlier[-1] if earlier else None

    # Find run closest to 24h ago (requiring at least 12h separation)
    target_24h = now_utc - timedelta(hours=24)
    candidates_24h = [
        r for r in earlier
        if (now_utc - datetime.fromisoformat(r["timestamp_utc"])).total_seconds() >= 12 * 3600
    ]
    run_24h = (
        min(
            candidates_24h,
            key=lambda r: abs((datetime.fromisoformat(r["timestamp_utc"]) - target_24h).total_seconds()),
        )
        if candidates_24h
        else None
    )

    return diff_against(prev_run), diff_against(run_24h)


def build_regional_and_city_tables(
    nodes: list[dict[str, Any]],
    gfs_city_metrics: list[dict[str, Any]],
    ecmwf_city_metrics: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Assemble per-city (50 rows) and per-region (6 rows) breakdowns."""
    cities_out: list[dict[str, Any]] = []
    region_acc: dict[str, dict[str, Any]] = {}

    for idx, node in enumerate(nodes):
        gm = gfs_city_metrics[idx]
        em = ecmwf_city_metrics[idx]
        w = node["weight"]
        contrib_gfs_hdd = w * gm["hdd_15d"]
        contrib_ecmwf_hdd = w * em["hdd_15d"]
        contrib_gfs_tdd = w * gm["tdd_15d"]
        contrib_ecmwf_tdd = w * em["tdd_15d"]

        cities_out.append(
            {
                "rank": node["rank"],
                "city": node["city"],
                "state": node["state"],
                "region": node["region"],
                "lat": node["lat"],
                "lon": node["lon"],
                "weight": w,
                "weight_pct": round(w * 100.0, 2),
                "gfs_avg_temp_f": gm["avg_temp_f"],
                "ecmwf_avg_temp_f": em["avg_temp_f"],
                "gfs_15d_hdd": gm["hdd_15d"],
                "ecmwf_15d_hdd": em["hdd_15d"],
                "gfs_15d_cdd": gm["cdd_15d"],
                "ecmwf_15d_cdd": em["cdd_15d"],
                "gfs_15d_tdd": gm["tdd_15d"],
                "ecmwf_15d_tdd": em["tdd_15d"],
                "hdd_diff_gfs_ecmwf": round(gm["hdd_15d"] - em["hdd_15d"], 1),
                "hdd_contribution_gfs": round(contrib_gfs_hdd, 2),
                "hdd_contribution_ecmwf": round(contrib_ecmwf_hdd, 2),
            }
        )

        reg = node["region"]
        if reg not in region_acc:
            region_acc[reg] = {
                "region": reg,
                "cities_count": 0,
                "weight": 0.0,
                "w_temp_gfs": 0.0,
                "w_temp_ecmwf": 0.0,
                "contrib_gfs_hdd": 0.0,
                "contrib_ecmwf_hdd": 0.0,
                "contrib_gfs_cdd": 0.0,
                "contrib_ecmwf_cdd": 0.0,
                "contrib_gfs_tdd": 0.0,
                "contrib_ecmwf_tdd": 0.0,
            }
        ra = region_acc[reg]
        ra["cities_count"] += 1
        ra["weight"] += w
        ra["w_temp_gfs"] += w * gm["avg_temp_f"]
        ra["w_temp_ecmwf"] += w * em["avg_temp_f"]
        ra["contrib_gfs_hdd"] += contrib_gfs_hdd
        ra["contrib_ecmwf_hdd"] += contrib_ecmwf_hdd
        ra["contrib_gfs_cdd"] += w * gm["cdd_15d"]
        ra["contrib_ecmwf_cdd"] += w * em["cdd_15d"]
        ra["contrib_gfs_tdd"] += contrib_gfs_tdd
        ra["contrib_ecmwf_tdd"] += contrib_ecmwf_tdd

    regions_out: list[dict[str, Any]] = []
    for ra in region_acc.values():
        rw = ra["weight"]
        regions_out.append(
            {
                "region": ra["region"],
                "cities_count": ra["cities_count"],
                "weight_pct": round(rw * 100.0, 2),
                "gfs_avg_temp_f": round(ra["w_temp_gfs"] / rw, 1),
                "ecmwf_avg_temp_f": round(ra["w_temp_ecmwf"] / rw, 1),
                "gfs_15d_hdd": round(ra["contrib_gfs_hdd"] / rw, 1),
                "ecmwf_15d_hdd": round(ra["contrib_ecmwf_hdd"] / rw, 1),
                "gfs_15d_cdd": round(ra["contrib_gfs_cdd"] / rw, 1),
                "ecmwf_15d_cdd": round(ra["contrib_ecmwf_cdd"] / rw, 1),
                "gfs_15d_tdd": round(ra["contrib_gfs_tdd"] / rw, 1),
                "ecmwf_15d_tdd": round(ra["contrib_ecmwf_tdd"] / rw, 1),
                "hdd_contribution_gfs": round(ra["contrib_gfs_hdd"], 2),
                "hdd_contribution_ecmwf": round(ra["contrib_ecmwf_hdd"], 2),
                "tdd_contribution_gfs": round(ra["contrib_gfs_tdd"], 2),
                "tdd_contribution_ecmwf": round(ra["contrib_ecmwf_tdd"], 2),
            }
        )
    regions_out.sort(key=lambda r: r["hdd_contribution_gfs"], reverse=True)
    return regions_out, cities_out


def load_json_if_exists(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Could not read existing %s: %s", path, exc)
        return None


def build_daily_map(daily_rows: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """Build compact YYYY-MM-DD -> {h, c, t} map for historical archival and same-day diffing."""
    return {
        row["date"]: {
            "h": round(row["hdd"], 2),
            "c": round(row["cdd"], 2),
            "t": round(row["avg_temp_f"], 1),
        }
        for row in daily_rows
    }


def compute_same_day_diff(
    cur_daily: dict[str, dict[str, float]] | None,
    ref_daily: dict[str, dict[str, float]] | None,
) -> dict[str, Any] | None:
    """Compare two forecasts ONLY across their overlapping calendar dates (zero calendar-roll distortion)."""
    if not cur_daily or not ref_daily:
        return None
    common_dates = sorted(set(cur_daily.keys()) & set(ref_daily.keys()))
    if not common_dates:
        return None

    hdd_diff = 0.0
    cdd_diff = 0.0
    tdd_diff = 0.0
    temp_diff_sum = 0.0
    by_date: list[dict[str, Any]] = []

    for dt in common_dates:
        cur = cur_daily[dt]
        ref = ref_daily[dt]
        dh = round(cur["h"] - ref["h"], 2)
        dc = round(cur["c"] - ref["c"], 2)
        dtdd = round((cur["h"] + cur["c"]) - (ref["h"] + ref["c"]), 2)
        dtemp = round(cur["t"] - ref["t"], 1)
        hdd_diff += dh
        cdd_diff += dc
        tdd_diff += dtdd
        temp_diff_sum += dtemp
        by_date.append(
            {
                "date": dt,
                "cur_hdd": cur["h"],
                "ref_hdd": ref["h"],
                "hdd_diff": dh,
                "cur_cdd": cur["c"],
                "ref_cdd": ref["c"],
                "cdd_diff": dc,
                "tdd_diff": dtdd,
                "cur_temp_f": cur["t"],
                "ref_temp_f": ref["t"],
                "temp_diff_f": dtemp,
            }
        )

    return {
        "common_days": len(common_dates),
        "start_date": common_dates[0],
        "end_date": common_dates[-1],
        "hdd_diff": round(hdd_diff, 2),
        "cdd_diff": round(cdd_diff, 2),
        "tdd_diff": round(tdd_diff, 2),
        "avg_temp_diff_f": round(temp_diff_sum / len(common_dates), 2),
        "by_date": by_date,
    }


def compute_same_day_shifts_for_model(
    cur_daily: dict[str, dict[str, float]],
    history_runs: list[dict[str, Any]],
    model_key: str,
    now_utc: datetime,
    current_run_id: str,
) -> dict[str, Any]:
    """Compute same-day overlapping shifts vs previous changed run, 24h, 72h, and 5d ago."""
    def _daily_differs(ref_daily: dict[str, dict[str, float]]) -> bool:
        common = set(cur_daily.keys()) & set(ref_daily.keys())
        if not common:
            return True
        return any(
            abs(float(cur_daily[d].get("h", 0)) - float(ref_daily[d].get("h", 0))) > 0.02
            or abs(float(cur_daily[d].get("c", 0)) - float(ref_daily[d].get("c", 0))) > 0.02
            for d in common
        )

    def _ref_ts(r: dict[str, Any]) -> str:
        return r[model_key].get("source_avail_utc") or r["timestamp_utc"]

    earlier = [
        r for r in history_runs
        if r.get("run_id") != current_run_id
        and isinstance(r.get(model_key), dict)
        and isinstance(r[model_key].get("daily"), dict)
        and r[model_key].get("data_changed") is not False
        and _daily_differs(r[model_key]["daily"])
    ]

    def pick_closest(target_hours: float, min_hours: float) -> dict[str, Any] | None:
        target_dt = now_utc - timedelta(hours=target_hours)
        cands = [
            r for r in earlier
            if (now_utc - datetime.fromisoformat(_ref_ts(r))).total_seconds() >= min_hours * 3600
        ]
        if not cands:
            return None
        return min(cands, key=lambda r: abs((datetime.fromisoformat(_ref_ts(r)) - target_dt).total_seconds()))

    def wrap(ref_run: dict[str, Any] | None) -> dict[str, Any]:
        if ref_run is None:
            return {"available": False}
        diff = compute_same_day_diff(cur_daily, ref_run[model_key].get("daily"))
        if diff is None:
            return {"available": False}
        ref_iso = _ref_ts(ref_run)
        ref_dt = datetime.fromisoformat(ref_iso)
        return {
            "available": True,
            "ref_run_id": ref_run.get("run_id"),
            "ref_timestamp_utc": ref_iso,
            "ref_run_cycle": ref_run[model_key].get("source_cycle") or ref_run.get("run_cycle"),
            "hours_ago": round((now_utc - ref_dt).total_seconds() / 3600.0, 1),
            **diff,
        }

    return {
        "vs_prev_run": wrap(earlier[-1] if earlier else None),
        "vs_24h": wrap(pick_closest(24, 12)),
        "vs_72h": wrap(pick_closest(72, 48)),
        "vs_5d": wrap(pick_closest(120, 84)),
    }


def models_data_equal(m1: dict[str, Any] | None, m2: dict[str, Any] | None) -> bool:
    """Return True if two model history snapshots contain identical forecast values."""
    if not isinstance(m1, dict) or not isinstance(m2, dict):
        return False
    for k in ("total_15d_hdd", "total_15d_cdd", "days_1_7_hdd", "days_8_15_hdd"):
        v1, v2 = m1.get(k), m2.get(k)
        if v1 is None or v2 is None:
            if v1 != v2:
                return False
        elif abs(float(v1) - float(v2)) > 0.02:
            return False
    d1 = m1.get("daily")
    d2 = m2.get("daily")
    if isinstance(d1, dict) and isinstance(d2, dict):
        if set(d1.keys()) != set(d2.keys()):
            return False
        for dt in d1:
            if abs(float(d1[dt].get("h", 0)) - float(d2[dt].get("h", 0))) > 0.02:
                return False
            if abs(float(d1[dt].get("c", 0)) - float(d2[dt].get("c", 0))) > 0.02:
                return False
    return True


def summarize_model_for_history(
    model_data: dict[str, Any],
    delta_prev: dict[str, Any],
    signal: dict[str, str],
    meta_entry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    w = model_data["windows"]
    w16 = w.get("total_16d")
    out = {
        "days_1_7_hdd": w["days_1_7"]["hdd"],
        "days_8_15_hdd": w["days_8_15"]["hdd"],
        "total_15d_hdd": w["total_15d"]["hdd"],
        "total_16d_hdd": w16["hdd"] if w16 else None,
        "days_1_7_cdd": w["days_1_7"]["cdd"],
        "days_8_15_cdd": w["days_8_15"]["cdd"],
        "total_15d_cdd": w["total_15d"]["cdd"],
        "days_1_7_tdd": w["days_1_7"]["tdd"],
        "days_8_15_tdd": w["days_8_15"]["tdd"],
        "total_15d_tdd": w["total_15d"]["tdd"],
        "total_16d_tdd": w16["tdd"] if w16 else None,
        "delta_prev_hdd": delta_prev.get("total_15d_hdd"),
        "delta_prev_cdd": delta_prev.get("total_15d_cdd"),
        "delta_prev_tdd": delta_prev.get("total_15d_tdd"),
        "signal": signal["bias"],
        "daily": build_daily_map(model_data["daily"]),
    }
    if meta_entry:
        out["source_init_utc"] = meta_entry.get("init_utc")
        out["source_avail_utc"] = meta_entry.get("avail_utc")
        out["source_cycle"] = meta_entry.get("cycle")
    return out


def ensure_model_source_timestamps(run: dict[str, Any]) -> None:
    """Populate realistic source_avail_utc on every model entry when missing (e.g. backfill/legacy)."""
    run_ts = run.get("timestamp_utc")
    is_backfill = run.get("source") == "previous_runs_backfill"
    for mkey, default_hhmm in (("gfs", "17:42:00"), ("ecmwf", "20:41:00")):
        m = run.get(mkey)
        if not isinstance(m, dict):
            continue
        if not m.get("source_avail_utc"):
            if is_backfill and isinstance(run_ts, str) and len(run_ts) >= 10:
                m["source_avail_utc"] = f"{run_ts[:10]}T{default_hhmm}+00:00"
                m.setdefault("source_cycle", "12z")
            else:
                m["source_avail_utc"] = run_ts
        if not m.get("source_cycle"):
            m["source_cycle"] = run.get("run_cycle") or ""


def enrich_history_deltas(runs: list[dict[str, Any]], season_mode: str) -> list[dict[str, Any]]:
    """
    Deduplicate runs where neither GFS nor ECMWF data changed, tag each model's
    `data_changed` flag independently, and compute rolling + same-day deltas strictly
    against the previous *changed* snapshot for that model.
    """
    runs.sort(key=lambda r: r["timestamp_utc"])
    for r in runs:
        ensure_model_source_timestamps(r)

    # 1. Remove runs where BOTH gfs and ecmwf are identical to the preceding run
    deduped: list[dict[str, Any]] = []
    for run in runs:
        if deduped:
            prev = deduped[-1]
            gfs_same = models_data_equal(run.get("gfs"), prev.get("gfs"))
            ec_same = models_data_equal(run.get("ecmwf"), prev.get("ecmwf"))
            if gfs_same and ec_same:
                # Preserve more precise meta.json source timestamps if the newer run has them
                for mkey in ("gfs", "ecmwf"):
                    if isinstance(run.get(mkey), dict) and run[mkey].get("source_init_utc"):
                        prev[mkey]["source_init_utc"] = run[mkey]["source_init_utc"]
                        prev[mkey]["source_avail_utc"] = run[mkey]["source_avail_utc"]
                        prev[mkey]["source_cycle"] = run[mkey].get("source_cycle")
                if run.get("run_id", "").startswith("GFS-"):
                    prev["run_id"] = run["run_id"]
                    prev["run_cycle"] = run["run_cycle"]
                continue
        deduped.append(run)

    # 2. Compute per-model data_changed and deltas against last actually-changed snapshot of that model
    metric_key = "total_15d_hdd" if season_mode == "heating" else ("total_15d_cdd" if season_mode == "cooling" else "total_15d_tdd")
    sd_metric_key = "hdd_diff" if season_mode == "heating" else ("cdd_diff" if season_mode == "cooling" else "tdd_diff")

    last_changed: dict[str, dict[str, Any] | None] = {"gfs": None, "ecmwf": None}

    for run in deduped:
        for mkey in ("gfs", "ecmwf"):
            cur_m = run.get(mkey)
            if not isinstance(cur_m, dict):
                continue
            prev_m = last_changed[mkey]
            if prev_m is None:
                cur_m["data_changed"] = True
                cur_m["delta_prev_hdd"] = None
                cur_m["delta_prev_cdd"] = None
                cur_m["delta_prev_tdd"] = None
                cur_m["same_day_delta_hdd"] = None
                cur_m["same_day_delta_cdd"] = None
                cur_m["same_day_delta_tdd"] = None
                cur_m["same_day_common_days"] = None
                cur_m["signal"] = "Neutral"
                last_changed[mkey] = cur_m
            elif models_data_equal(cur_m, prev_m):
                cur_m["data_changed"] = False
                cur_m["delta_prev_hdd"] = 0.0
                cur_m["delta_prev_cdd"] = 0.0
                cur_m["delta_prev_tdd"] = 0.0
                cur_m["same_day_delta_hdd"] = 0.0
                cur_m["same_day_delta_cdd"] = 0.0
                cur_m["same_day_delta_tdd"] = 0.0
                cur_m["same_day_common_days"] = len(cur_m.get("daily", {}))
                cur_m["signal"] = "Neutral"
            else:
                cur_m["data_changed"] = True
                cur_m["delta_prev_hdd"] = round(cur_m["total_15d_hdd"] - prev_m["total_15d_hdd"], 2)
                cur_m["delta_prev_cdd"] = round(cur_m["total_15d_cdd"] - prev_m["total_15d_cdd"], 2)
                cur_m["delta_prev_tdd"] = round(cur_m["total_15d_tdd"] - prev_m["total_15d_tdd"], 2)
                sd = compute_same_day_diff(cur_m.get("daily"), prev_m.get("daily"))
                if sd is not None:
                    cur_m["same_day_delta_hdd"] = sd["hdd_diff"]
                    cur_m["same_day_delta_cdd"] = sd["cdd_diff"]
                    cur_m["same_day_delta_tdd"] = sd["tdd_diff"]
                    cur_m["same_day_common_days"] = sd["common_days"]
                    primary_delta = sd[sd_metric_key]
                else:
                    cur_m["same_day_delta_hdd"] = None
                    cur_m["same_day_delta_cdd"] = None
                    cur_m["same_day_delta_tdd"] = None
                    cur_m["same_day_common_days"] = None
                    primary_delta = cur_m[metric_key] - prev_m[metric_key]
                cur_m["signal"] = classify_signal(primary_delta, season_mode)["bias"]
                last_changed[mkey] = cur_m

    return deduped


def _compute_ng_window_reaction(
    ref_dt: datetime,
    parsed_bars: list[tuple[datetime, float]],
    fallback_price: float | None = None,
) -> dict[str, Any]:
    """Match an exact UTC timestamp to the nearest hourly NG=F bar and compute +2h / +6h reactions."""
    before = [b for b in parsed_bars if b[0] <= ref_dt + timedelta(minutes=30)]
    base_bar = before[-1] if before else None
    result: dict[str, Any] = {
        "ng_price_at_source": fallback_price,
        "ng_price_time_utc": None,
        "ng_market_at_source": "closed",
        "ng_price_after_2h": None,
        "ng_reaction_2h_pct": None,
        "ng_price_after_6h": None,
        "ng_reaction_6h_abs": None,
        "ng_reaction_6h_pct": None,
        "ng_reaction_6h_hours": None,
    }
    if base_bar is not None and (ref_dt - base_bar[0]).total_seconds() <= 72 * 3600:
        base_price = base_bar[1]
        result["ng_price_at_source"] = round(base_price, 3)
        result["ng_price_time_utc"] = base_bar[0].isoformat()
        result["ng_market_at_source"] = "open" if abs((ref_dt - base_bar[0]).total_seconds()) <= 2 * 3600 else "closed"
    else:
        base_price = fallback_price

    if base_price is None or base_price <= 0:
        return result

    def find_post_bar(min_hours: float, max_hours: float) -> tuple[datetime, float] | None:
        min_dt = ref_dt + timedelta(hours=min_hours)
        max_dt = ref_dt + timedelta(hours=max_hours)
        after = [b for b in parsed_bars if min_dt <= b[0] <= max_dt]
        return after[0] if after else None

    bar_2h = find_post_bar(1.5, 4.5)
    if bar_2h is not None:
        p2 = bar_2h[1]
        result["ng_price_after_2h"] = round(p2, 3)
        result["ng_reaction_2h_pct"] = round(((p2 - base_price) / base_price) * 100.0, 2)

    bar_6h = find_post_bar(5.0, 64.0)
    if bar_6h is not None:
        p6 = bar_6h[1]
        result["ng_price_after_6h"] = round(p6, 3)
        result["ng_reaction_6h_abs"] = round(p6 - base_price, 3)
        result["ng_reaction_6h_pct"] = round(((p6 - base_price) / base_price) * 100.0, 2)
        result["ng_reaction_6h_hours"] = round((bar_6h[0] - ref_dt).total_seconds() / 3600.0, 1)

    return result


def attach_ng_reactions(
    runs: list[dict[str, Any]],
    history_hourly: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    Match each weather model's exact source_avail_utc (and run timestamp) to hourly
    NG=F bars and backfill exact release-time prices and +2h / +6h market reactions.
    """
    if not history_hourly:
        return runs

    parsed_bars: list[tuple[datetime, float]] = []
    for bar in history_hourly:
        try:
            dt = datetime.fromisoformat(bar["t"])
            parsed_bars.append((dt, float(bar["c"])))
        except Exception:
            continue
    if not parsed_bars:
        return runs
    parsed_bars.sort(key=lambda x: x[0])

    for run in runs:
        # 1. Run-level reaction (fallback)
        try:
            run_dt = datetime.fromisoformat(run["timestamp_utc"])
            run_rx = _compute_ng_window_reaction(run_dt, parsed_bars, run.get("ng_price"))
            if run.get("source") == "previous_runs_backfill" or run.get("ng_price") is None:
                run["ng_price"] = run_rx["ng_price_at_source"]
            run["ng_price_at_run"] = run_rx["ng_price_at_source"]
            run["ng_price_time_utc"] = run_rx["ng_price_time_utc"]
            run["ng_market_at_run"] = run_rx["ng_market_at_source"]
            run["ng_price_after_2h"] = run_rx["ng_price_after_2h"]
            run["ng_reaction_2h_pct"] = run_rx["ng_reaction_2h_pct"]
            run["ng_price_after_6h"] = run_rx["ng_price_after_6h"]
            run["ng_reaction_6h_abs"] = run_rx["ng_reaction_6h_abs"]
            run["ng_reaction_6h_pct"] = run_rx["ng_reaction_6h_pct"]
            run["ng_reaction_6h_hours"] = run_rx["ng_reaction_6h_hours"]
        except Exception:
            pass

        # 2. Exact per-model reaction anchored to THAT model's actual source_avail_utc!
        for mkey in ("gfs", "ecmwf"):
            m = run.get(mkey)
            if not isinstance(m, dict):
                continue
            src_ts = m.get("source_avail_utc") or run.get("timestamp_utc")
            try:
                src_dt = datetime.fromisoformat(src_ts)
                m_rx = _compute_ng_window_reaction(src_dt, parsed_bars, run.get("ng_price"))
                m.update(m_rx)
            except Exception:
                continue

    return runs


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="US Weather (GFS & ECMWF) & Natural Gas (NG=F) pipeline")
    parser.add_argument(
        "--wait-for-new-run",
        action="store_true",
        help="Poll Open-Meteo meta.json every 60s until a newer GFS or ECMWF run is published.",
    )
    parser.add_argument(
        "--max-wait-minutes",
        type=int,
        default=30,
        help="Maximum minutes to wait for a new model run when polling (default: 30).",
    )
    return parser.parse_args()


def resolve_cycle_from_meta(
    live_meta: dict[str, Any],
    updated_models: list[str],
    fallback_cycle: str,
    fallback_run_id: str,
) -> tuple[str, str]:
    """Build exact human-readable run_cycle and unique run_id from real Open-Meteo meta.json."""
    g = live_meta.get("gfs")
    e = live_meta.get("ecmwf")
    if g and e:
        run_id = f"GFS-{g['run_tag']}_EC-{e['run_tag']}"
        if updated_models == ["gfs"]:
            cycle = f"GFS {g['cycle']} (EC {e['cycle']})"
        elif updated_models == ["ecmwf"]:
            cycle = f"EC {e['cycle']} (GFS {g['cycle']})"
        else:
            cycle = f"GFS {g['cycle']} · EC {e['cycle']}"
        return cycle, run_id
    return fallback_cycle, fallback_run_id


def main() -> None:
    args = parse_args()
    is_scheduled = os.environ.get("GITHUB_EVENT_NAME") == "schedule"
    should_wait = args.wait_for_new_run or is_scheduled

    nodes = build_normalized_nodes()
    session = create_http_session()

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    DOCS_DATA_DIR.mkdir(parents=True, exist_ok=True)

    existing_latest = load_json_if_exists(LATEST_PATH)
    existing_history = load_json_if_exists(HISTORY_PATH)
    history_runs: list[dict[str, Any]] = list(existing_history.get("runs", [])) if existing_history else []
    saved_meta = existing_latest.get("model_meta") if isinstance(existing_latest, dict) else None

    if should_wait:
        logger.info(
            "Scheduled/polling mode active: checking Open-Meteo meta.json every 60s (up to %d min) for a new GFS/ECMWF run...",
            args.max_wait_minutes,
        )
        live_meta, updated_models = wait_for_new_model_run(
            session,
            saved_meta=saved_meta,
            max_wait_minutes=args.max_wait_minutes,
            poll_interval_seconds=60,
        )
        if not updated_models:
            logger.info("No new weather model run published during this window; exiting cleanly with no duplicate commit.")
            return
    else:
        live_meta = fetch_open_meteo_meta(session)
        updated_models = has_newer_model_run(live_meta, saved_meta)

    now_utc = datetime.now(timezone.utc)
    fallback_cycle, fallback_run_id = get_synoptic_cycle(now_utc)
    run_cycle, run_id = resolve_cycle_from_meta(live_meta, updated_models, fallback_cycle, fallback_run_id)

    # 1. Fetch Natural Gas Futures (NG=F)
    ng_data = fetch_natural_gas_data(now_utc, existing_latest)

    # 2. Fetch Weather Models in single 50-city batch calls
    gfs_payload = fetch_open_meteo_batch(session, nodes, "gfs_seamless", forecast_days=16)
    gfs = analyze_model_batch(nodes, gfs_payload, "GFS Seamless", "gfs_seamless", max_days=16)

    ecmwf_payload = fetch_open_meteo_batch(session, nodes, "ecmwf_ifs025", forecast_days=15)
    ecmwf = analyze_model_batch(nodes, ecmwf_payload, "ECMWF IFS 0.25°", "ecmwf_ifs025", max_days=15)

    # Optional AI model: ECMWF AIFS (15 days)
    ecmwf_aifs: dict[str, Any] | None = None
    try:
        aifs_payload = fetch_open_meteo_batch(session, nodes, "ecmwf_aifs025_single", forecast_days=15)
        aifs_candidate = analyze_model_batch(nodes, aifs_payload, "ECMWF AIFS 0.25°", "ecmwf_aifs025_single", max_days=15)
        if aifs_candidate["horizon_days"] >= 14:
            ecmwf_aifs = aifs_candidate
    except Exception as exc:
        logger.warning("Optional ECMWF AIFS fetch failed (non-fatal): %s", exc)

    # 3. Bootstrap history from previous-runs-api if history has < 4 entries OR lacks per-date daily maps
    runs_with_daily = sum(
        1 for r in history_runs
        if isinstance(r.get("gfs"), dict) and isinstance(r["gfs"].get("daily"), dict)
    )
    if len(history_runs) < 4 or runs_with_daily < 3:
        backfilled = fetch_previous_runs_backfill(
            session, nodes, ng_data.get("history_14d", []), now_utc, days_back=5
        )
        by_id = {r.get("run_id"): idx for idx, r in enumerate(history_runs)}
        for bf in backfilled:
            rid = bf["run_id"]
            if rid == run_id:
                continue
            if rid in by_id:
                # Upgrade older backfilled entry that lacked per-date daily maps
                if not isinstance(history_runs[by_id[rid]].get("gfs", {}).get("daily"), dict):
                    history_runs[by_id[rid]] = bf
            else:
                history_runs.append(bf)
                by_id[rid] = len(history_runs) - 1
        history_runs.sort(key=lambda r: r["timestamp_utc"])

    # 4. Determine season mode & compute rolling + same-day run-to-run deltas
    avg_15d_hdd = (gfs["windows"]["total_15d"]["hdd"] + ecmwf["windows"]["total_15d"]["hdd"]) / 2.0
    avg_15d_cdd = (gfs["windows"]["total_15d"]["cdd"] + ecmwf["windows"]["total_15d"]["cdd"]) / 2.0
    season_mode, primary_metric = determine_season_mode(now_utc, avg_15d_hdd, avg_15d_cdd)

    gfs_delta_prev, gfs_delta_24h = compute_deltas_for_model(gfs["windows"], history_runs, "gfs", now_utc, run_id)
    ecmwf_delta_prev, ecmwf_delta_24h = compute_deltas_for_model(ecmwf["windows"], history_runs, "ecmwf", now_utc, run_id)

    gfs_same_day = compute_same_day_shifts_for_model(build_daily_map(gfs["daily"]), history_runs, "gfs", now_utc, run_id)
    ecmwf_same_day = compute_same_day_shifts_for_model(build_daily_map(ecmwf["daily"]), history_runs, "ecmwf", now_utc, run_id)

    delta_field = f"total_15d_{primary_metric}"
    sd_field = f"{primary_metric}_diff"
    gfs_primary_delta = (
        gfs_same_day["vs_prev_run"].get(sd_field)
        if gfs_same_day["vs_prev_run"].get("available")
        else gfs_delta_prev.get(delta_field)
    )
    ecmwf_primary_delta = (
        ecmwf_same_day["vs_prev_run"].get(sd_field)
        if ecmwf_same_day["vs_prev_run"].get("available")
        else ecmwf_delta_prev.get(delta_field)
    )

    gfs_signal = classify_signal(gfs_primary_delta, season_mode)
    ecmwf_signal = classify_signal(ecmwf_primary_delta, season_mode)

    gfs["deltas"] = {"vs_prev_run": gfs_delta_prev, "vs_24h": gfs_delta_24h}
    gfs["same_day_shifts"] = gfs_same_day
    gfs["signal"] = gfs_signal
    ecmwf["deltas"] = {"vs_prev_run": ecmwf_delta_prev, "vs_24h": ecmwf_delta_24h}
    ecmwf["same_day_shifts"] = ecmwf_same_day
    ecmwf["signal"] = ecmwf_signal

    if ecmwf_aifs is not None:
        aifs_delta_prev, aifs_delta_24h = compute_deltas_for_model(
            ecmwf_aifs["windows"], history_runs, "ecmwf_aifs", now_utc, run_id
        )
        ecmwf_aifs["deltas"] = {"vs_prev_run": aifs_delta_prev, "vs_24h": aifs_delta_24h}
        ecmwf_aifs["same_day_shifts"] = compute_same_day_shifts_for_model(
            build_daily_map(ecmwf_aifs["daily"]), history_runs, "ecmwf_aifs", now_utc, run_id
        )
        ecmwf_aifs["signal"] = classify_signal(aifs_delta_prev.get(delta_field), season_mode)

    # 5. Model Spread (GFS vs ECMWF on 15d comparable window)
    hdd_diff_15d = round(gfs["windows"]["total_15d"]["hdd"] - ecmwf["windows"]["total_15d"]["hdd"], 2)
    cdd_diff_15d = round(gfs["windows"]["total_15d"]["cdd"] - ecmwf["windows"]["total_15d"]["cdd"], 2)
    tdd_diff_15d = round(gfs["windows"]["total_15d"]["tdd"] - ecmwf["windows"]["total_15d"]["tdd"], 2)
    hdd_diff_1_7 = round(gfs["windows"]["days_1_7"]["hdd"] - ecmwf["windows"]["days_1_7"]["hdd"], 2)
    hdd_diff_8_15 = round(gfs["windows"]["days_8_15"]["hdd"] - ecmwf["windows"]["days_8_15"]["hdd"], 2)

    if abs(hdd_diff_15d) < 1.0:
        colder_model = "Zhodné"
        spread_summary = "Modely GFS a ECMWF sú na 15-dňovom horizonte prakticky v zhode."
    elif hdd_diff_15d > 0:
        colder_model = "GFS"
        spread_summary = f"GFS je chladnejší než ECMWF o +{abs(hdd_diff_15d):.1f} HDD (15d)."
    else:
        colder_model = "ECMWF"
        spread_summary = f"ECMWF je chladnejší než GFS o +{abs(hdd_diff_15d):.1f} HDD (15d)."

    # Consensus signal combining GFS + ECMWF primary deltas
    g_d = gfs_primary_delta
    e_d = ecmwf_primary_delta
    if g_d is not None and e_d is not None:
        consensus_signal = classify_signal((g_d + e_d) / 2.0, season_mode)
    else:
        consensus_signal = gfs_signal

    model_spread = {
        "total_15d_hdd_diff": hdd_diff_15d,
        "total_15d_cdd_diff": cdd_diff_15d,
        "total_15d_tdd_diff": tdd_diff_15d,
        "days_1_7_hdd_diff": hdd_diff_1_7,
        "days_8_15_hdd_diff": hdd_diff_8_15,
        "colder_model": colder_model,
        "summary_sk": spread_summary,
        "consensus_signal": consensus_signal,
    }

    # 6. Optional Week 3-4 Seasonal Outlook (Days 16-30)
    ref_15d_temp = round(
        (gfs["windows"]["total_15d"]["avg_temp_f"] + ecmwf["windows"]["total_15d"]["avg_temp_f"]) / 2.0,
        2,
    )
    seasonal_w34 = fetch_seasonal_week3_4(session, nodes, ref_15d_temp)

    # 7. Regional & 50-City Breakdown
    regions_out, cities_out = build_regional_and_city_tables(nodes, gfs["_per_city"], ecmwf["_per_city"])

    # Remove internal _per_city keys before serializing
    gfs.pop("_per_city", None)
    ecmwf.pop("_per_city", None)
    if ecmwf_aifs is not None:
        ecmwf_aifs.pop("_per_city", None)

    # 8. Update history.json (only store genuine new/changed model data; attach exact source timestamps)
    gfs_hist = summarize_model_for_history(gfs, gfs_delta_prev, gfs_signal, live_meta.get("gfs"))
    ecmwf_hist = summarize_model_for_history(ecmwf, ecmwf_delta_prev, ecmwf_signal, live_meta.get("ecmwf"))
    current_history_entry: dict[str, Any] = {
        "timestamp_utc": now_utc.replace(microsecond=0).isoformat(),
        "run_id": run_id,
        "run_cycle": run_cycle,
        "source": "live",
        "ng_price": ng_data.get("price"),
        "ng_change_pct": ng_data.get("change_pct"),
        "gfs": gfs_hist,
        "ecmwf": ecmwf_hist,
    }
    if ecmwf_aifs is not None:
        current_history_entry["ecmwf_aifs"] = summarize_model_for_history(
            ecmwf_aifs, ecmwf_aifs["deltas"]["vs_prev_run"], ecmwf_aifs["signal"], live_meta.get("aifs")
        )

    replaced = False
    for idx, existing in enumerate(history_runs):
        existing_rid = existing.get("run_id", "")
        same_data = models_data_equal(existing.get("gfs"), gfs_hist) and models_data_equal(existing.get("ecmwf"), ecmwf_hist)
        if existing_rid == run_id or same_data:
            # Keep earliest observation timestamp when data didn't change, but upgrade exact meta.json timestamps
            if same_data and existing.get("source") == "live":
                current_history_entry["timestamp_utc"] = existing.get("timestamp_utc", current_history_entry["timestamp_utc"])
            history_runs[idx] = current_history_entry
            replaced = True
            break
    if not replaced:
        history_runs.append(current_history_entry)

    history_runs = enrich_history_deltas(history_runs, season_mode)[-MAX_HISTORY_RUNS:]
    history_runs = attach_ng_reactions(history_runs, ng_data.get("history_hourly", []))

    # 9. Assemble latest.json & history.json
    latest_payload = {
        "generated_at_utc": now_utc.replace(microsecond=0).isoformat(),
        "run_id": run_id,
        "run_cycle": run_cycle,
        "model_meta": live_meta,
        "season_mode": season_mode,
        "primary_metric": primary_metric,
        "base_temp_f": BASE_TEMP_F,
        "nodes_count": len(nodes),
        "weights_sum": round(sum(n["weight"] for n in nodes), 8),
        "natural_gas": ng_data,
        "models": {
            "gfs": gfs,
            "ecmwf": ecmwf,
            "ecmwf_aifs": ecmwf_aifs,
        },
        "model_spread": model_spread,
        "seasonal_week3_4": seasonal_w34,
        "regions": regions_out,
        "cities": cities_out,
    }

    history_payload = {
        "updated_at_utc": now_utc.replace(microsecond=0).isoformat(),
        "season_mode": season_mode,
        "primary_metric": primary_metric,
        "runs_count": len(history_runs),
        "runs": history_runs,
    }

    LATEST_PATH.write_text(json.dumps(latest_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    HISTORY_PATH.write_text(json.dumps(history_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Mirror JSON files into docs/data/ so GitHub Pages serving /docs can load them directly
    shutil.copy2(LATEST_PATH, DOCS_DATA_DIR / "latest.json")
    shutil.copy2(HISTORY_PATH, DOCS_DATA_DIR / "history.json")

    logger.info(
        "Done! NG=F=$%s (%s) | GFS 15d HDD=%.1f (16d=%.1f) | ECMWF 15d HDD=%.1f | Spread=%+.1f | History runs=%d",
        ng_data.get("price"),
        ng_data.get("market_status"),
        gfs["windows"]["total_15d"]["hdd"],
        gfs["windows"]["total_16d"]["hdd"] if gfs["windows"].get("total_16d") else 0.0,
        ecmwf["windows"]["total_15d"]["hdd"],
        hdd_diff_15d,
        len(history_runs),
    )


if __name__ == "__main__":
    main()
