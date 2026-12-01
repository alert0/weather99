import unittest
from copy import deepcopy
from unittest.mock import patch

from tests.test_qweather import provider_response
from weather99.cli import weather_report
from weather99.locations import PUDONG_SAMPLING_POINTS
from weather99.qweather import (
    QWeatherConfig,
    collect_airport_qweather,
    summarize_points,
)


class AirportSamplingTests(unittest.TestCase):
    def test_one_center_point_and_one_current_request_with_raw_data_retained(self):
        with patch("weather99.qweather.fetch", side_effect=provider_response) as network:
            result = collect_airport_qweather(
                QWeatherConfig("test.qweatherapi.com", "key"), "2026-11-17"
            )
        self.assertEqual(network.call_count, 1)
        self.assertIn("/current/31.1443/121.8083", network.call_args.args[0])
        self.assertTrue(result["complete"])
        self.assertEqual(len(result["points"]), 1)
        self.assertEqual(
            {p.id for p in PUDONG_SAMPLING_POINTS}, {p["point_id"] for p in result["points"]}
        )
        self.assertEqual(result["summary"]["current_c"]["points"], 1)
        self.assertEqual(result["summary"]["current_c"]["spread"], 0)
        self.assertFalse(result["summary"]["independent_models"])
        self.assertTrue(all(p["location"]["reference_station"] == "ZSPD" for p in result["points"]))
        self.assertTrue(all("sources" in p for p in result["points"]))
        self.assertTrue(all("sources" not in p for p in weather_report(result)["points"]))

    def fixture(self):
        with patch("weather99.qweather.fetch", side_effect=provider_response):
            return collect_airport_qweather(
                QWeatherConfig("test.qweatherapi.com", "key"), "2026-11-17"
            )

    def test_spatial_ranges_and_means_are_reported_for_matching_timestamps(self):
        center = self.fixture()["points"][0]
        points = [deepcopy(center) for _ in range(5)]
        for point, temperature in zip(points, (19, 20, 21, 22, 23)):
            point["current"]["temperature_c"] = temperature
        summary = summarize_points(points)
        self.assertEqual(
            summary["current_c"], {"min": 19, "max": 23, "mean": 21, "spread": 4, "points": 5}
        )

    def test_failed_center_is_explicit(self):
        with patch("weather99.qweather.fetch", return_value={"status": 503, "error": "HTTP 503"}):
            result = collect_airport_qweather(
                QWeatherConfig("test.qweatherapi.com", "key"), "2026-11-17"
            )
        self.assertFalse(result["complete"])
        self.assertEqual(set(result["errors"]), {"center"})
        self.assertEqual(result["summary"]["complete_points"], 0)
        self.assertIsNone(result["summary"]["current_c"])

    def test_different_timestamps_prevent_spatial_comparison(self):
        points = self.fixture()["points"]
        points.append(deepcopy(points[0]))
        points[0]["current"]["observed_at"] = "2026-11-17T11:45+08:00"
        summary = summarize_points(points)
        self.assertFalse(summary["current_times_match"])
        self.assertIsNone(summary["current_c"])


if __name__ == "__main__":
    unittest.main()
