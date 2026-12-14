import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "hooks" / "unified"))
from validate_gate import ValidationError, validate


def base_config():
    return {
        "schema": "unified-gate/v1",
        "hosts": {},
        "hooks": {
            "h": {
                "status": "candidate",
                "mode": "live",
                "target_chat": "chat",
                "prompt_ref": "prompt",
                "interval_min": 5,
                "on_change_safetynet_min": 0,
                "ledger": "ledger",
                "safety_net": "cron:safety",
                "origin": "hook:origin",
            }
        },
        "items": [
            {
                "id": "i",
                "hook": "h",
                "source": {"kind": "local_json", "path": "state.json"},
                "select": "$",
                "key": "id",
                "expect": {"source_present": True},
            }
        ],
    }


class ValidateShapeTests(unittest.TestCase):
    def assert_invalid(self, config):
        with self.assertRaises(ValidationError):
            validate(config)

    def test_expect_fields_are_nonempty_string_lists(self):
        for field in ("require", "record_keys", "columns"):
            config = base_config()
            config["items"][0]["expect"][field] = "id"
            self.assert_invalid(config)
            config = base_config()
            config["items"][0]["expect"][field] = [""]
            self.assert_invalid(config)

    def test_columns_only_apply_to_sqlite(self):
        config = base_config()
        config["items"][0]["expect"]["columns"] = ["id"]
        self.assert_invalid(config)

        config = base_config()
        config["items"][0]["source"] = {
            "kind": "local_sqlite", "path": "state.db", "table": "items"
        }
        config["items"][0]["expect"]["columns"] = ["id"]
        validate(config)

    def test_sqlite_params_are_scalar_sequence_or_mapping(self):
        config = base_config()
        config["items"][0]["source"] = {
            "kind": "local_sqlite", "db": "state.db",
            "query": "SELECT id FROM items WHERE status = ?",
            "params": ["submitted"],
        }
        validate(config)

        # 名前付きプレースホルダーには辞書を渡せる。
        config["items"][0]["source"].update(query="SELECT id FROM items WHERE status = :status",
                                            params={"status": "submitted"})
        validate(config)
        for params in ("submitted", [["nested"]], {"status": []}):
            invalid = copy.deepcopy(config)
            invalid["items"][0]["source"]["params"] = params
            self.assert_invalid(invalid)

        config["items"][0]["expect"]["require"] = ["active"]
        self.assert_invalid(config)


if __name__ == "__main__":
    unittest.main()
