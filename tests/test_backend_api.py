from pathlib import Path
import sys
import tempfile
import unittest

from fastapi.testclient import TestClient


PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR))

import luna.backend_api as backend_api


class BackendApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(backend_api.app)

    def test_health_reports_backend_status(self):
        original = backend_api.analysis_service.engine_available
        backend_api.analysis_service.engine_available = lambda: True
        try:
            response = self.client.get("/health")
        finally:
            backend_api.analysis_service.engine_available = original

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "ok")
        self.assertTrue(payload["engine_available"])

    def test_architecture_endpoint_marks_frontend_and_backend_roles(self):
        response = self.client.get("/api/v1/architecture")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["frontend"]["entrypoint"], "app/main.py")
        self.assertEqual(payload["backend"]["entrypoint"], "luna/backend_api.py")

    def test_review_document_encodes_marked_docx_bytes_as_base64(self):
        original = backend_api.analysis_service.review_document
        backend_api.analysis_service.review_document = lambda *args, **kwargs: {
            "path": "memo.docx",
            "marked_docx_bytes": b"abc123",
            "observations": [],
        }
        try:
            response = self.client.post(
                "/api/v1/reviews/document",
                json={
                    "path": "memo.docx",
                    "source_label": "MEMORIA",
                    "rapid_mode": True,
                },
            )
        finally:
            backend_api.analysis_service.review_document = original

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["marked_docx_base64"], "YWJjMTIz")
        self.assertNotIn("marked_docx_bytes", payload)

    def test_job_stages_endpoint_returns_items(self):
        original = backend_api.analysis_service.list_job_stages
        backend_api.analysis_service.list_job_stages = lambda job_id: [
            {"stage_name": "memory_review", "status": "running", "progress": 40}
        ]
        try:
            response = self.client.get("/api/v1/jobs/job-1/stages")
        finally:
            backend_api.analysis_service.list_job_stages = original

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["items"][0]["stage_name"], "memory_review")
        self.assertEqual(payload["items"][0]["status"], "running")

    def test_start_job_accepts_selected_review_json_inputs(self):
        captured: dict[str, object] = {}
        original = backend_api.analysis_service.start_analysis_job
        backend_api.analysis_service.start_analysis_job = lambda *args, **kwargs: captured.update(kwargs) or {"job_id": "job-ctx"}
        try:
            response = self.client.post(
                "/api/v1/jobs",
                json={
                    "project_name": "Proyecto Demo",
                    "word_path": "D:/memoria.docx",
                    "cad_path": "D:/plano.pdf",
                    "selected_word_review_json_path": "D:/selected_memory_review.json",
                    "selected_cad_review_json_path": "D:/selected_plan_review.json",
                    "selected_word_run_id": "run-word-1",
                    "selected_cad_run_id": "run-cad-1",
                },
            )
        finally:
            backend_api.analysis_service.start_analysis_job = original

        self.assertEqual(response.status_code, 200)
        self.assertEqual(captured["selected_review_run_ids"], {"word": "run-word-1", "cad": "run-cad-1"})
        self.assertEqual(
            str(captured["selected_review_json_paths"]["word"]),
            "D:\\selected_memory_review.json",
        )
        self.assertEqual(
            str(captured["selected_review_json_paths"]["cad"]),
            "D:\\selected_plan_review.json",
        )

    def test_job_events_endpoint_returns_items(self):
        original = backend_api.analysis_service.list_job_events
        backend_api.analysis_service.list_job_events = lambda job_id: [
            {"stage_name": "memory_review", "level": "info", "message": "worker tomo etapa"}
        ]
        try:
            response = self.client.get("/api/v1/jobs/job-1/events")
        finally:
            backend_api.analysis_service.list_job_events = original

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["items"][0]["level"], "info")

    def test_job_baselines_endpoint_returns_items(self):
        original = backend_api.analysis_service.get_job_stage_baselines
        backend_api.analysis_service.get_job_stage_baselines = lambda job_id: [
            {"stage_name": "memory_review", "selected_scope": "block", "selected_seconds": 180}
        ]
        try:
            response = self.client.get("/api/v1/jobs/job-1/baselines")
        finally:
            backend_api.analysis_service.get_job_stage_baselines = original

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["items"][0]["selected_scope"], "block")
        self.assertEqual(payload["items"][0]["selected_seconds"], 180)

    def test_job_llm_runs_endpoint_returns_items(self):
        original = backend_api.analysis_service.list_job_llm_runs
        backend_api.analysis_service.list_job_llm_runs = lambda job_id, stage_name=None: [
            {
                "stage_name": stage_name or "memory_review",
                "model_name": "deepseek-reasoner",
                "provider": "deepseek",
                "status": "completed",
            }
        ]
        try:
            response = self.client.get("/api/v1/jobs/job-1/llm-runs?stage_name=memory_review")
        finally:
            backend_api.analysis_service.list_job_llm_runs = original

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["items"][0]["stage_name"], "memory_review")
        self.assertEqual(payload["items"][0]["model_name"], "deepseek-reasoner")

    def test_job_artifacts_endpoint_returns_items(self):
        original = backend_api.analysis_service.list_job_artifacts
        backend_api.analysis_service.list_job_artifacts = lambda job_id, artifact_type=None: [
            {"stage_name": "final_report", "artifact_type": artifact_type or "final_report_docx", "path": "demo.docx"}
        ]
        try:
            response = self.client.get("/api/v1/jobs/job-1/artifacts?artifact_type=final_report_docx")
        finally:
            backend_api.analysis_service.list_job_artifacts = original

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["items"][0]["artifact_type"], "final_report_docx")

    def test_job_feedback_endpoints_roundtrip(self):
        original_list = backend_api.analysis_service.list_job_feedback
        original_create = backend_api.analysis_service.create_job_feedback
        backend_api.analysis_service.list_job_feedback = lambda job_id: [
            {"stage_name": "compare_review", "reviewer_user": "adm1", "accepted": True, "score": 5.0}
        ]
        backend_api.analysis_service.create_job_feedback = lambda **kwargs: {
            "stage_name": kwargs["stage_name"],
            "reviewer_user": kwargs["reviewer_user"],
            "accepted": kwargs["accepted"],
            "score": kwargs["score"],
            "notes": kwargs["notes"],
        }
        try:
            list_response = self.client.get("/api/v1/jobs/job-1/feedback")
            post_response = self.client.post(
                "/api/v1/jobs/job-1/feedback",
                json={
                    "stage_name": "compare_review",
                    "reviewer_user": "adm1",
                    "accepted": True,
                    "score": 5.0,
                    "notes": "Listo",
                },
            )
        finally:
            backend_api.analysis_service.list_job_feedback = original_list
            backend_api.analysis_service.create_job_feedback = original_create

        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(list_response.json()["items"][0]["reviewer_user"], "adm1")
        self.assertEqual(post_response.status_code, 200)
        self.assertEqual(post_response.json()["stage_name"], "compare_review")

    def test_pipeline_queue_health_endpoint_returns_queue_data(self):
        original = backend_api.analysis_service.get_pipeline_queue_health
        backend_api.analysis_service.get_pipeline_queue_health = lambda: {
            "available": True,
            "backend": "redis",
            "redis_url": "redis://localhost:6379/0",
            "queues": {"luna.stage.memory_extract": 1, "luna.stage.compare_review": 0},
        }
        try:
            response = self.client.get("/api/v1/pipeline/queue-health")
        finally:
            backend_api.analysis_service.get_pipeline_queue_health = original

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["available"])
        self.assertEqual(payload["queues"]["luna.stage.memory_extract"], 1)

    def test_local_programs_runtime_endpoint_returns_detected_programs(self):
        original = backend_api.analysis_service.get_local_program_status
        backend_api.analysis_service.get_local_program_status = lambda: {
            "runtime": {"platform": "Windows", "python_version": "3.12"},
            "programs": [{"name": "Microsoft Word", "available": True, "path": "C:/Word.exe"}],
            "document_support": [{"document": "DWG", "support_level": "alto"}],
            "libraries": [],
        }
        try:
            response = self.client.get("/api/v1/runtime/local-programs")
        finally:
            backend_api.analysis_service.get_local_program_status = original

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["runtime"]["platform"], "Windows")
        self.assertTrue(payload["programs"][0]["available"])

    def test_open_file_endpoint_serves_allowed_file_inline(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            sample = Path(tmp_dir) / "demo.docx"
            sample.write_bytes(b"demo")
            original_roots = backend_api.BACKEND_ALLOWED_FILE_ROOTS
            backend_api.BACKEND_ALLOWED_FILE_ROOTS = (Path(tmp_dir).resolve(),)
            try:
                response = self.client.get("/api/v1/open-file", params={"path": str(sample)})
            finally:
                backend_api.BACKEND_ALLOWED_FILE_ROOTS = original_roots

        self.assertEqual(response.status_code, 200)
        self.assertIn('inline; filename="demo.docx"', response.headers.get("content-disposition", ""))
        self.assertEqual(
            response.headers.get("content-type"),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        self.assertEqual(response.content, b"demo")


if __name__ == "__main__":
    unittest.main()
