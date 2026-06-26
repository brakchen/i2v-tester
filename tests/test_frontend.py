import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent


class FrontendQueueTests(unittest.TestCase):
    def test_template_displays_navigation_and_workflow_id_relationship(self):
        index_html = (PROJECT_ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        app_js = (PROJECT_ROOT / "web" / "app.js").read_text(encoding="utf-8")
        bootstrap_css = PROJECT_ROOT / "web" / "vendor" / "bootstrap" / "bootstrap.min.css"

        self.assertTrue(bootstrap_css.exists())
        self.assertIn("vendor/bootstrap/bootstrap.min.css", index_html)
        self.assertNotIn("cdn.jsdelivr.net", index_html)
        self.assertIn('href="#workflow-section"', index_html)
        self.assertIn('href="#settings-section"', index_html)
        self.assertIn('href="#params-section"', index_html)
        self.assertIn('href="#jobs-section"', index_html)
        self.assertIn("<th>Workflow ID</th>", index_html)
        self.assertIn("job.workflowId", app_js)


if __name__ == "__main__":
    unittest.main()
