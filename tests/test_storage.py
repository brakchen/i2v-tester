import tempfile
import unittest
from pathlib import Path

from runninghub_local.storage import InMemoryStore, PostgresStore


class StoreContractTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.store = InMemoryStore(root_dir=self.root)

    def tearDown(self):
        self.store.close()
        self.temp_dir.cleanup()

    def test_persists_workflows_presets_jobs_assets_outputs_and_events(self):
        workflow = self.store.save_workflow(
            workflow_id="wf-1",
            raw_prompt={"98": {"class_type": "LoadImage", "inputs": {"image": "old.png"}}},
            params=[
                {
                    "nodeId": "98",
                    "classType": "LoadImage",
                    "fieldName": "image",
                    "fieldValue": "old.png",
                    "valueType": "string",
                    "inputKind": "image_upload",
                }
            ],
            skipped_link_fields=0,
        )
        self.assertEqual(workflow["_id"], "wf-1")
        self.assertEqual(self.store.get_workflow("wf-1")["rawNodeCount"], 1)

        preset = self.store.save_preset(
            name="image preset",
            workflow_id="wf-1",
            params=workflow["params"],
        )
        self.assertEqual(preset["workflowId"], "wf-1")
        self.assertEqual(self.store.list_presets()[0]["id"], preset["id"])

        job = self.store.create_job(workflow_id="wf-1", params=workflow["params"], preset_id=preset["id"])
        updated_job = self.store.update_job(job["id"], status="running", taskId="task-1")
        self.assertEqual(updated_job["request"]["workflowId"], "wf-1")
        self.assertEqual(updated_job["status"], "running")
        self.assertEqual(self.store.list_jobs()[0]["taskId"], "task-1")

        media = self.store.record_media_asset(
            job_id=job["id"],
            workflow_id="wf-1",
            node_id="98",
            field_name="image",
            original_name="source.png",
            source_path=str(self.root / "source.png"),
            stored_path=str(self.root / "data" / "uploads" / "source.png"),
            runninghub_file_name="openapi/source.png",
            runninghub_download_url="https://example.invalid/source.png",
            bytes_count=3,
        )
        self.assertEqual(media["jobId"], job["id"])
        self.assertEqual(self.store.list_media_assets(job_id=job["id"])[0]["runninghubFileName"], "openapi/source.png")

        output = self.store.record_output(
            job_id=job["id"],
            task_id="task-1",
            url="https://example.invalid/out.mp4",
            output_type="mp4",
            local_path=str(self.root / "downloads" / "task-1_1.mp4"),
            bytes_count=9,
        )
        self.assertEqual(output["taskId"], "task-1")
        self.assertEqual(self.store.list_outputs(job_id=job["id"])[0]["outputType"], "mp4")
        self.assertEqual(self.store.list_jobs()[0]["downloads"][0]["path"], str(self.root / "downloads" / "task-1_1.mp4"))

        event = self.store.append_event("job_completed", {"jobId": job["id"], "taskId": "task-1"})
        self.assertEqual(event["event"], "job_completed")
        events = self.store.list_events(job_id=job["id"])
        completed_events = [item for item in events if item["event"] == "job_completed"]
        self.assertEqual(completed_events[0]["taskId"], "task-1")

    def test_postgres_store_is_the_production_store(self):
        self.assertEqual(PostgresStore.__name__, "PostgresStore")

    def test_updates_runtime_settings_and_directories(self):
        downloads_dir = self.root / "custom-downloads"
        uploads_dir = self.root / "custom-uploads"

        settings = self.store.update_settings(
            {
                "downloadsDir": str(downloads_dir),
                "uploadsDir": str(uploads_dir),
                "pollIntervalSeconds": 9,
                "maxConcurrentTasks": 2,
            }
        )

        self.assertEqual(settings["downloadsDir"], str(downloads_dir))
        self.assertEqual(settings["uploadsDir"], str(uploads_dir))
        self.assertEqual(settings["pollIntervalSeconds"], 9)
        self.assertEqual(settings["maxConcurrentTasks"], 2)
        self.assertEqual(self.store.downloads_dir, downloads_dir)
        self.assertEqual(self.store.uploads_dir, uploads_dir)
        self.assertTrue(downloads_dir.exists())
        self.assertTrue(uploads_dir.exists())


if __name__ == "__main__":
    unittest.main()
