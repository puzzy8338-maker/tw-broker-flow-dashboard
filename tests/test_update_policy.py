import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import update
from history import COLS


class RepairWindowTest(unittest.TestCase):
    def setUp(self):
        self.sessions = ["20261215", "20261216", "20261217", "20261218",
                         "20261221", "20261222", "20261223", "20261224"]

    def test_latest_five_official_sessions_not_latest_five_pending(self):
        window = update.recent_repair_window(self.sessions, 5)
        self.assertEqual(window, ["20261224", "20261223", "20261222",
                                  "20261221", "20261218"])
        days = {d: {"rows": 1, "pending": 1} for d in self.sessions}
        for d in ["20261224", "20261223", "20261222"]:
            days[d]["pending"] = 0
        self.assertEqual(update.repair_candidates(days, window),
                         ["20261221", "20261218"])

    def test_missing_close_and_empty_days(self):
        window = update.recent_repair_window(self.sessions, 5)
        days = {
            "20261224": {"rows": 0, "pending": 20},
            "20261223": {"rows": 10, "missing_close": 1},
            "20261222": {"rows": 10, "missing_high": 1},
            "20261221": {"rows": 10, "missing_low": 1},
            "20261217": {"rows": 10, "missing_close": 1},
        }
        self.assertEqual(update.repair_candidates(days, window),
                         ["20261223", "20261222", "20261221"])

    def test_run_hard_caps_large_manual_input_and_never_loads_older_dates(self):
        # All eight dates are pending; even a manual 300-day request must load
        # only the five newest official sessions, including the latest session.
        # Use historical dates so this test is independent of its execution date.
        sessions = ["20250102", "20250103", "20250106", "20250107",
                    "20250108", "20250109", "20250110", "20250113"]
        months = {"202501": sessions}
        days = {d: {"rows": 1, "pending": 1, "missing_close": 1,
                    "missing_high": 1, "missing_low": 1} for d in sessions}
        index = {"first_trade": sessions[0], "days": days}
        store = Mock(errors=[])
        stats = {"pending": 1, "missing_close": 1, "missing_high": 1,
                 "missing_low": 1, "resolved": 0}
        frame = pd.DataFrame(columns=COLS)
        args = SimpleNamespace(backfill_only=True, max_repair_days=300, refresh=False)
        def read(path, default=None):
            return index if path.name == "index.json" else {}
        with patch.dict(sys.modules, {"broker_source": Mock()}), \
             patch.object(update, "settings", return_value={"max_repair_days": 5, "min_amount_thousand": 10000}), \
             patch.object(update, "read_json", side_effect=read), \
             patch.object(update, "calendar_update", return_value=(months, [])), \
             patch.object(update, "PriceStore", return_value=store), \
             patch.object(update, "load_day", return_value=frame) as load, \
             patch.object(update, "day_stats", return_value=stats), \
             patch.object(update, "fill_missing", return_value=frame), \
             patch.object(update, "write_json") as write, \
             patch.object(update, "build_index"):
            self.assertEqual(update.run(args), 0)
        self.assertEqual([c.args[1] for c in load.call_args_list],
                         list(reversed(sessions[-5:])))
        last_run = [c.args[1] for c in write.call_args_list
                    if c.args[0].name == "last_run.json"][0]
        self.assertEqual(last_run["repair_limit"], 5)
        self.assertEqual(last_run["repair_examined"], 5)


class BrokerRetryPolicyTest(unittest.TestCase):
    codes = ["1001", "1002", "1003", "1004"]

    def test_incremental_only_missing_and_failed(self):
        previous = {"success_codes": ["1001", "1003"],
                    "failed_codes": ["1002"]}
        self.assertEqual(update.broker_targets(self.codes, previous),
                         ["1002", "1004"])

    def test_full_recheck_prioritizes_missing(self):
        previous = {"success_codes": ["1001", "1003"]}
        self.assertEqual(update.broker_targets(self.codes, previous, refresh=True),
                         ["1002", "1004", "1001", "1003"])

    def test_resume_interrupted_full_recheck(self):
        previous = {"success_codes": self.codes,
                    "pending_refresh_codes": ["1003", "1004"],
                    "failed_codes": ["1002"]}
        self.assertEqual(update.broker_targets(self.codes, previous),
                         ["1002", "1003", "1004"])

    def test_complete_branch_coverage_skips_network(self):
        day = "20261224"
        old = pd.DataFrame(columns=COLS)
        coverage = {day: {"status": "complete", "success_codes": self.codes}}
        source, store = Mock(), Mock()
        with patch.object(update, "load_day", return_value=old):
            actual, changed = update.collect_day(source, day, {}, store, {}, coverage)
        self.assertIs(actual, old)
        self.assertFalse(changed)
        source.download_broker_master.assert_not_called()
        store.get.assert_not_called()

    def test_late_incremental_retries_missing_without_touching_verified_codes(self):
        day = "20261224"
        old = pd.DataFrame([[day, "買超", "1001", "台積電", "2330",
                            "2", "100", "12000", "100", "", "", "", ""]], columns=COLS)
        coverage = {day: {"status": "partial", "success_codes": ["1001"],
                          "failed_codes": ["1002"]}}
        source, store = Mock(), Mock()
        source.load_broker_codes_from_excel.return_value = ["1001", "1002", "1003"]
        source.load_broker_name_map_from_excel.return_value = {}
        source.fetch_broker_rank_df.return_value = pd.DataFrame(
            {"股票代碼": ["2330"], "金額估算": [12000], "買賣超_val": [2]})
        store.get.return_value = pd.DataFrame({"股票代碼": ["2330"], "當日收盤價": [100]})
        conf = {"broker_time_budget_minutes": 85, "broker_sleep_sec": 0, "source": "auto"}
        def records(source, result, day, code, conf, px):
            return old.assign(券商分點代號=code)
        with patch.object(update, "load_day", return_value=old), \
             patch.object(update, "read_json", return_value={}), \
             patch.object(update, "write_json"), \
             patch.object(update, "records_from_broker", side_effect=records), \
             patch.object(update, "put_day"):
            out, changed = update.collect_day(source, day, {}, store, conf, coverage)
        self.assertTrue(changed)
        self.assertEqual([c.args[0] for c in source.fetch_broker_rank_df.call_args_list],
                         ["1002", "1003"])
        self.assertEqual(set(out["券商分點代號"]), {"1001", "1002", "1003"})
        self.assertEqual(coverage[day]["status"], "complete")

if __name__ == "__main__":
    unittest.main()
