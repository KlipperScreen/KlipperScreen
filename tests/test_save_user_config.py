"""Unit tests for KlipperScreenConfig.save_user_config_options.

The options changed in the UI are saved below the "Do not edit" line of
KlipperScreen.conf. If one of them can't be parsed on the next start, none of
them are loaded.
"""

import builtins
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ks_includes.config import KlipperScreenConfig


class SaveUserConfigTest(unittest.TestCase):
    def setUp(self):
        # KlipperScreenConfig installs the active language into builtins
        self.addCleanup(setattr, builtins, "_", builtins._)
        self.addCleanup(setattr, builtins, "ngettext", builtins.ngettext)
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        self.config_path = os.path.join(directory, "KlipperScreen.conf")

    def _load(self):
        return KlipperScreenConfig(self.config_path, screen=MagicMock())

    def _save_and_reload(self, user_config, section, option, value):
        with open(self.config_path, "w") as config_file:
            config_file.write(user_config)
        config = self._load()
        config.set(section, option, value)
        config.save_user_config_options()
        return self._load()

    def test_numeric_spoolman_options(self):
        for option in ("spool_low_limit", "sync_rate"):
            for value in ("0", "1", "20", "0.5"):
                with self.subTest(option=option, value=value):
                    config = self._save_and_reload(
                        f"[main]\n[spoolman]\n{option}: {value}\n", "main", "move_speed_xy", "120"
                    )
                    self.assertEqual(config.errors, [])
                    self.assertEqual(config.get_config().get("spoolman", option), value)
                    self.assertEqual(config.get_main_config().get("move_speed_xy"), "120")

    def test_boolean_options(self):
        for user_value, value in (("True", False), ("False", True), ("false", True)):
            with self.subTest(user_value=user_value, value=value):
                config = self._save_and_reload(
                    f"[main]\n[spoolman]\nhide_archived: {user_value}\n",
                    "spoolman",
                    "hide_archived",
                    value,
                )
                self.assertEqual(config.errors, [])
                self.assertEqual(config.get_config().getboolean("spoolman", "hide_archived"), value)


if __name__ == "__main__":
    unittest.main()
