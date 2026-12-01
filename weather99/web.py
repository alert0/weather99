"""Loopback-only, read-only dashboard over the existing collector and paper ledger."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from statistics import fmean
from urllib.parse import urlsplit

from .paper import DEFAULT_RUN_DIR, status
from .paper_report import evaluation_context, evaluation_lines, explain
from .hourly_nowcast import model_hourly_rows
from .nowcast import realtime_sources, valid_number
from .domain import SHANGHAI, timestamp
from .locations import BY_STATION, CITIES
from .settlement import hko_observation, metar_evidence

ASSETS = Path(__file__).with_name("web_assets")


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}


def qweather_history(raw, target, run_dir):
    """Extract the center point, including from historical multi-point captures."""
    cutoff = timestamp(raw["collected_at"])
    bundles = []
    day = date.fromisoformat(target)
    if run_dir is not None:
        # A Shanghai day spans two UTC filename dates. No raw responses enter the API.
        for utc_day in (day - timedelta(days=1), day):
            for path in sorted((Path(run_dir) / "weather").glob(f"{utc_day:%Y%m%d}T*.json")):
                try:
                    captured = datetime.strptime(path.stem, "%Y%m%dT%H%M%S%f").replace(tzinfo=UTC)
                except ValueError:
                    continue
                if captured > cutoff:
                    continue
                bundles.append(read_json(path))
    bundles.append(raw.get("auxiliary_weather", {}).get("qweather") or {})
    records = {}
    for bundle in bundles:
        point = next((point for point in bundle.get("points", []) if point.get("point_id") == "center"), {})
        current = point.get("current") or {}
        value = current.get("temperature_c")
        if not point.get("complete") or not valid_number(value):
            continue
        try:
            observed = timestamp(current.get("observed_at"))
        except (ValueError, TypeError):
            continue
        if observed > cutoff or observed.astimezone(SHANGHAI).date() != day:
            continue
        records[observed] = {"observed_at": observed.isoformat(), "temperature_c": value}
    return [records[key] for key in sorted(records)]


def hourly_view(raw, target, run_dir=None):
    if not raw.get("collected_at"):
        return {"forecast_at": None, "hours": [], "observations": [], "qweather": []}
    sources = raw.get("sources", {})
    forecast = sources.get("forecast", {})
    station = sources.get("observation", {})
    rows = model_hourly_rows(raw, date.fromisoformat(target)) if not forecast.get("error") else []
    settlement = raw.get("settlement") or {}
    if settlement.get("rules_verified") and settlement.get("observations"):
        observations = settlement["observations"]
    elif raw.get("station") == "HKO":
        current = hko_observation(station.get("data"), target, timestamp(raw["collected_at"]))
        observations = [current] if current else []
    else:
        observations = metar_evidence(
            station.get("data") if not station.get("error") else None, target, raw["collected_at"],
            station=raw.get("station", "ZSPD"),
        )["observations"]
    return {
        "qweather": qweather_history(raw, target, run_dir),
        "forecast_at": forecast.get("fetched_at") if rows else None,
        "hours": [
            {"valid_at": moment.isoformat(), "model_mean_c": fmean(values.values())}
            for moment, values in rows
        ],
        "observations": [
            {"observed_at": point["observed_at"], "temperature_c": point["temperature_c"]}
            for point in observations
        ],
    }


def scan_view(row, run_dir):
    raw, signal, config = evaluation_context(row, run_dir)
    station = row.get("station") or raw.get("station", "ZSPD")
    city = BY_STATION[station][0]
    weather_dir = run_dir if city == "shanghai" else Path(run_dir) / "cities" / city
    probabilities = {p[0]: p[1:] for p in signal.get("bucket_probabilities", [])}
    candidate = row.get("selected") or row.get("best_candidate") or {}
    keys = candidate.get("buckets", [])
    detail_lines = evaluation_lines(row, (raw, signal, config))[1:]
    blocked_reasons = [detail.strip().removeprefix("未通过：") for detail in detail_lines
                       if detail.strip().startswith("未通过：")]
    favorite = row.get("favorite") or {}
    probability = candidate.get("blended_probability")
    floor = config.get("entry", {}).get("probability_threshold", {}).get(row.get("layer"))
    if row.get("strategy_mode") == "favorite_no":
        floor = None  # The YES-combo probability threshold does not apply to Buy-NO.
    if probability is not None and floor is not None and probability + 1e-12 < floor:
        blocked_reasons.insert(0, f"综合概率 {probability:.1%}，低于门槛 {floor:.1%}")
    fill_reason = (row.get("fill") or {}).get("reason")
    if fill_reason and fill_reason != "signal_not_confirmed":
        reasons = [explain(fill_reason)]
    elif blocked_reasons and row.get("status") == "rejected" and "no_eligible_combo" in (row.get("reasons") or []):
        reasons = blocked_reasons
    else:
        reasons = [explain(reason) for reason in row.get("reasons") or []]
    buckets = raw.get("buckets", [])
    yes_prices = [bucket.get("market_probability") for bucket in buckets]
    market_total = sum(yes_prices) if all(valid_number(value) for value in yes_prices) else 0
    quotes = []
    for bucket in buckets:
        key = bucket["token_id"]
        weather, market = probabilities.get(key, (None, None))
        if market is None and market_total > 0:
            market = bucket["market_probability"] / market_total
        quotes.append(
            {
                "label": bucket.get("bucket_label"),
                "bid": bucket.get("bid"),
                "ask": bucket.get("ask"),
                "weather_probability": weather,
                "market_probability": market,
                "candidate": key in keys,
                "market_mode": key == signal.get("market_mode"),
            }
        )
    return {
        "date": row["target_date"],
        "layer": row.get("layer"),
        "city": city,
        "station": station,
        "status": row.get("status"),
        "forecast": row.get("forecast"),
        "collected_at": raw.get("collected_at"),
        "models": raw.get("forecast", {}).get("models_c", {}),
        "realtime": realtime_sources(raw) if raw.get("collected_at") else {},
        "correction": row.get("correction"),
        "hourly": hourly_view(raw, row["target_date"], weather_dir),
        "hourly_shadow": row.get("hourly_shadow"),
        "market_source_failed": "event" in (raw.get("errors") or {}),
        "settlement": raw.get("settlement") or {"status": "not_collected", "observations": []},
        "quotes": quotes,
        "confirmation_count": row.get("confirmation_count", 0),
        "required_confirmations": signal.get("required_confirmations"),
        "probability_threshold": floor,
        "probability": probability,
        "reasons": list(dict.fromkeys(reasons)),
        "details": detail_lines,
        "candidate_labels": [q["label"] for q in quotes if q["candidate"]],
        "candidate_valid": not candidate.get("reasons") if candidate else False,
        "strategy_mode": row.get("strategy_mode", "yes_combo"),
        "favorite": favorite,
    }


def historical_entry(position, legs, cycle, run_dir):
    """Recover entry evidence from the matching original fill cycle of an older ledger."""
    if not cycle:
        return {}
    row = json.loads(cycle)
    if row.get("signal_id") != position["signal_id"]:
        return {}
    raw, signal, config = evaluation_context(row, run_dir)
    entry = config.get("entry", {})
    layer = row.get("layer")
    selected = row.get("selected") or signal.get("selected") or {}
    labels = {bucket["token_id"]: bucket.get("bucket_label") for bucket in raw.get("buckets", [])}
    weather_probability = selected.get("weather_probability")
    edge = (weather_probability - (position["cost"] + position["reserve"]) / 1_000_000 / position["shares"]
            if weather_probability is not None else None)
    return {
        "bucket_labels": [labels.get(token) for token in legs],
        "probability": selected.get("blended_probability"),
        "probability_threshold": entry.get("probability_threshold", {}).get(layer),
        "execution_edge": edge,
        "edge_threshold": entry.get("edge_threshold", {}).get(layer),
        "confirmation_count": row.get("confirmation_count"),
        "required_confirmations": signal.get("required_confirmations"),
    }


def ledger_view(run_dir):
    path = Path(run_dir) / "paper.sqlite3"
    if not path.exists():
        return {"positions": [], "history": [], "logs": []}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        has_entry_evidence = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_entry_evidence'"
        ).fetchone()
        positions = [
            dict(r)
            for r in db.execute("SELECT * FROM paper_positions ORDER BY opened_at DESC LIMIT 100")
        ]
        for p in positions:
            # Token identifiers and model hashes have no display value.
            legs = json.loads(p.pop("legs"))
            p["bucket_count"] = len(legs)
            stored = db.execute("SELECT payload FROM paper_entry_evidence WHERE position_id=?", (p["id"],)
                                ).fetchone() if has_entry_evidence else None
            if stored:
                p["entry"] = json.loads(stored["payload"])
            else:
                cycle = db.execute(
                    """SELECT payload FROM paper_cycles WHERE target_date=? AND as_of=?
                    AND status='paper_filled' AND json_extract(payload, '$.signal_id')=?
                    ORDER BY id DESC LIMIT 1""",
                    (p["target_date"], p["opened_at"], p["signal_id"]),
                ).fetchone()
                p["entry"] = historical_entry(p, legs, cycle["payload"] if cycle else None, run_dir)
            p["city"] = BY_STATION[p.pop("station", "ZSPD")][0]
            for key in ("id", "signal_id", "model_version", "config_version"):
                p.pop(key, None)
            for key in ("cost", "reserve", "payout"):
                p[key] = p[key] / 1_000_000 if p[key] is not None else None
        history = []
        times = [
            r[0]
            for r in db.execute(
                "SELECT DISTINCT as_of FROM paper_cycles ORDER BY as_of DESC LIMIT 240"
            )
        ][::-1]
        for moment in times:
            cash = db.execute(
                "SELECT COALESCE(SUM(cash_delta),0) FROM paper_cashflows WHERE as_of<=?", (moment,)
            ).fetchone()[0]
            marks = db.execute(
                """SELECT COALESCE(SUM(COALESCE((SELECT value FROM paper_marks m
                WHERE m.position_id=p.id AND m.as_of<=? ORDER BY m.as_of DESC LIMIT 1),0)),0)
                FROM paper_positions p WHERE p.opened_at<=? AND (p.settled_at IS NULL OR p.settled_at>?)""",
                (moment, moment, moment),
            ).fetchone()[0]
            history.append({"time": moment, "equity": (cash + marks) / 1_000_000})
        logs = []
        for record in db.execute(
            "SELECT as_of,target_date,status,payload FROM paper_cycles ORDER BY id DESC LIMIT 80"
        ):
            payload = json.loads(record["payload"])
            messages = list(dict.fromkeys(explain(r) for r in payload.get("reasons", [])))
            logs.append(
                {
                    "time": record["as_of"],
                    "date": record["target_date"],
                    "city": BY_STATION[payload.get("station", "ZSPD")][0],
                    "status": record["status"],
                    "message": "；".join(messages) or "本轮评估完成",
                }
            )
    return {"positions": positions, "history": history, "logs": logs}


def weather_view(weather_meta):
    weather_meta = weather_meta or {}
    weather = read_json(weather_meta.get("snapshot"))
    points = []
    for p in weather.get("points", []):
        if p.get("point_id") != "center":
            continue
        current = p.get("current") or {}
        location = p.get("location") or {}
        points.append(
            {
                "id": p.get("point_id"),
                "name": location.get("name"),
                "latitude": location.get("latitude"),
                "longitude": location.get("longitude"),
                "complete": p.get("complete"),
                "temperature": current.get("temperature_c"),
                "observed_at": current.get("observed_at"),
                "condition": (current.get("condition") or {}).get("text"),
            }
        )
    return {
        "complete": weather_meta.get("complete"),
        "collected_at": weather_meta.get("collected_at"),
        "points": points,
        "daily_forecast": {key: value for key, value in weather.get("daily_forecast", {}).items()
                           if key != "sources"},
        "attributions": weather.get("attributions", []),
    }


def dashboard(run_dir=DEFAULT_RUN_DIR):
    state = status(run_dir)
    city_meta = (state.get("city_weather") or {}) | {"shanghai": state.get("latest_weather")}
    weather = {city: weather_view(city_meta.get(city)) for city in CITIES}
    return {
        "schema": "weather99.dashboard.v1",
        "server_time": datetime.now(UTC).isoformat(),
        "phase": state.get("phase"),
        "healthy": state.get("healthy", False),
        "heartbeat": state.get("heartbeat"),
        "next_scan_at": state.get("next_scan_at"),
        "interval_seconds": state.get("interval_seconds"),
        "started_at": state.get("started_at"),
        "model_mode": state.get("model_mode"),
        "account": state.get("account"),
        "cities": [{"id": city, "name": name, "site": site.metadata()}
                   for city, (name, site) in CITIES.items()],
        "weather": weather["shanghai"],
        "city_weather": weather,
        "scans": [scan_view(row, run_dir) for row in state.get("last_cycle") or []],
        **ledger_view(run_dir),
    }


def handler_for(run_dir):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            # No filesystem browsing, credentials, raw provider responses or control endpoints.
            if self.headers.get("Host") not in {
                f"127.0.0.1:{self.server.server_port}",
                f"localhost:{self.server.server_port}",
            }:
                self.send_error(403)
                return
            route = urlsplit(self.path).path
            files = {
                "/": ("index.html", "text/html"),
                "/app.js": ("app.js", "text/javascript"),
                "/hourly.js": ("hourly.js", "text/javascript"),
                "/settlement.js": ("settlement.js", "text/javascript"),
                "/style.css": ("style.css", "text/css"),
            }
            try:
                if route == "/api/dashboard":
                    data = json.dumps(
                        dashboard(run_dir), ensure_ascii=False, allow_nan=False
                    ).encode("utf-8")
                    content_type = "application/json"
                elif route in files:
                    filename, content_type = files[route]
                    data = (ASSETS / filename).read_bytes()
                else:
                    self.send_error(404)
                    return
            except (OSError, ValueError, KeyError, sqlite3.Error):
                self.send_error(503, "Local data is temporarily unavailable")
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(data)

    return Handler


def serve(run_dir=DEFAULT_RUN_DIR, port=8765):
    with ThreadingHTTPServer(("127.0.0.1", port), handler_for(run_dir)) as server:
        print(f"Weather99 dashboard: http://127.0.0.1:{port}", flush=True)
        server.serve_forever()
