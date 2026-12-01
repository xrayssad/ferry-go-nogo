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
import logging
import time
from datetime import datetime, timezone

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from risk import assess

logger = logging.getLogger("uvicorn.error")

# Mid-channel point, roughly halfway from Stone Town to Dar es Salaam.
LATITUDE = -6.50
LONGITUDE = 39.10

MARINE_URL = "https://marine-api.open-meteo.com/v1/marine"
WIND_URL = "https://api.open-meteo.com/v1/forecast"

REQUEST_TIMEOUT_SECONDS = 5.0
CACHE_SECONDS = 60
# Open-Meteo answers some datacenter clients with 403 unless the app identifies itself.
USER_AGENT = "ferry-go-nogo/1.0 (+https://github.com/xrayssad/ferry-go-nogo)"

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
    return _advice_from(wave_height_m, wave_period_s, wind_speed_kmh, gust_kmh)


class Readings(BaseModel):
    wave_height_m: float
    wave_period_s: float
    wind_speed_kmh: float
    gust_kmh: float


@app.post("/api/ferry/advice")
async def ferry_advice_from_readings(readings: Readings):
    """Score readings the browser fetched from Open-Meteo.

    Render's shared address can exhaust the free daily forecast quota, so the
    page reads marine and wind itself and posts the four numbers here.
    """
    return _advice_from(
        _finite(readings.wave_height_m, "wave_height_m"),
        _finite(readings.wave_period_s, "wave_period_s"),
        _finite(readings.wind_speed_kmh, "wind_speed_kmh"),
        _finite(readings.gust_kmh, "gust_kmh"),
    )


def _advice_from(
    wave_height_m: float,
    wave_period_s: float,
    wind_speed_kmh: float,
    gust_kmh: float,
) -> dict:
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


def _finite(value: float, key: str) -> float:
    if value != value or value == float("inf") or value == float("-inf"):
        raise HTTPException(
            status_code=422,
            detail=f"Weather data was incomplete: '{key}' was not a number.",
        )
    return value


async def _fetch_both() -> tuple:
    """Call marine, then wind. Timeout -> 504, anything else -> 502.

    The free Open-Meteo API allows one in-flight request per IP, and that
    limit is shared by every app on a Render address. The two calls stay
    inside the same 5 second budget.
    """
    timeout = httpx.Timeout(REQUEST_TIMEOUT_SECONDS)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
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
        async with httpx.AsyncClient(
            timeout=timeout,
            headers=headers,
            follow_redirects=True,
        ) as client:
            marine_res, wind_res = await asyncio.wait_for(
                _fetch_pair(client, marine_params, wind_params),
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
    except (httpx.TimeoutException, asyncio.TimeoutError):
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
        logger.warning(
            "Open-Meteo error marine=%s body=%r wind=%s body=%r",
            marine_res.status_code,
            marine_res.text[:200],
            wind_res.status_code,
            wind_res.text[:200],
        )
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


async def _fetch_pair(client: httpx.AsyncClient, marine_params: dict, wind_params: dict):
    marine_res = await _get_upstream(client, MARINE_URL, marine_params)
    wind_res = await _get_upstream(client, WIND_URL, wind_params)
    return marine_res, wind_res


async def _get_upstream(client: httpx.AsyncClient, url: str, params: dict) -> httpx.Response:
    response = await client.get(url, params=params)
    # A shared host IP is often already at the per-minute cap. One short retry.
    if response.status_code == 429:
        await asyncio.sleep(0.4)
        response = await client.get(url, params=params)
    return response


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
