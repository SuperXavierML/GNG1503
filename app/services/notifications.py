from datetime import datetime, timedelta, timezone
from hashlib import sha256
from threading import Event, Thread
import time

from flask import current_app

from app.database import get_db
from app.repositories.patient import get_latest_measurement
from app.services.email import send_resend_email


def _patient_log_ref(patient_id):
    return sha256(f"patient:{patient_id}".encode("utf-8")).hexdigest()[:12]


def _email_domain(email):
    return email.rsplit("@", 1)[-1].lower() if email and "@" in email else "invalid"


def _parse_timestamp(value):
    for pattern in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(value, pattern).replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            continue
    return None


def send_doctor_alert_email(database, patient_id, grade, systolic, diastolic):
    log_ref = _patient_log_ref(patient_id)
    current_app.logger.info(
        "Doctor alert stage=recipient_lookup patient_ref=%s grade=%s",
        log_ref,
        grade,
    )
    row = database.execute(
        """
        SELECT COALESCE(NULLIF(u.notification_email, ''), u.email) AS email,
               u.preferred_language,
               u.doctor_alert_email_enabled,
               p.display_name
        FROM patient_profiles AS p
        JOIN users AS u ON u.id = p.doctor_id
        WHERE p.id = ?
        """,
        (patient_id,),
    ).fetchone()
    if row is None:
        current_app.logger.warning(
            "Doctor alert stage=recipient_lookup result=skipped "
            "reason=no_linked_doctor patient_ref=%s",
            log_ref,
        )
        return False
    if not row["doctor_alert_email_enabled"]:
        current_app.logger.info(
            "Doctor alert stage=preference_check result=skipped reason=opted_out "
            "patient_ref=%s",
            log_ref,
        )
        return False
    current_app.logger.info(
        "Doctor alert stage=recipient_lookup result=selected patient_ref=%s "
        "recipient_domain=%s",
        log_ref,
        _email_domain(row["email"]),
    )

    if row["preferred_language"] == "fr":
        subject = "Alerte de mesure - Solutions SPHM"
        body = (
            f"Une alerte de mesure a été enregistrée pour {row['display_name']} "
            f"(grade {grade}: {systolic}/{diastolic} mmHg)."
        )
    else:
        subject = "Measurement alert - Solutions SPHM"
        body = (
            f"A measurement alert was recorded for {row['display_name']} "
            f"(grade {grade}: {systolic}/{diastolic} mmHg)."
        )
    try:
        sent = send_resend_email(row["email"], subject, body)
    except Exception:
        current_app.logger.exception(
            "Doctor alert stage=email_submission result=exception patient_ref=%s",
            log_ref,
        )
        return False
    current_app.logger.info(
        "Doctor alert stage=email_submission result=%s patient_ref=%s",
        "accepted" if sent else "failed",
        log_ref,
    )
    return sent


def send_patient_due_email(database, patient_id, due_at):
    log_ref = _patient_log_ref(patient_id)
    row = database.execute(
        """
        SELECT COALESCE(NULLIF(u.notification_email, ''), u.email) AS email,
               u.preferred_language, u.patient_due_alert_enabled
        FROM patient_profiles AS p
        JOIN users AS u ON u.id = p.patient_user_id
        WHERE p.id = ? AND u.role = 'patient'
        """,
        (patient_id,),
    ).fetchone()
    if row is None:
        current_app.logger.info(
            "Patient due email stage=recipient_lookup result=skipped "
            "reason=no_linked_patient patient_ref=%s",
            log_ref,
        )
        return False
    if not row["patient_due_alert_enabled"]:
        current_app.logger.info(
            "Patient due email stage=preference_check result=skipped "
            "reason=opted_out patient_ref=%s",
            log_ref,
        )
        return False

    if row["preferred_language"] == "fr":
        subject = "Rappel de mesure - Solutions SPHM"
        body = "Votre prochaine mesure de pression artérielle est prévue dans 5 minutes ou moins."
    else:
        subject = "Measurement reminder - Solutions SPHM"
        body = "Your next blood pressure measurement is due in 5 minutes or less."
    email_key = sha256(
        repr((current_app.config["DATABASE"], patient_id, due_at, row["email"], subject)).encode("utf-8")
    ).hexdigest()
    sent = send_resend_email(
        row["email"],
        subject,
        body,
        idempotency_key=f"measurement-due/{email_key}",
    )
    current_app.logger.info(
        "Patient due email stage=email_submission result=%s patient_ref=%s "
        "recipient_domain=%s",
        "accepted" if sent else "failed",
        log_ref,
        _email_domain(row["email"]),
    )
    return sent


def process_due_emails(app):
    with app.app_context():
        database = get_db()
        rows = database.execute(
            """
            SELECT p.id, p.created_at, p.initial_delay_seconds,
                   p.measurement_due_email_at
            FROM patient_profiles AS p
            JOIN users AS u ON u.id = p.patient_user_id
            WHERE p.profile_status = 'linked'
              AND u.role = 'patient'
              AND u.patient_due_alert_enabled = 1
            """
        ).fetchall()
        now = datetime.now(timezone.utc)
        for row in rows:
            latest = get_latest_measurement(database, row["id"])
            if latest is not None and latest["status"] == "pending_confirmation":
                continue
            if latest is None:
                base = _parse_timestamp(row["created_at"])
                delay = row["initial_delay_seconds"]
            else:
                base = _parse_timestamp(latest["next_due_base"] or latest["measured_at"])
                delay = latest["next_delay_seconds"] or row["initial_delay_seconds"]
            if base is None:
                app.logger.warning(
                    "Patient due email stage=deadline_check result=skipped "
                    "reason=invalid_reference patient_ref=%s",
                    _patient_log_ref(row["id"]),
                )
                continue
            due_at = base + timedelta(seconds=delay)
            due_at_text = due_at.strftime("%Y-%m-%dT%H:%M:%SZ")
            if row["measurement_due_email_at"] == due_at_text:
                continue
            if now < due_at - timedelta(minutes=5):
                continue
            if send_patient_due_email(database, row["id"], due_at_text):
                database.execute(
                    "UPDATE patient_profiles SET measurement_due_email_at = ? WHERE id = ?",
                    (due_at_text, row["id"]),
                )
                database.commit()


def process_inactivity_emails(app):
    with app.app_context():
        app.logger.info("Inactivity scheduler stage=cycle_start")
        database = get_db()
        rows = database.execute(
            """
            SELECT p.id, p.display_name, p.inactivity_email_at,
                   p.created_at,
                   COALESCE(NULLIF(u.notification_email, ''), u.email) AS email,
                   u.preferred_language,
                   u.doctor_inactivity_email_enabled,
                   (
                       SELECT measured_at
                       FROM measurements AS m
                       WHERE m.patient_profile_id = p.id
                         AND m.status = 'recorded'
                       ORDER BY m.measured_at DESC, m.id DESC
                       LIMIT 1
                   ) AS last_measurement_at
            FROM patient_profiles AS p
            JOIN users AS u ON u.id = p.doctor_id
            WHERE u.doctor_inactivity_email_enabled = 1
              AND p.profile_status = 'linked'
            """
        ).fetchall()
        app.logger.info(
            "Inactivity scheduler stage=candidate_query candidate_count=%s",
            len(rows),
        )

        now = datetime.now(timezone.utc)
        for row in rows:
            reference = row["last_measurement_at"] or row["created_at"]
            try:
                reference_time = datetime.strptime(
                    reference,
                    "%Y-%m-%dT%H:%M:%SZ",
                ).replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                try:
                    reference_time = datetime.strptime(
                        reference,
                        "%Y-%m-%d %H:%M:%S",
                    ).replace(tzinfo=timezone.utc)
                except (TypeError, ValueError):
                    app.logger.warning(
                        "Inactivity scheduler stage=deadline_check result=skipped "
                        "reason=invalid_reference patient_ref=%s",
                        _patient_log_ref(row["id"]),
                    )
                    continue

            elapsed_hours = (now - reference_time).total_seconds() / 3600
            if elapsed_hours <= 48:
                app.logger.debug(
                    "Inactivity scheduler stage=deadline_check result=not_due "
                    "patient_ref=%s elapsed_hours=%.2f",
                    _patient_log_ref(row["id"]),
                    elapsed_hours,
                )
                continue

            if row["inactivity_email_at"]:
                app.logger.info(
                    "Inactivity scheduler stage=duplicate_check result=skipped "
                    "reason=already_sent patient_ref=%s",
                    _patient_log_ref(row["id"]),
                )
                continue

            if row["preferred_language"] == "fr":
                subject = "Mesure manquante depuis plus de 48 heures - Solutions SPHM"
                body = (
                    f"{row['display_name']} n'a pas enregistré de mesure depuis "
                    "plus de 48 heures."
                )
            else:
                subject = "Missing measurement for more than 48 hours - Solutions SPHM"
                body = (
                    f"{row['display_name']} has not recorded a blood pressure "
                    "measurement for more than 48 hours."
                )

            # Stable across concurrent workers and retries for this inactivity episode.
            email_key = sha256(
                repr((app.config["DATABASE"], row["id"], reference,
                      row["email"], subject, body)).encode("utf-8")
            ).hexdigest()
            if send_resend_email(
                row["email"], subject, body, idempotency_key=f"inactivity/{email_key}"
            ):
                database.execute(
                    """
                    UPDATE patient_profiles
                    SET inactivity_email_at = ?
                    WHERE id = ?
                    """,
                    (now.strftime("%Y-%m-%dT%H:%M:%SZ"), row["id"]),
                )
                database.commit()
                app.logger.info(
                    "Inactivity scheduler stage=email_submission result=accepted "
                    "patient_ref=%s",
                    _patient_log_ref(row["id"]),
                )
            else:
                app.logger.warning(
                    "Inactivity scheduler stage=email_submission result=failed "
                    "patient_ref=%s retry=next_cycle",
                    _patient_log_ref(row["id"]),
                )


def start_notification_scheduler(app):
    if app.config["TESTING"] or app.extensions.get("notification_scheduler_started"):
        return
    app.extensions["notification_scheduler_started"] = True
    stop_event = Event()
    app.extensions["notification_scheduler_stop"] = stop_event
    app.logger.info(
        "Notification scheduler stage=start result=started interval_seconds=%s",
        60,
    )

    def run():
        while not stop_event.is_set():
            try:
                process_inactivity_emails(app)
                process_due_emails(app)
            except Exception:
                app.logger.exception("Notification check failed; it will retry next cycle.")
            if stop_event.wait(60):
                break
        app.logger.info("Notification scheduler stage=stop result=stopped")

    Thread(target=run, name="sphm-notifications", daemon=True).start()
