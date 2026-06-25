import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent


class FrontendQueueTests(unittest.TestCase):
    def test_jobs_table_displays_workflow_id_relationship(self):
        index_html = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        app_js = (PROJECT_ROOT / "web" / "app.js").read_text(encoding="utf-8")

        self.assertIn("<th>Workflow ID</th>", index_html)
        self.assertIn("job.workflowId", app_js)


if __name__ == "__main__":
    unittest.main()
