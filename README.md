# Ferry Go/No-Go Advisor

A coastal notice for the Zanzibar to Dar es Salaam ferry. It reads wave and wind conditions for a mid-channel point (-6.50, 39.10) and returns a LOW, MEDIUM, or HIGH verdict, with the reasons written in Swahili.

## Architecture

The browser loads a single static page. That page calls the advice API. The API fetches marine and wind readings one after another, caches a successful result for 60 seconds, and scores the crossing.

```
frontend (Vercel, static index.html)
        |
        v
backend (Render, FastAPI)
        |
        +--> Open-Meteo Marine  https://marine-api.open-meteo.com/v1/marine
        +--> Open-Meteo Forecast https://api.open-meteo.com/v1/forecast
```

No API key is required for either Open-Meteo service.

## Run locally

From the project root:

```bash
cd backend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

Open `frontend/index.html` in a browser. For a local API, the first line of the page script should be:

```js
const API_URL = "http://127.0.0.1:8000";
```

The deployed page points `API_URL` at https://ferry-go-nogo.onrender.com.

- `GET /health` returns `{"status":"ok"}`.
- `GET /api/ferry/advice` returns conditions, the risk assessment, and a timestamp.
- `GET /docs` is the generated API reference.
- Successful advice is cached in memory for 60 seconds.
- The first call can take a few seconds if the host has just woken up. A timeout from Open-Meteo is returned as 504. Any other upstream failure, including a null reading, is returned as 502.

## Endpoints

### `GET /health`

```json
{"status": "ok"}
```

### `GET /api/ferry/advice`

```json
{
  "conditions": {
    "wave_height_m": 0.64,
    "wave_period_s": 4.95,
    "wind_speed_kmh": 19.4,
    "gust_kmh": 34.9
  },
  "risk": {
    "level": "LOW",
    "score": 33,
    "reasons": ["..."]
  },
  "timestamp": "2026-12-01T18:50:33+00:00"
}
```

`risk.level` is `LOW`, `MEDIUM`, or `HIGH`. `risk.score` is an integer from 0 to 100. `risk.reasons` is a list of Swahili sentences.

## Risk rules

`assess(wave_height_m, wind_speed_kmh, gust_kmh)` in `backend/risk.py`:

| Level | When |
| --- | --- |
| LOW | Waves are under 1.0 m and wind is under 25 km/h |
| MEDIUM | Waves are from 1.0 m to 2.0 m, or wind is from 25 to 40 km/h |
| HIGH | Waves are over 2.0 m, or wind is over 40 km/h, or gusts are over 55 km/h |

The upper edge of MEDIUM is inclusive. HIGH wins when any high condition is true. Gusts do not create a MEDIUM band; they only raise the verdict once they pass 55 km/h.

## Deploy

Render blueprint: `render.yaml`. The web service uses root directory `backend`, the free plan, build command `pip install -r requirements.txt`, start command `uvicorn main:app --host 0.0.0.0 --port $PORT`, and health check `/health`.

Vercel serves `frontend/` as a static site (`frontend/vercel.json`). Set the project root directory to `frontend`.

- API: https://ferry-go-nogo.onrender.com
- Health: https://ferry-go-nogo.onrender.com/health
- Docs: https://ferry-go-nogo.onrender.com/docs
