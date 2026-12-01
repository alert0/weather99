import json
import math
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from weather99.config import load_config
from weather99.domain import MODELS, Bucket, ForecastEstimate, MarketSnapshot, RiskState, timestamp
from weather99.favorite_no import FavoriteNoConfig, evaluate, peak_estimate
from unittest.mock import patch

from weather99.paper import DEFAULT_PAPER_CONFIG, read_settings, run
from weather99.paper_ledger import PaperLedger


def hourly_payload(target="2026-11-16", peak_hour=14):
    base = datetime.fromisoformat(f"{target}T00:00:00+08:00")
    times = [(base + timedelta(hours=hour)).isoformat() for hour in range(24)]
    payload = {"time": times}
    for index, model in enumerate(MODELS):
        payload[f"temperature_2m_{model}"] = [
            round(10 + 8 * math.exp(-((hour - peak_hour) / 5) ** 2) + index * 0.1, 3)
            for hour in range(24)
        ]
    return payload


class FavoriteNoTests(unittest.TestCase):
    def setUp(self):
        self.as_of = "2026-11-16T12:00:00+08:00"
        self.target = "2026-11-16"
        self.hourly = hourly_payload(self.target)
        forecast = ForecastEstimate(18, 18, 18, 0.4, 0.5, "test-model", "test", self.as_of)
        buckets = (
            Bucket("low", None, 17, 0.09, 0.10, 0.10, self.as_of),
            Bucket("fav-18", 18, 18, 0.80, 0.85, 0.55, self.as_of),
            Bucket("fav-19", 19, 19, 0.86, 0.90, 0.35, self.as_of),
            Bucket("high", 20, None, 0.11, 0.12, 0.05, self.as_of),
        )
        self.snapshot = MarketSnapshot(
            "favorite-snapshot", self.target, "3h", self.as_of,
            "2026-11-17T00:00:00+08:00", buckets, forecast,
        )
        self.risk = RiskState("2026-11-16", 0, 0, 100, 100)
        self.strategy, _ = load_config()
        self.settings = read_settings(DEFAULT_PAPER_CONFIG)
        self.config = FavoriteNoConfig.from_settings(self.settings)
        self.raw = {
            "schema": "weather99.snapshot.v1",
            "collected_at": self.as_of,
            "event_slug": "test-favorite",
            "forecast": {"date": self.target},
            "sources": {
                "forecast": {"data": {"hourly": self.hourly}, "fetched_at": self.as_of},
                "event": {"data": {"slug": "test-favorite"}},
            },
            "buckets": [
                {"token_id": bucket.key, "bucket_label": f"{bucket.key}°C"}
                for bucket in self.snapshot.buckets
            ],
        }
        stamp = str(int(timestamp(self.as_of).timestamp() * 1000))
        for bucket in self.snapshot.buckets:
            self.raw["sources"][f"book:{bucket.key}"] = {"data": {
                "timestamp": stamp, "min_order_size": "1",
                "asks": [{"price": str(bucket.ask), "size": "200"}],
                "bids": [{"price": str(bucket.bid), "size": "200"}],
            }}

    def signal(self, **overrides):
        config = replace(self.config, **overrides) if overrides else self.config
        return evaluate(self.snapshot, self.raw, config, self.strategy, self.risk)

    def test_peak_clock_and_favorite_band_select_cheapest_no(self):
        peak = peak_estimate(self.raw, self.target)
        self.assertEqual(peak["hours_before_peak"], 2.0)
        signal = self.signal()
        self.assertTrue(signal["eligible"])
        self.assertEqual(signal["status"], "confirmed_research_signal")
        self.assertEqual(signal["selected"]["token"], "fav-19")
        self.assertAlmostEqual(signal["selected"]["yes_price"], 0.90)
        self.assertAlmostEqual(signal["selected"]["no_price_signal"], 0.10)
        self.assertAlmostEqual(signal["selected"]["no_price_fill"], 0.14)
        self.assertEqual(signal["favorite"]["selection_rule"], "highest_yes")

    def test_selection_rule_is_configurable_and_deterministic(self):
        signal = self.signal(selection_rule="nearest_center")
        self.assertEqual(signal["selected"]["token"], "fav-18")
        self.assertEqual(evaluate(self.snapshot, self.raw, replace(
            self.config, selection_rule="nearest_center"), self.strategy, self.risk
        )["selected"]["token"], "fav-18")

    def test_outside_window_and_missing_hourly_are_rejected(self):
        late = replace(self.snapshot, as_of="2026-11-16T20:00:00+08:00")
        signal = evaluate(late, self.raw, self.config, self.strategy, self.risk)
        self.assertFalse(signal["eligible"])
        self.assertIn("outside_favorite_hours", signal["reasons"])
        raw = json.loads(json.dumps(self.raw))
        raw["sources"]["forecast"]["data"]["hourly"] = {"time": []}
        signal = evaluate(self.snapshot, raw, self.config, self.strategy, self.risk)
        self.assertIn("peak_hour_unavailable", signal["reasons"])

    def test_settings_validation_requires_favorite_no_config(self):
        self.assertIn("favorite_no", self.settings)
        self.assertNotIn("strategy_mode", self.settings)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            FavoriteNoConfig.from_settings({"favorite_no": {}})
        with self.assertRaisesRegex(ValueError, "price band"):
            FavoriteNoConfig.from_settings(self.settings | {
                "favorite_no": self.settings["favorite_no"] | {"yes_price_min": 0.97}
            })

    def test_run_once_uses_single_strategy_without_legacy_argument(self):
        with TemporaryDirectory() as directory, patch(
            "weather99.paper.capture_city", return_value=(None, [])
        ):
            state = run(Path(directory), DEFAULT_PAPER_CONFIG, once=True, cities=("shanghai",))
        self.assertEqual(state["strategy_mode"], "favorite_no")
        self.assertEqual(state["phase"], "stopped")

    def test_favorite_fill_fee_mark_and_inverted_settlement(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with PaperLedger(root / "paper.sqlite3") as ledger:
                signal = self.signal()
                fill = ledger.buy_favorite_no(
                    signal, self.snapshot, self.raw, self.settings, self.config
                )
                self.assertEqual(fill["status"], "paper_filled")
                self.assertEqual(fill["shares"], 71)
                self.assertAlmostEqual(fill["cost_usd"], 9.94, places=6)
                self.assertAlmostEqual(fill["reserve_usd"], 0.427, places=3)
                self.assertEqual(fill["legs"], ["fav-19"])
                ledger.mark(self.raw)
                account = ledger.account(self.as_of)
                self.assertTrue(account["valuation_complete"])
                # Entry fee is a realized cost; NO mark equals the cost before fee.
                self.assertAlmostEqual(account["equity_usd"], 49.57258, places=5)
                resolved = json.loads(json.dumps(self.raw))
                resolved["collected_at"] = "2026-11-17T01:00:00+08:00"
                resolved["sources"]["event"]["data"].update(
                    closed=True,
                    markets=[{
                        "closed": True, "umaResolutionStatus": "resolved",
                        "clobTokenIds": json.dumps([bucket.key, "no-" + bucket.key]),
                        "outcomes": '["Yes", "No"]',
                        "outcomePrices": json.dumps([
                            int(bucket.key == "fav-18"), int(bucket.key != "fav-18")
                        ]),
                    } for bucket in self.snapshot.buckets],
                )
                settled, = ledger.settle(resolved)
                # NO wins whenever the selected YES bucket loses.
                self.assertAlmostEqual(settled["payout_usd"], 71.0)
                self.assertAlmostEqual(settled["net_pnl_usd"], 60.633, places=3)
                self.assertEqual(ledger.positions(), [])

    def test_loser_no_settlement_pays_zero_and_one_fill_per_city_day(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with PaperLedger(root / "paper.sqlite3") as ledger:
                signal = self.signal()
                self.assertEqual(ledger.buy_favorite_no(
                    signal, self.snapshot, self.raw, self.settings, self.config
                )["status"], "paper_filled")
                self.assertEqual(ledger.buy_favorite_no(
                    signal, self.snapshot, self.raw, self.settings, self.config
                )["reason"], "market_already_traded")
                resolved = json.loads(json.dumps(self.raw))
                resolved["collected_at"] = "2026-11-17T01:00:00+08:00"
                resolved["sources"]["event"]["data"].update(
                    closed=True,
                    markets=[{
                        "closed": True, "umaResolutionStatus": "resolved",
                        "clobTokenIds": json.dumps([bucket.key, "no-" + bucket.key]),
                        "outcomes": '["Yes", "No"]',
                        "outcomePrices": json.dumps([
                            int(bucket.key == "fav-19"), int(bucket.key != "fav-19")
                        ]),
                    } for bucket in self.snapshot.buckets],
                )
                settled, = ledger.settle(resolved)
                self.assertEqual(settled["payout_usd"], 0)

    def test_old_ledger_schema_migrates_strategy_mode(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with PaperLedger(root / "paper.sqlite3") as ledger:
                ledger.db.execute("CREATE TABLE legacy (id TEXT PRIMARY KEY)")
            with PaperLedger(root / "paper.sqlite3") as ledger:
                columns = {
                    row["name"] for row in ledger.db.execute("PRAGMA table_info(paper_positions)")
                }
                self.assertIn("station", columns)
                self.assertIn("strategy_mode", columns)
                self.assertEqual(list(ledger.db.execute("PRAGMA foreign_key_check")), [])


if __name__ == "__main__":
    unittest.main()
