import tempfile
import unittest
from pathlib import Path

from runninghub_local.storage import InMemoryStore
from runninghub_local.task_manager import TaskManager


class FakeRunningHubClient:
    def upload_media_file(self, path):
        return {
            "code": 0,
            "data": {
                "fileName": "openapi/uploaded.png",
                "download_url": "https://example.invalid/uploaded.png",
            },
        }


class FakeCompletedClient:
    def __init__(self, api_key):
        self.api_key = api_key

    def query_task(self, task_id):
        return {
            "taskId": task_id,
            "status": "SUCCESS",
            "results": [
                {
                    "url": "https://example.invalid/output.mp4",
                    "outputType": "mp4",
                }
            ],
        }

    def download_url(self, url, output_path):
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"video")


class TaskManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.store = InMemoryStore(root_dir=self.root)
        self.manager = TaskManager(self.store)

    def tearDown(self):
        self.store.close()
        self.temp_dir.cleanup()

    def test_prepare_node_info_uploads_local_image_and_records_media_asset(self):
        image_path = self.root / "source.png"
        image_path.write_bytes(b"img")
        job = self.store.create_job(
            workflow_id="wf-1",
            preset_id=None,
            params=[
                {
                    "nodeId": "98",
                    "classType": "LoadImage",
                    "fieldName": "image",
                    "fieldValue": "old.png",
                    "valueType": "string",
                    "inputKind": "image_upload",
                    "localImagePath": str(image_path),
                }
            ],
        )

        node_info_list, uploads = self.manager.prepare_node_info_list(job["id"], FakeRunningHubClient(), job["params"])

        self.assertEqual(node_info_list[0]["fieldValue"], "openapi/uploaded.png")
        self.assertEqual(uploads[0]["fileName"], "openapi/uploaded.png")
        assets = self.store.list_media_assets(job_id=job["id"])
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0]["nodeId"], "98")
        self.assertEqual(assets[0]["runninghubFileName"], "openapi/uploaded.png")

    def test_resume_unfinished_running_job_queries_status_and_downloads_output(self):
        job = self.store.create_job(workflow_id="wf-1", preset_id=None, params=[])
        request = dict(job["request"])
        request["taskId"] = "task-1"
        self.store.update_job(job["id"], status="running", taskId="task-1", request=request)
        manager = TaskManager(self.store, client_factory=FakeCompletedClient, poll_interval=0)

        summary = manager.resume_unfinished(api_key="key", wait=True)

        updated = self.store.get_job(job["id"])
        self.assertEqual(summary["resumed"], 1)
        self.assertEqual(updated["status"], "completed")
        self.assertEqual(updated["remoteStatus"], "SUCCESS")
        outputs = self.store.list_outputs(job_id=job["id"])
        self.assertEqual(len(outputs), 1)
        self.assertEqual(outputs[0]["localPath"], str(self.store.downloads_dir / "task-1_1.mp4"))
        self.assertTrue(Path(outputs[0]["localPath"]).exists())

    def test_resume_without_api_key_marks_unfinished_jobs_blocked(self):
        job = self.store.create_job(workflow_id="wf-1", preset_id=None, params=[])

        summary = self.manager.resume_unfinished(api_key="", wait=True)

        updated = self.store.get_job(job["id"])
        self.assertEqual(summary["blocked"], 1)
        self.assertEqual(updated["status"], "blocked_missing_api_key")
        self.assertIn("RUNNINGHUB_API_KEY", updated["error"])


if __name__ == "__main__":
    unittest.main()
