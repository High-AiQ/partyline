"""Unit tests for the pure 5-field cron expression evaluator."""

from datetime import UTC, datetime
import math
import os
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from partyline.cron_expr import (
    default_timezone_name,
    next_run_after,
    parse_cron,
    preview_next_runs,
    validate_timezone,
)


def _ts(year: int, month: int, day: int, hour: int, minute: int, tz: str = "UTC", fold: int = 0) -> float:
    return datetime(year, month, day, hour, minute, 0, tzinfo=ZoneInfo(tz), fold=fold).timestamp()


class CronExprTest(unittest.TestCase):
    def test_parse_syntax_variants_and_names(self):
        sched = parse_cron("*/15 9-17/2 1,15 JAN-MAR,dec SUN,MON-FRI,7")
        self.assertEqual(sched.minutes, frozenset({0, 15, 30, 45}))
        self.assertEqual(sched.hours, frozenset({9, 11, 13, 15, 17}))
        self.assertEqual(sched.days, frozenset({1, 15}))
        self.assertEqual(sched.months, frozenset({1, 2, 3, 12}))
        self.assertEqual(sched.weekdays, frozenset({0, 1, 2, 3, 4, 5}))
        self.assertTrue(sched.dom_restricted)
        self.assertTrue(sched.dow_restricted)

    def test_sunday_zero_seven_and_range_wrap(self):
        self.assertEqual(parse_cron("0 0 * * 7").weekdays, frozenset({0}))
        self.assertEqual(parse_cron("0 0 * * 0").weekdays, frozenset({0}))
        self.assertEqual(parse_cron("0 0 * * SUN").weekdays, frozenset({0}))
        self.assertEqual(parse_cron("0 0 * * 5-7").weekdays, frozenset({5, 6, 0}))
        self.assertEqual(parse_cron("0 0 * * 5-7/2").weekdays, frozenset({5, 0}))

    def test_aliases(self):
        self.assertEqual(parse_cron("@hourly").minutes, frozenset({0}))
        self.assertEqual(parse_cron("@HOURLY").hours, frozenset(range(24)))
        self.assertEqual(parse_cron("@daily").hours, frozenset({0}))
        self.assertEqual(parse_cron("@weekly").weekdays, frozenset({0}))
        self.assertEqual(parse_cron("@monthly").days, frozenset({1}))
        self.assertFalse(parse_cron("@hourly").dom_restricted)
        self.assertFalse(parse_cron("@hourly").dow_restricted)

    def test_invalid_expressions(self):
        cases = [
            None,
            "",
            "   ",
            "@yearly",
            "* * * *",
            "* * * * * *",
            "*/0 * * * *",
            "*/abc * * * *",
            "5/10 * * * *",
            "1/2/3 * * * *",
            "10-5 * * * *",
            "1-2-3 * * * *",
            "60 * * * *",
            "0 24 * * *",
            "0 0 0 * *",
            "0 0 32 * *",
            "0 0 * 13 *",
            "0 0 * * 8",
            "1,,2 * * * *",
            "0 0 * FOO *",
            "0 0 * * BAR",
        ]
        for expr in cases:
            with self.subTest(expr=expr):
                with self.assertRaises(ValueError):
                    parse_cron(expr)  # type: ignore[arg-type]

    def test_timezone_validation_and_default(self):
        tz = validate_timezone("America/New_York")
        self.assertEqual(tz.key, "America/New_York")
        default_tz = default_timezone_name()
        self.assertIsInstance(validate_timezone(default_tz), ZoneInfo)
        with patch.dict(os.environ, {"TZ": "America/Los_Angeles"}):
            self.assertEqual(default_timezone_name(), "America/Los_Angeles")
        with patch.dict(os.environ, {"TZ": ":America/Chicago"}):
            self.assertEqual(default_timezone_name(), "America/Chicago")
        with patch.dict(os.environ, {"TZ": "Invalid/Not_A_Zone"}):
            self.assertIsInstance(validate_timezone(default_timezone_name()), ZoneInfo)
        for bad in ("", "   ", "Invalid/Zone", None):
            with self.subTest(tz=bad):
                with self.assertRaises(ValueError):
                    validate_timezone(bad)  # type: ignore[arg-type]

    def test_vixie_dom_dow_union_vs_intersection(self):
        # Both DOM and DOW restricted -> union (13th OR Friday).
        # 2026-01-12 is Monday, 2026-01-13 is Tuesday, 2026-01-16 is Friday.
        runs = preview_next_runs("0 0 13 * 5", "UTC", _ts(2026, 1, 12, 12, 0), count=2)
        self.assertEqual(runs, [_ts(2026, 1, 13, 0, 0), _ts(2026, 1, 16, 0, 0)])

        # Only DOM restricted -> intersection (only 13th).
        runs_dom = preview_next_runs("0 0 13 * *", "UTC", _ts(2026, 1, 12, 12, 0), count=2)
        self.assertEqual(runs_dom, [_ts(2026, 1, 13, 0, 0), _ts(2026, 2, 13, 0, 0)])

        # Only DOW restricted -> intersection (only Fridays).
        runs_dow = preview_next_runs("0 0 * * 5", "UTC", _ts(2026, 1, 12, 12, 0), count=2)
        self.assertEqual(runs_dow, [_ts(2026, 1, 16, 0, 0), _ts(2026, 1, 23, 0, 0)])

        # Impossible DOM unioned with weekday still matches the weekday in February.
        run_union = next_run_after("0 0 31 2 1", "UTC", _ts(2026, 2, 1, 0, 0))
        self.assertEqual(run_union, _ts(2026, 2, 2, 0, 0))

    def test_dst_spring_forward_skips_nonexistent_local_time(self):
        # America/New_York springs forward 2026-03-08 02:00 -> 03:00.
        after = _ts(2026, 3, 8, 1, 0, "America/New_York")
        nxt = next_run_after("30 2 * * *", "America/New_York", after)
        self.assertEqual(nxt, _ts(2026, 3, 9, 2, 30, "America/New_York"))

        # Every 15 minutes jumps cleanly from 01:59 EST to 03:00 EDT.
        after_edge = _ts(2026, 3, 8, 1, 59, "America/New_York")
        self.assertEqual(
            next_run_after("*/15 * * * *", "America/New_York", after_edge),
            _ts(2026, 3, 8, 3, 0, "America/New_York"),
        )

    def test_dst_fall_back_fires_once_not_twice(self):
        # America/New_York falls back 2026-11-01 02:00 -> 01:00.
        before = _ts(2026, 11, 1, 0, 0, "America/New_York")
        first = next_run_after("30 1 * * *", "America/New_York", before)
        expected_first = _ts(2026, 11, 1, 1, 30, "America/New_York", fold=0)
        self.assertEqual(first, expected_first)

        # Next run after the first occurrence must be the next day, NOT fold=1 (06:30 UTC).
        second = next_run_after("30 1 * * *", "America/New_York", first)
        self.assertEqual(second, _ts(2026, 11, 2, 1, 30, "America/New_York"))

        # Even if after_ts is inside the repeated hour (fold=1, 01:15 EST), do not double-fire.
        in_fold1 = _ts(2026, 11, 1, 1, 15, "America/New_York", fold=1)
        self.assertEqual(
            next_run_after("30 1 * * *", "America/New_York", in_fold1),
            _ts(2026, 11, 2, 1, 30, "America/New_York"),
        )

        # Hourly job emits 01:00 EDT (05:00 UTC) then 02:00 EST (07:00 UTC).
        hourly = preview_next_runs("0 * * * *", "America/New_York", before, count=2)
        self.assertEqual(hourly[0], _ts(2026, 11, 1, 1, 0, "America/New_York", fold=0))
        self.assertEqual(hourly[1], _ts(2026, 11, 1, 2, 0, "America/New_York"))
        self.assertEqual(hourly[1] - hourly[0], 7200.0)

    def test_leap_year_and_impossible_date(self):
        runs = preview_next_runs("0 0 29 2 *", "UTC", _ts(2026, 1, 1, 0, 0), count=2)
        self.assertEqual(runs, [_ts(2028, 2, 29, 0, 0), _ts(2032, 2, 29, 0, 0)])

        with self.assertRaises(ValueError):
            next_run_after("0 0 31 2 *", "UTC", _ts(2026, 1, 1, 0, 0))

    def test_strictly_after_and_input_validation(self):
        exact = _ts(2026, 6, 1, 12, 0)
        self.assertEqual(next_run_after("0 12 * * *", "UTC", exact), _ts(2026, 6, 2, 12, 0))
        self.assertEqual(next_run_after("0 12 * * *", "UTC", exact + 0.5), _ts(2026, 6, 2, 12, 0))

        self.assertEqual(preview_next_runs("@daily", "UTC", exact, count=0), [])
        for bad_ts in (math.nan, math.inf, -math.inf):
            with self.assertRaises(ValueError):
                next_run_after("@daily", "UTC", bad_ts)
        for bad_count in (-1, True, "5"):
            with self.assertRaises(ValueError):
                preview_next_runs("@daily", "UTC", exact, count=bad_count)  # type: ignore[arg-type]

        # Sanity: returned timestamp matches UTC epoch cleanly.
        self.assertEqual(
            datetime.fromtimestamp(next_run_after("@daily", "UTC", exact), tz=UTC).day, 2
        )


if __name__ == "__main__":
    unittest.main()
