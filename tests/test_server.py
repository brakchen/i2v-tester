import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from runninghub_local.server import build_server


class ServerSettingsTests(unittest.TestCase):
    def test_settings_api_updates_store_and_runtime_task_manager_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            web_dir = root / "web"
            web_dir.mkdir()
            (web_dir / "index.html").write_text("ok", encoding="utf-8")
            server, store = build_server(
                root_dir=root,
                host="127.0.0.1",
                port=0,
                data_dir=root / "data",
                downloads_dir=root / "downloads",
                uploads_dir=root / "uploads",
                db_path=root / "data" / "db.json",
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                request = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/settings",
                    data=json.dumps(
                        {
                            "downloadsDir": str(root / "new-downloads"),
                            "uploadsDir": str(root / "new-uploads"),
                            "pollIntervalSeconds": 7,
                            "maxConcurrentTasks": 2,
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                updated = json.load(urllib.request.urlopen(request))
                state = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state"))
            finally:
                server.shutdown()
                server.server_close()
                store.close()

        self.assertEqual(updated["settings"]["downloadsDir"], str(root / "new-downloads"))
        self.assertEqual(state["downloadsDir"], str(root / "new-downloads"))
        self.assertEqual(state["activeLimit"], 2)
        self.assertEqual(state["settings"]["pollIntervalSeconds"], 7)


if __name__ == "__main__":
    unittest.main()
