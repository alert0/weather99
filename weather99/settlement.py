"""Rule-specific temperature evidence from the market's designated station."""

import csv
import math
import re
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, ROUND_FLOOR
from urllib.parse import parse_qs, urlsplit

from .domain import SHANGHAI, timestamp
from .http import fetch


HKO_BASE = "https://data.weather.gov.hk/weatherAPI/hko_data/regional-weather"
HKO_CURRENT_URL = f"{HKO_BASE}/latest_1min_temperature.csv"
HKO_DAILY_EXTRACT = "https://www.weather.gov.hk/en/cis/climat.htm"


def routine_temperature(raw, station="ZSPD"):
    """Use the T remark, then the body temperature; never use rounded API temp."""
    raw = str(raw or "").strip()
    if raw.startswith("SPECI ") or not re.match(rf"^(?:(?:METAR\s+)?(?:COR\s+)?){re.escape(station)}\s", raw):
        return None
    body, _, remarks = raw.partition(" RMK ")
    precise = re.search(r"(?:^|\s)T([01])(\d{3})[01]\d{3}(?=\s|$)", remarks)
    if precise:
        return (-1 if precise[1] == "1" else 1) * int(precise[2]) / 10
    whole = re.search(r"(?:^|\s)(M?\d{2})/(?:M?\d{2}|//)?(?=\s|$)", body)
    if whole:
        return -int(whole[1][1:]) if whole[1].startswith("M") else int(whole[1])
    return None


def metar_evidence(rows, target_date, as_of, *, station="ZSPD"):
    """Keep receipt-latest corrections and exclude future, foreign and special reports."""
    cutoff = timestamp(as_of)
    chosen = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("icaoId") != station:
            continue
        try:
            moment = datetime.fromtimestamp(float(row["obsTime"]), UTC)
            receipt = timestamp(row["receiptTime"]) if row.get("receiptTime") else moment
        except (KeyError, ValueError, TypeError, OverflowError, OSError):
            continue
        if moment > cutoff or receipt > cutoff:
            continue
        if moment not in chosen or receipt >= chosen[moment][0]:
            chosen[moment] = (receipt, row)
    points, next_day = [], None
    target = date.fromisoformat(target_date)
    for moment, (_, row) in sorted(chosen.items()):
        raw = str(row.get("rawOb") or "").strip()
        value = routine_temperature(raw, station)
        local_day = moment.astimezone(SHANGHAI).date()
        if local_day == target + timedelta(days=1) and not raw.startswith("SPECI ") and re.match(rf"^(?:(?:METAR\s+)?(?:COR\s+)?){re.escape(station)}\s", raw):
            next_day = next_day or moment.isoformat()
        if local_day == target and value is not None:
            points.append({"observed_at": moment.isoformat(), "temperature_c": value, "raw_metar": raw})
    high = max((p["temperature_c"] for p in points), default=None)
    rounded = int((Decimal(str(high)) + Decimal("0.5")).to_integral_value(rounding=ROUND_FLOOR)) if high is not None else None
    return {
        "observations": points,
        "observation_count": len(points),
        "observed_max_c": high,
        "rounded_max_c": rounded,
        "latest_observed_at": points[-1]["observed_at"] if points else None,
        "next_day_first_report_at": next_day,
        "status": "day_closed_evidence" if points and next_day else "provisional" if points else "no_observations",
        # Only Polymarket final resolution can settle the paper ledger.
        "final": False,
    }


def hko_observation(payload, target_date, as_of):
    """Read the headquarters row from the official current or since-midnight CSV."""
    if not isinstance(payload, str):
        return None
    for row in csv.reader(payload.splitlines()):
        if len(row) < 3 or row[1] not in ("HK Observatory", "Hong Kong Observatory"):
            continue
        try:
            observed = datetime.strptime(row[0], "%Y%m%d%H%M").replace(tzinfo=SHANGHAI)
            value = float(row[2])
        except ValueError:
            continue
        if observed.date().isoformat() == target_date and observed <= as_of and math.isfinite(value):
            return {"observed_at": observed.isoformat(), "temperature_c": value}
    return None


def collect_hko_settlement(rules, target_date, as_of):
    supported = all(phrase in rules for phrase in (
        "Hong Kong Observatory", "Absolute Daily Max", "Daily Extract", HKO_DAILY_EXTRACT,
    ))
    result = {
        "source": "hko", "station": "HKO", "target_date": target_date, "timezone": "Asia/Hong_Kong",
        "rules_verified": supported, "trade_supported": False, "rules": rules,
        "status": "unsupported_rules", "observations": [], "final": False,
        "source_url": HKO_DAILY_EXTRACT if supported else None, "collected_at": as_of,
    }
    if not supported:
        return result, None
    now = timestamp(as_of)
    today = now.astimezone(SHANGHAI).date()
    day = date.fromisoformat(target_date)
    if day > today:
        result["status"] = "awaiting_target_day"
        return result, None
    if day == today:
        response = fetch(f"{HKO_BASE}/latest_since_midnight_maxmin.csv", text=True)
        point = hko_observation(response.get("data"), target_date, now)
        if point:
            result.update(status="provisional", observed_max_c=point["temperature_c"],
                          latest_observed_at=point["observed_at"])
        else:
            result["status"] = "no_observations"
    else:
        response = fetch("https://data.weather.gov.hk/weatherAPI/opendata/opendata.php", {
            "dataType": "CLMMAXT", "year": day.year, "month": day.month, "station": "HKO", "rformat": "json",
        })
        result["status"] = "hko_awaiting_extract"
        for row in (response.get("data") or {}).get("data", []):
            try:
                if tuple(map(int, row[:3])) == (day.year, day.month, day.day) and row[4] == "C":
                    value = float(row[3])
                    if math.isfinite(value):
                        result.update(status="hko_extract_available", observed_max_c=value)
                    break
            except (IndexError, ValueError, TypeError):
                continue
    if response.get("error"):
        result.update(status="source_error", error=response["error"])
    return result, response


def collect_settlement(event, target_date, *, as_of=None, station="ZSPD"):
    as_of = as_of or datetime.now(UTC).isoformat()
    event = event if isinstance(event, dict) else {}
    source_url = event.get("resolutionSource") or ""
    rules = event.get("description") or ""
    if station == "HKO":
        return collect_hko_settlement(rules, target_date, as_of)
    parsed = urlsplit(source_url)
    query = parse_qs(parsed.query)
    supported = (
        parsed.scheme == "https" and parsed.netloc == "aviationweather.gov"
        and parsed.path == "/api/data/metar" and query.get("ids") == [station]
        and "hourly temperature remark" in rules and "SPECI" in rules
        and "half rounded up" in rules
    )
    result = {
        "source": "aviationweather" if supported else "unsupported",
        "source_url": source_url,
        "station": station,
        "target_date": target_date,
        "timezone": "Asia/Shanghai",
        "rules_verified": supported,
        "rules": rules,
        "collected_at": as_of,
        "status": "unsupported_rules",
        "observations": [],
        "final": False,
        "fallback": {"source": "wunderground", "status": "not_activated"},
    }
    if not supported:
        return result, None
    start = datetime.combine(date.fromisoformat(target_date), time.min, SHANGHAI)
    now = timestamp(as_of)
    if start > now:
        result["status"] = "awaiting_target_day"
        return result, None
    # Include the full local date and following-day reports, within AWC's recent archive.
    end = min(now, start + timedelta(hours=32))
    params = {"ids": station, "format": "json", "date": end.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "hours": math.ceil((end - start).total_seconds() / 3600) + 1}
    response = fetch("https://aviationweather.gov/api/data/metar", params)
    result["collected_at"] = response.get("fetched_at", as_of)
    result["request_url"] = response.get("url")
    if response.get("error"):
        result.update(status="source_error", error=response["error"])
    else:
        result.update(metar_evidence(response.get("data"), target_date, result["collected_at"], station=station))
    return result, response
