import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

from app import create_app
from app.database import get_db
from app.services.email import send_resend_email
from app.services.monitoring import record_measurement, record_confirmation, SYMPTOM_KEYS
from app.services.notifications import (
    process_due_emails, process_inactivity_emails, send_doctor_alert_email,
    start_notification_scheduler,
)


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = create_app({
            "TESTING": True,
            "DATABASE": str(Path(self.temp.name) / "notifications.sqlite3"),
            "RESEND_API_KEY": "test-key",
            "RESEND_FROM_EMAIL": "sender@example.test",
        })
        self.context = self.app.app_context()
        self.context.push()
        self.addCleanup(self.context.pop)
        self.db = get_db()
        self.db.execute("INSERT INTO users (email, password_hash, role) VALUES ('doctor@example.test', 'hash', 'doctor')")
        self.db.execute("""INSERT INTO patient_profiles
            (doctor_id, display_name, profile_status, systolic_threshold, diastolic_threshold, created_at)
            VALUES (1, 'Patient Test', 'linked', 140, 90, '2020-01-01 00:00:00')""")
        self.db.commit()
        self.patient = self.db.execute("SELECT * FROM patient_profiles WHERE id = 1").fetchone()
        self.http = patch("app.services.email.request.urlopen").start()
        self.addCleanup(patch.stopall)
        self.response = MagicMock()
        self.response.status = 200
        self.response.read.return_value = b'{"id":"email-test-id"}'
        self.http.return_value.__enter__.return_value = self.response
        self.sleep = patch("app.services.email.time.sleep").start()

    def test_rest_contract_and_acceptance(self):
        self.assertTrue(send_resend_email("doctor@example.test", "Subject", "Body"))
        request = self.http.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.resend.com/emails")
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(request.get_header("User-agent"), "Solutions-SPHM/1.0")
        self.assertEqual(json.loads(request.data), {
            "from": "sender@example.test", "to": ["doctor@example.test"],
            "subject": "Subject", "text": "Body",
        })
        self.assertEqual(self.http.call_args.kwargs["timeout"], 10)

    def test_settings_save_recipient_for_both_roles_and_keep_login_email(self):
        self.db.execute("INSERT INTO users (email, password_hash, role) VALUES ('patient@example.test', 'hash', 'patient')")
        self.db.commit()
        client = self.app.test_client()
        for user_id, role in ((1, "doctor"), (2, "patient")):
            with self.subTest(role=role):
                with client.session_transaction() as session:
                    session["user_id"] = user_id
                    session["user_role"] = role
                page = client.get(f"/{role}/settings")
                self.assertIn(b'name="notification_email"', page.data)
                with client.session_transaction() as session:
                    csrf = session["csrf_token"]
                form = {"csrf_token": csrf, "language": "en", "theme": "light",
                        "notification_email": "  notifications@example.test  ",
                        "doctor_alert_email_enabled": "1", "doctor_inactivity_email_enabled": "1"}
                response = client.post(f"/{role}/settings", data=form, follow_redirects=True)
                self.assertEqual(response.status_code, 200)
                self.assertIn(b'value="notifications@example.test"', response.data)
                row = self.db.execute("SELECT email, notification_email FROM users WHERE id = ?", (user_id,)).fetchone()
                self.assertEqual(row["email"], f"{role}@example.test")
                self.assertEqual(row["notification_email"], "notifications@example.test")
        send_doctor_alert_email(self.db, 1, 2, 160, 100)
        self.assertEqual(json.loads(self.http.call_args.args[0].data)["to"], ["notifications@example.test"])
        process_inactivity_emails(self.app)
        self.assertEqual(json.loads(self.http.call_args.args[0].data)["to"], ["notifications@example.test"])

    def test_settings_reject_invalid_email_and_allow_reset(self):
        client = self.app.test_client()
        with client.session_transaction() as session:
            session["user_id"] = 1
            session["user_role"] = "doctor"
        client.get("/doctor/settings")
        with client.session_transaction() as session:
            csrf = session["csrf_token"]
        self.db.execute("UPDATE users SET notification_email = 'saved@example.test' WHERE id = 1")
        self.db.commit()
        form = {"csrf_token": csrf, "language": "en", "theme": "light",
                "doctor_alert_email_enabled": "1", "doctor_inactivity_email_enabled": "1"}
        for invalid in ("missing-at", "@example.test", "two@@example.test", "a b@example.test", "x" * 255 + "@example.test"):
            response = client.post("/doctor/settings", data={**form, "notification_email": invalid}, follow_redirects=True)
            self.assertIn(b"Enter a valid email address", response.data)
            self.assertEqual(self.db.execute("SELECT notification_email FROM users WHERE id = 1").fetchone()[0], "saved@example.test")
        client.post("/doctor/settings", data=form)
        self.assertEqual(self.db.execute("SELECT notification_email FROM users WHERE id = 1").fetchone()[0], "saved@example.test")
        client.post("/doctor/settings", data={**form, "notification_email": ""})
        self.assertIsNone(self.db.execute("SELECT notification_email FROM users WHERE id = 1").fetchone()[0])
        send_doctor_alert_email(self.db, 1, 2, 160, 100)
        self.assertEqual(json.loads(self.http.call_args.args[0].data)["to"], ["doctor@example.test"])

    def test_missing_configuration_does_not_send(self):
        for field in ("RESEND_API_KEY", "RESEND_FROM_EMAIL"):
            with patch.dict(self.app.config, {field: ""}):
                self.assertFalse(send_resend_email("doctor@example.test", "S", "B"))
        self.http.assert_not_called()

    def test_transient_failure_retries_same_idempotency_key(self):
        success = self.http.return_value
        self.http.side_effect = [URLError("offline"), success]
        self.assertTrue(send_resend_email("doctor@example.test", "S", "B"))
        keys = [call.args[0].get_header("Idempotency-key") for call in self.http.call_args_list]
        self.assertTrue(keys[0])
        self.assertEqual(keys, [keys[0], keys[0]])

    def test_http_error_retry_policy(self):
        for status, attempts in ((401, 1), (403, 1), (422, 1), (429, 3), (503, 3)):
            with self.subTest(status=status):
                self.http.reset_mock()
                self.http.side_effect = lambda *a, **kw: self.raise_http(status)
                self.assertFalse(send_resend_email("doctor@example.test", "S", "B"))
                self.assertEqual(self.http.call_count, attempts)

    @staticmethod
    def raise_http(status):
        raise HTTPError("https://api.resend.com/emails", status, "failed", {}, None)

    def test_invalid_success_response_is_not_accepted(self):
        for body in (b'{}', b'not json', b'[]'):
            self.response.read.return_value = body
            self.assertFalse(send_resend_email("doctor@example.test", "S", "B"))

    def test_doctor_language_recipient_and_opt_out(self):
        self.db.execute("UPDATE users SET preferred_language = 'fr'")
        self.assertTrue(send_doctor_alert_email(self.db, 1, 2, 160, 100))
        payload = json.loads(self.http.call_args.args[0].data)
        self.assertEqual(payload["to"], ["doctor@example.test"])
        self.assertIn("enregistrée", payload["text"])
        self.assertIn("160/100", payload["text"])
        self.http.reset_mock()
        self.db.execute("UPDATE users SET doctor_alert_email_enabled = 0")
        self.assertFalse(send_doctor_alert_email(self.db, 1, 2, 160, 100))
        self.assertFalse(send_doctor_alert_email(self.db, 999, 2, 160, 100))
        self.http.assert_not_called()

    def test_inactivity_once_and_opt_out(self):
        process_inactivity_emails(self.app)
        process_inactivity_emails(self.app)
        self.assertEqual(self.http.call_count, 1)
        self.db.execute("UPDATE patient_profiles SET inactivity_email_at = NULL")
        self.db.execute("UPDATE users SET doctor_inactivity_email_enabled = 0")
        self.db.commit()
        process_inactivity_emails(self.app)
        self.assertEqual(self.http.call_count, 1)

    def test_failed_inactivity_is_retried_next_cycle(self):
        self.http.side_effect = URLError("offline")
        process_inactivity_emails(self.app)
        self.assertIsNone(self.db.execute("SELECT inactivity_email_at FROM patient_profiles").fetchone()[0])
        first_key = self.http.call_args.args[0].get_header("Idempotency-key")
        self.http.side_effect = None
        process_inactivity_emails(self.app)
        self.assertEqual(first_key, self.http.call_args.args[0].get_header("Idempotency-key"))
        self.assertIsNotNone(self.db.execute("SELECT inactivity_email_at FROM patient_profiles").fetchone()[0])

    def test_patient_due_email_uses_patient_recipient_and_sends_once(self):
        due_at = datetime.now(timezone.utc) + timedelta(minutes=1)
        self.db.execute(
            "INSERT INTO users (email, password_hash, role, patient_due_alert_enabled) "
            "VALUES ('patient@example.test', 'hash', 'patient', 1)"
        )
        self.db.execute(
            """
            UPDATE patient_profiles
            SET patient_user_id = 2, profile_status = 'linked',
                created_at = ?, initial_delay_seconds = 300,
                measurement_due_email_at = NULL
            WHERE id = 1
            """,
            ((due_at - timedelta(minutes=4)).strftime("%Y-%m-%dT%H:%M:%SZ"),),
        )
        self.db.commit()

        process_due_emails(self.app)
        process_due_emails(self.app)

        self.assertEqual(self.http.call_count, 1)
        payload = json.loads(self.http.call_args.args[0].data)
        self.assertEqual(payload["to"], ["patient@example.test"])
        self.assertIn("due in 5 minutes", payload["text"])

    def test_exact_48_hour_boundary_and_unlinked_profiles(self):
        now = datetime(2026, 1, 3, tzinfo=timezone.utc)
        with patch("app.services.notifications.datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            for age, expected in ((48, 0), (48 + 1 / 3600, 1)):
                self.http.reset_mock()
                reference = (now - timedelta(hours=age)).strftime("%Y-%m-%dT%H:%M:%SZ")
                self.db.execute("UPDATE patient_profiles SET created_at = ?, inactivity_email_at = NULL", (reference,))
                self.db.commit()
                process_inactivity_emails(self.app)
                self.assertEqual(self.http.call_count, expected)
        self.http.reset_mock()
        self.db.execute("UPDATE patient_profiles SET profile_status = 'ready', inactivity_email_at = NULL")
        self.db.commit()
        process_inactivity_emails(self.app)
        self.http.assert_not_called()

    def test_alert_confirmation_to_normal_does_not_send_alert(self):
        result = record_measurement(self.db, self.patient, 160, 100, 72, dict.fromkeys(SYMPTOM_KEYS, 0))
        self.assertEqual(self.http.call_count, 0)
        record_confirmation(self.db, self.patient, result["id"], 120, 80, 72)
        self.assertEqual(self.http.call_count, 0)
        record_confirmation(self.db, self.patient, result["id"], 120, 80, 72)
        self.assertEqual(self.http.call_count, 0)
        self.assertIsNone(
            self.db.execute(
                "SELECT 1 FROM alerts WHERE measurement_id = ?", (result["id"],)
            ).fetchone()
        )

    def test_grade_three_measurement_emails_doctor_after_confirmation(self):
        result = record_measurement(
            self.db,
            self.patient,
            180,
            110,
            72,
            dict.fromkeys(SYMPTOM_KEYS, 0),
        )
        self.assertEqual(result["grade"], 3)
        self.assertEqual(self.http.call_count, 0)
        record_confirmation(self.db, self.patient, result["id"], 180, 110, 72)
        self.assertEqual(self.http.call_count, 1)
        payload = json.loads(self.http.call_args.args[0].data)
        self.assertEqual(payload["to"], ["doctor@example.test"])
        self.assertIn("grade 3", payload["text"])

    def test_scheduler_survives_error_and_starts_once(self):
        with patch("app.services.notifications.Thread") as thread, patch("app.services.notifications.Event") as event, patch("app.services.notifications.process_inactivity_emails") as process:
            start_notification_scheduler(self.app)
            thread.assert_not_called()
            self.app.config["TESTING"] = False
            start_notification_scheduler(self.app)
            start_notification_scheduler(self.app)
            thread.assert_called_once()
            event.return_value.is_set.return_value = False
            event.return_value.wait.side_effect = [False, True]
            process.side_effect = [RuntimeError("database temporarily unavailable"), None]
            thread.call_args.kwargs["target"]()
            self.assertEqual(process.call_count, 2)


if __name__ == "__main__":
    unittest.main()
