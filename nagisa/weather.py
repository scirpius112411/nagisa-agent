"""天気：Open-Meteo（無料・API キー不要）。地名検索と当日予報だけ。"""
from __future__ import annotations

import httpx

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

# WMO weather code → 日本語の短い説明
_WMO = {
    0: "快晴", 1: "晴れ", 2: "晴れ時々曇り", 3: "曇り",
    45: "霧", 48: "霧（霜）",
    51: "小雨", 53: "雨", 55: "強い霧雨",
    56: "凍雨", 57: "強い凍雨",
    61: "雨", 63: "雨", 65: "大雨",
    66: "凍雨", 67: "強い凍雨",
    71: "雪", 73: "雪", 75: "大雪", 77: "霧雪",
    80: "にわか雨", 81: "にわか雨", 82: "激しいにわか雨",
    85: "にわか雪", 86: "激しいにわか雪",
    95: "雷雨", 96: "雷雨（ひょう）", 99: "激しい雷雨（ひょう）",
}


async def geocode(query: str) -> dict | None:
    """地名 → {"name","lat","lon","tz"}。見つからなければ None。
    Open-Meteo は 2 文字だと完全一致しか拾わない（「台北」→ ×、「台北市」→ ○）ので、言語と「市」付きで順に試す。"""
    query = query.strip()
    tries = [(query, lang) for lang in ("zh", "ja", "en")]
    if len(query) <= 3 and not query.endswith(("市", "県", "省", "区")):
        tries += [(query + "市", lang) for lang in ("zh", "ja")]
    g = None
    async with httpx.AsyncClient(timeout=10) as client:
        for name, lang in tries:
            r = await client.get(GEOCODE_URL, params={"name": name, "count": 1, "language": lang})
            if r.status_code != 200:
                continue
            results = r.json().get("results") or []
            if results:
                g = results[0]
                break
    if not g:
        return None
    parts = []
    for p in (g.get("name"), g.get("admin1"), g.get("country")):
        if p and p not in parts:
            parts.append(p)
    return {"name": "、".join(parts), "lat": g["latitude"], "lon": g["longitude"],
            "tz": g.get("timezone")}


async def fetch_today(lat: float, lon: float, tz: str | None) -> dict | None:
    """当日予報 → {"condition","temp_max","temp_min","precip_prob"}。失敗したら None（呼び出し側は無視してよい）。"""
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.get(FORECAST_URL, params={
            "latitude": lat, "longitude": lon, "timezone": tz or "auto",
            "daily": "weathercode,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "forecast_days": 1,
        })
        r.raise_for_status()
        data = r.json()
    daily = data.get("daily") or {}
    if not daily.get("time"):
        return None
    code = daily["weathercode"][0]
    precip = (daily.get("precipitation_probability_max") or [None])[0]
    return {
        "condition": _WMO.get(code, "不明"),
        "temp_max": round(daily["temperature_2m_max"][0]),
        "temp_min": round(daily["temperature_2m_min"][0]),
        "precip_prob": precip,
    }
