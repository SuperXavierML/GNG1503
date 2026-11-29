import tempfile
import unittest
from pathlib import Path

from app import create_app
from app.database import get_db, initialize_database
from app.repositories.doctor import create_draft_patient
from app.services.patient_linking import issue_access_code
from app.services.risk_assessment import save_risk_assessment


class ChangeRequestTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.app = create_app(
            {
                "TESTING": True,
                "DATABASE": str(Path(self.temp_dir.name) / "changes.sqlite3"),
            }
        )
        initialize_database(self.app)
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def csrf_token(self):
        with self.client.session_transaction() as session:
            return session["csrf_token"]

    def link_patient(self):
        with self.app.app_context():
            database = get_db()
            doctor = database.execute(
                """
                INSERT INTO users (email, password_hash, role)
                VALUES ('doctor-change@example.test', 'hash', 'doctor')
                """
            )
            doctor_id = doctor.lastrowid
            patient_id = create_draft_patient(database, doctor_id, "Patient Change")
            save_risk_assessment(
                database,
                doctor_id,
                patient_id,
                "test-questionnaire",
                {"test_answer": "saved"},
                0,
                140,
                90,
            )
            code = issue_access_code(database, doctor_id, patient_id)

        self.client.get("/link")
        self.client.post(
            "/link",
            data={
                "csrf_token": self.csrf_token(),
                "code": code,
                "email": "patient-change@example.test",
                "password": "patient-password",
            },
        )
        return patient_id

    @staticmethod
    def form(systolic, diastolic, pulse=72):
        form = {
            "systolic": str(systolic),
            "diastolic": str(diastolic),
            "pulse": str(pulse),
        }
        form.update(
            {
                key: "0"
                for key in (
                    "malDeTete",
                    "vertige",
                    "visionFloue",
                    "essoufflement",
                    "saignementDeNez",
                    "fatigue",
                    "confusion",
                    "perteDeBalan",
                )
            }
        )
        return form

    def test_invalid_initial_values_keep_confirmation_pending(self):
        patient_id = self.link_patient()
        self.client.get("/patient/measurements/new")
        response = self.client.post(
            "/patient/measurements/new",
            data={"csrf_token": self.csrf_token(), **self.form(215, 80)},
            follow_redirects=True,
        )
        self.assertIn(b"appear to be incorrect", response.data)

        with self.app.app_context():
            measurement = get_db().execute(
                """
                SELECT id, status FROM measurements
                WHERE patient_profile_id = ? ORDER BY id DESC LIMIT 1
                """,
                (patient_id,),
            ).fetchone()
        self.assertEqual(measurement["status"], "pending_confirmation")

        for systolic, diastolic in ((215, 80), (80, 215)):
            response = self.client.post(
                f"/patient/measurements/{measurement['id']}/confirm",
                data={
                    "csrf_token": self.csrf_token(),
                    "systolic": str(systolic),
                    "diastolic": str(diastolic),
                    "pulse": "72",
                },
                follow_redirects=True,
            )
            self.assertIn(b"appear to be incorrect", response.data)

        with self.app.app_context():
            status = get_db().execute(
                "SELECT status FROM measurements WHERE id = ?",
                (measurement["id"],),
            ).fetchone()["status"]
        self.assertEqual(status, "pending_confirmation")

    def test_patient_settings_persist_notification_and_analysis_preferences(self):
        self.link_patient()
        self.client.get("/patient/settings")
        response = self.client.post(
            "/patient/settings",
            data={
                "csrf_token": self.csrf_token(),
                "language": "en",
                "theme": "dark",
                "display_name": "Patient Change",
                "hide_analysis_tables": "1",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        with self.app.app_context():
            row = get_db().execute(
                "SELECT patient_due_alert_enabled, hide_analysis_tables FROM users WHERE role='patient'"
            ).fetchone()
        self.assertEqual(row["patient_due_alert_enabled"], 0)
        self.assertEqual(row["hide_analysis_tables"], 1)

        analysis = self.client.get("/patient/analysis")
        self.assertNotIn(b"id=\"blood-pressure-chart\"", analysis.data)
        self.assertNotIn(b"<caption>Statistics</caption>", analysis.data)


if __name__ == "__main__":
    unittest.main()
