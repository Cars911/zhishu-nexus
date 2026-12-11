import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import database
from api_gateway import app
from dependencies import require_admin
from routers import recruitment


class RecruitmentTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path_patch = patch.object(
            database, "DB_PATH", Path(self.temp_dir.name) / "recruitment-test.db"
        )
        self.db_path_patch.start()
        self.schema_patch = patch.object(database, "_SCHEMA_READY", False)
        self.schema_patch.start()
        recruitment._submission_attempts.clear()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.pop(require_admin, None)
        self.schema_patch.stop()
        self.db_path_patch.stop()
        self.temp_dir.cleanup()

    def test_submission_is_persisted_and_admin_can_review(self):
        response = self.client.post(
            "/v1/recruitment/applications",
            json={"name": "  小狼  ", "department": "信息编程部"},
        )
        self.assertEqual(response.status_code, 201)
        application_id = response.json()["id"]

        app.dependency_overrides[require_admin] = lambda: {
            "username": "admin",
            "role": "admin",
        }
        inbox = self.client.get("/v1/admin/recruitment/applications")
        self.assertEqual(inbox.status_code, 200)
        self.assertEqual(inbox.json()["new_count"], 1)
        self.assertEqual(inbox.json()["applications"][0]["name"], "小狼")
        self.assertEqual(inbox.json()["applications"][0]["department"], "信息编程部")

        reviewed = self.client.patch(
            f"/v1/admin/recruitment/applications/{application_id}",
            json={"status": "reviewed"},
        )
        self.assertEqual(reviewed.status_code, 200)
        self.assertEqual(
            self.client.get("/v1/admin/recruitment/applications").json()["new_count"],
            0,
        )

    def test_submission_rejects_unknown_departments(self):
        response = self.client.post(
            "/v1/recruitment/applications",
            json={"name": "小狼", "department": "不存在的部门"},
        )
        self.assertEqual(response.status_code, 422)

    def test_recruitment_inbox_requires_admin(self):
        response = self.client.get("/v1/admin/recruitment/applications")
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
