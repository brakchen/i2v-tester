import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runninghub_local.config import load_app_config


class ConfigTests(unittest.TestCase):
    def test_loads_downloads_dir_from_config_file_relative_to_project_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config_path = root / "config.json"
            config_path.write_text(json.dumps({"downloadsDir": "custom-downloads"}), encoding="utf-8")

            config = load_app_config(root_dir=root, config_path=config_path)

            self.assertEqual(config.downloads_dir, root / "custom-downloads")

    def test_loads_database_url_from_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            database_url = "postgresql://user:pass@example.invalid:5432/db"

            with patch.dict("os.environ", {"DATABASE_URL": database_url}, clear=False):
                config = load_app_config(root_dir=root, config_path=root / "missing.json")

            self.assertEqual(config.database_url, database_url)


if __name__ == "__main__":
    unittest.main()
