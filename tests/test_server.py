import tempfile
import unittest
from pathlib import Path

from runninghub_local.server import create_app
from runninghub_local.storage import InMemoryStore
from runninghub_local.task_manager import TaskManager


class FlaskServerTests(unittest.TestCase):
    def test_home_renders_jinja_template_with_local_bootstrap_and_nav(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = InMemoryStore(root_dir=root)
            app = create_app(root_dir=Path(__file__).resolve().parent.parent, store=store, task_manager=TaskManager(store))

            response = app.test_client().get("/")

            store.close()

        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("/static/vendor/bootstrap/bootstrap.min.css", html)
        self.assertNotIn("cdn.jsdelivr.net", html)
        self.assertIn('href="#workflow-section"', html)
        self.assertIn('href="#settings-section"', html)
        self.assertIn('href="#params-section"', html)
        self.assertIn('href="#jobs-section"', html)
        self.assertIn("工作流", html)
        self.assertIn("配置", html)
        self.assertIn("节点参数", html)
        self.assertIn("任务队列", html)

    def test_settings_api_updates_store_and_runtime_task_manager_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = InMemoryStore(root_dir=root)
            manager = TaskManager(store)
            app = create_app(root_dir=Path(__file__).resolve().parent.parent, store=store, task_manager=manager)
            client = app.test_client()
            try:
                updated = client.post(
                    "/api/settings",
                    json={
                        "downloadsDir": str(root / "new-downloads"),
                        "uploadsDir": str(root / "new-uploads"),
                        "pollIntervalSeconds": 7,
                        "maxConcurrentTasks": 2,
                    },
                ).get_json()
                state = client.get("/api/state").get_json()
            finally:
                store.close()

        self.assertEqual(updated["settings"]["downloadsDir"], str(root / "new-downloads"))
        self.assertEqual(state["downloadsDir"], str(root / "new-downloads"))
        self.assertEqual(state["activeLimit"], 2)
        self.assertEqual(state["settings"]["pollIntervalSeconds"], 7)


if __name__ == "__main__":
    unittest.main()
