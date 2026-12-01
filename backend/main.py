"""Ferry Go/No-Go Advisor API.

Mid-channel conditions between Zanzibar and Dar es Salaam, plus a risk
verdict. Readings come from Open-Meteo (no API key). Results are cached
in memory for 60 seconds so a refresh does not hammer the upstream APIs.

Success body from GET /api/ferry/advice (these field names are the contract):

    {
      "conditions": {
        "wave_height_m": 1.2,
        "wave_period_s": 8.4,
        "wind_speed_kmh": 18.5,
        "gust_kmh": 27.0
      },
      "risk": {
        "level": "LOW",
        "score": 22,
        "reasons": ["...", "..."]
      },
      "timestamp": "2026-12-01T18:45:00+00:00"
    }

`risk` is exactly the dict returned by risk.assess.
"""

import asyncio
import time
from datetime import datetime, timezone

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from risk import assess

# Mid-channel point, roughly halfway from Stone Town to Dar es Salaam.
LATITUDE = -6.50
LONGITUDE = 39.10

MARINE_URL = "https://marine-api.open-meteo.com/v1/marine"
WIND_URL = "https://api.open-meteo.com/v1/forecast"

REQUEST_TIMEOUT_SECONDS = 5.0
CACHE_SECONDS = 60

app = FastAPI(title="Ferry Go/No-Go Advisor")

# Open for local development. Tighten this before a public deployment.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# One successful payload plus the monotonic time it was fetched.
_cache = {"payload": None, "fetched_at": 0.0}
_cache_lock = asyncio.Lock()


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/api/ferry/advice")
async def ferry_advice():
    now = time.monotonic()
    cached = _cache["payload"]
    if cached is not None and (now - _cache["fetched_at"]) < CACHE_SECONDS:
        return cached

    # Second check inside the lock so two overlapping requests share one fetch.
    async with _cache_lock:
        now = time.monotonic()
        cached = _cache["payload"]
        if cached is not None and (now - _cache["fetched_at"]) < CACHE_SECONDS:
            return cached

        payload = await _load_advice()
        _cache["payload"] = payload
        _cache["fetched_at"] = time.monotonic()
        return payload


async def _load_advice() -> dict:
    marine, wind = await _fetch_both()

    wave_height_m = _reading(marine, "wave_height")
    wave_period_s = _reading(marine, "wave_period")
    wind_speed_kmh = _reading(wind, "wind_speed_10m")
    gust_kmh = _reading(wind, "wind_gusts_10m")

    return {
        "conditions": {
            "wave_height_m": round(wave_height_m, 2),
            "wave_period_s": round(wave_period_s, 2),
            "wind_speed_kmh": round(wind_speed_kmh, 2),
            "gust_kmh": round(gust_kmh, 2),
        },
        "risk": assess(wave_height_m, wind_speed_kmh, gust_kmh),
        "timestamp": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }


async def _fetch_both() -> tuple:
    """Call marine and wind together. Timeout -> 504, anything else -> 502."""
    timeout = httpx.Timeout(REQUEST_TIMEOUT_SECONDS)
    marine_params = {
        "latitude": LATITUDE,
        "longitude": LONGITUDE,
        "current": "wave_height,wave_period",
    }
    # wind_speed_unit pins km/h so the risk bands stay meaningful.
    wind_params = {
        "latitude": LATITUDE,
        "longitude": LONGITUDE,
        "current": "wind_speed_10m,wind_gusts_10m",
        "wind_speed_unit": "kmh",
    }

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            marine_res, wind_res = await asyncio.gather(
                client.get(MARINE_URL, params=marine_params),
                client.get(WIND_URL, params=wind_params),
            )
    except httpx.TimeoutException:
        raise HTTPException(
            status_code=504,
            detail="Weather services timed out before returning conditions.",
        )
    except httpx.HTTPError:
        raise HTTPException(
            status_code=502,
            detail="Weather services could not be reached.",
        )

    if marine_res.status_code != 200 or wind_res.status_code != 200:
        raise HTTPException(
            status_code=502,
            detail="Weather services returned an error.",
        )

    try:
        return marine_res.json(), wind_res.json()
    except ValueError:
        raise HTTPException(
            status_code=502,
            detail="Weather services returned an unreadable response.",
        )


def _reading(payload: dict, key: str) -> float:
    """Pull one numeric `current` field. Null or junk becomes a 502."""
    current = payload.get("current") if isinstance(payload, dict) else None
    if not isinstance(current, dict) or current.get(key) is None:
        raise HTTPException(
            status_code=502,
            detail=f"Weather data was incomplete: '{key}' was missing or null.",
        )
    try:
        value = float(current[key])
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=502,
            detail=f"Weather data was incomplete: '{key}' was not a number.",
        )
    # NaN compares unequal with itself.
    if value != value:
        raise HTTPException(
            status_code=502,
            detail=f"Weather data was incomplete: '{key}' was null.",
        )
    return value
