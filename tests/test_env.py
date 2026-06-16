import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from quantbot.env import load_environment


class EnvTests(unittest.TestCase):
    def test_load_environment_reads_local_env_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / ".env").write_text(
                "\n".join(
                    [
                        "# ignored",
                        "QUANTBOT_SAMPLE=plain",
                        'QUANTBOT_QUOTED="two words"',
                        "export QUANTBOT_EXPORTED=true",
                        "QUANTBOT_EMPTY=",
                    ]
                ),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                loaded = load_environment(root)

                self.assertEqual(loaded, root / ".env")
                self.assertEqual(os.environ["QUANTBOT_SAMPLE"], "plain")
                self.assertEqual(os.environ["QUANTBOT_QUOTED"], "two words")
                self.assertEqual(os.environ["QUANTBOT_EXPORTED"], "true")
                self.assertEqual(os.environ["QUANTBOT_EMPTY"], "")

    def test_load_environment_preserves_existing_values_by_default(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / ".env").write_text("TRADING_LIVE_ENABLED=true", encoding="utf-8")
            with patch.dict(os.environ, {"TRADING_LIVE_ENABLED": "false"}, clear=True):
                load_environment(root)

                self.assertEqual(os.environ["TRADING_LIVE_ENABLED"], "false")


if __name__ == "__main__":
    unittest.main()
