"""Pure ferry risk rules for the Zanzibar–Dar es Salaam channel.

No network, no clock, no globals. Same inputs always return the same dict.

Bands (upper edge of MEDIUM is inclusive, HIGH is strict):
  waves < 1.0 m and wind < 25 km/h          -> LOW
  waves 1.0–2.0 m or wind 25–40 km/h        -> MEDIUM
  waves > 2.0 m or wind > 40 km/h
      or gusts > 55 km/h                     -> HIGH
"""


def assess(wave_height_m: float, wind_speed_kmh: float, gust_kmh: float) -> dict:
    """Return {"level", "score", "reasons"} for one set of readings."""
    wave_high = wave_height_m > 2.0
    wave_medium = 1.0 <= wave_height_m <= 2.0
    wind_high = wind_speed_kmh > 40.0
    wind_medium = 25.0 <= wind_speed_kmh <= 40.0
    gust_high = gust_kmh > 55.0

    if wave_high or wind_high or gust_high:
        level = "HIGH"
    elif wave_medium or wind_medium:
        level = "MEDIUM"
    else:
        level = "LOW"

    reasons = [
        _wave_reason(wave_high, wave_medium),
        _wind_reason(wind_high, wind_medium),
        _gust_reason(gust_high),
    ]

    # Scale each reading against a point a little past its HIGH threshold,
    # then let the strongest factor set the score. Clamp into the band so
    # a LOW verdict never displays a HIGH-looking number.
    wave_score = _pct(wave_height_m, 2.5)
    wind_score = _pct(wind_speed_kmh, 50.0)
    gust_score = _pct(gust_kmh, 70.0)
    raw = max(wave_score, wind_score, gust_score)

    if level == "LOW":
        score = int(round(min(33.0, raw)))
    elif level == "MEDIUM":
        score = int(round(min(66.0, max(34.0, raw))))
    else:
        score = int(round(min(100.0, max(67.0, raw))))

    return {"level": level, "score": score, "reasons": reasons}


def _pct(value: float, high_mark: float) -> float:
    if value <= 0:
        return 0.0
    return min(100.0, (value / high_mark) * 100.0)


def _wave_reason(high: bool, medium: bool) -> str:
    if high:
        return "Mawimbi yamezidi mita 2.0, bahari ni hatari kwa feri."
    if medium:
        return "Mawimbi yako kati ya mita 1.0 na 2.0, tahadhari inahitajika."
    return "Mawimbi yako chini ya mita 1.0, bahari ni shwari."


def _wind_reason(high: bool, medium: bool) -> str:
    if high:
        return "Upepo umezidi kilomita 40 kwa saa."
    if medium:
        return "Upepo uko kati ya kilomita 25 na 40 kwa saa."
    return "Upepo uko chini ya kilomita 25 kwa saa."


def _gust_reason(high: bool) -> str:
    if high:
        return "Pepo za ghafla zimezidi kilomita 55 kwa saa."
    return "Pepo za ghafla hazijazidi kilomita 55 kwa saa."
