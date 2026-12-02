from datetime import datetime, timezone
from hashlib import sha256

from flask import current_app

from app.services.notifications import send_doctor_alert_email


INITIAL_DELAY_SECONDS = 8 * 60 * 60
MINIMUM_DELAY_SECONDS = 5 * 60
SYMPTOM_DELAY_IMPACT = 0.30
SYMPTOM_KEYS = (
    "malDeTete",
    "vertige",
    "visionFloue",
    "essoufflement",
    "saignementDeNez",
    "fatigue",
    "confusion",
    "perteDeBalan",
)


def _patient_log_ref(patient_id):
    return sha256(f"patient:{patient_id}".encode("utf-8")).hexdigest()[:12]


def parse_vitals(form):
    try:
        systolic = int(form.get("systolic", ""))
        diastolic = int(form.get("diastolic", ""))
        pulse = int(form.get("pulse", ""))
    except (TypeError, ValueError) as error:
        raise ValueError("Vital readings must be whole numbers.") from error
    if systolic <= 0 or diastolic <= 0 or pulse <= 0:
        raise ValueError("Vital readings must be positive.")
    return systolic, diastolic, pulse


def has_invalid_vital_relationship(systolic, diastolic):
    return (
        systolic < diastolic
        or systolic >= 210
        or diastolic > 170
    )


def parse_symptoms(form):
    symptoms = {}
    for key in SYMPTOM_KEYS:
        try:
            intensity = int(form.get(key, ""))
        except (TypeError, ValueError) as error:
            raise ValueError("Every symptom must have an intensity.") from error
        if not 0 <= intensity <= 5:
            raise ValueError("Symptom intensities must be from 0 to 5.")
        symptoms[key] = intensity
    return symptoms


def classify_grade(systolic, diastolic, patient, symptom_total=0):
    pulse_pressure = systolic - diastolic
    if systolic >= 180 or diastolic >= 110:
        return 3
    if systolic >= 160 or diastolic >= 100:
        return 2
    if (
        systolic >= patient["systolic_threshold"]
        or diastolic >= patient["diastolic_threshold"]
        or not 20 <= pulse_pressure <= 60
        or symptom_total > 8
    ):
        return 1
    return 0


def _next_delay(database, patient_id, grade, symptom_total, exclude_id=None):
    if grade == 3:
        return MINIMUM_DELAY_SECONDS

    points = 0.5 * symptom_total * SYMPTOM_DELAY_IMPACT
    if grade == 2:
        factor = min(1, 0.7 + 0.05 * points)
        return max(
            MINIMUM_DELAY_SECONDS,
            round(INITIAL_DELAY_SECONDS * (1 - factor)),
        )
    if grade == 1:
        factor = min(1, 0.5 + 0.05 * points)
        return max(
            MINIMUM_DELAY_SECONDS,
            round(INITIAL_DELAY_SECONDS * (1 - factor)),
        )

    parameters = [patient_id]
    exclusion = ""
    if exclude_id is not None:
        exclusion = "AND id != ?"
        parameters.append(exclude_id)
    previous = database.execute(
        f"""
        SELECT grade, next_delay_seconds
        FROM measurements
        WHERE patient_profile_id = ? AND status = 'recorded' {exclusion}
        ORDER BY measured_at DESC, id DESC
        LIMIT 2
        """,
        parameters,
    ).fetchall()
    if len(previous) == 2 and all(row["grade"] == 0 for row in previous):
        return INITIAL_DELAY_SECONDS
    if previous:
        return min(
            INITIAL_DELAY_SECONDS,
            previous[0]["next_delay_seconds"] or INITIAL_DELAY_SECONDS,
        )
    return INITIAL_DELAY_SECONDS


def _timestamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _update_measurement_alert(
    database, patient_id, measurement_id, grade, measured_at, confirmed=False
):
    existing = database.execute(
        "SELECT id, grade FROM alerts WHERE measurement_id = ?",
        (measurement_id,),
    ).fetchone()
    if existing is not None:
        if confirmed and grade == 0:
            database.execute("DELETE FROM alerts WHERE id = ?", (existing["id"],))
        else:
            database.execute(
                """
                UPDATE alerts
                SET grade = ?, reason = ?, acknowledged_at = NULL
                WHERE id = ?
                """,
                (
                    grade,
                    "measurement_alert_confirmed" if confirmed else "measurement_alert",
                    existing["id"],
                ),
            )
    elif grade > 0:
        database.execute(
            """
            INSERT INTO alerts
                (patient_profile_id, measurement_id, grade, reason, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                patient_id,
                measurement_id,
                grade,
                "measurement_confirmation_alert" if confirmed else "measurement_alert",
                measured_at,
            ),
        )


def record_measurement(database, patient, systolic, diastolic, pulse, symptoms):
    symptom_total = sum(symptoms.values())
    patient_ref = _patient_log_ref(patient["id"])
    current_app.logger.info(
        "Measurement stage=record_start patient_ref=%s symptom_total=%s",
        patient_ref,
        symptom_total,
    )
    with database:
        database.execute("BEGIN IMMEDIATE")
        latest = database.execute(
            """
            SELECT id, grade, status FROM measurements
            WHERE patient_profile_id = ?
            ORDER BY measured_at DESC, id DESC LIMIT 1
            """,
            (patient["id"],),
        ).fetchone()
        if latest is not None and latest["status"] == "pending_confirmation":
            raise ValueError("A confirmation reading is required first.")

        grade = classify_grade(systolic, diastolic, patient, symptom_total)
        status = (
            "pending_confirmation"
            if has_invalid_vital_relationship(systolic, diastolic)
            or (latest["grade"] if latest is not None else 0) != grade
            else "recorded"
        )
        delay = _next_delay(database, patient["id"], grade, symptom_total)
        measured_at = _timestamp()
        result = database.execute(
            """
            INSERT INTO measurements
                (patient_profile_id, measured_at, grade, status, next_delay_seconds)
            VALUES (?, ?, ?, ?, ?)
            """,
            (patient["id"], measured_at, grade, status, delay),
        )
        measurement_id = result.lastrowid
        database.execute(
            """
            INSERT INTO vital_readings
                (measurement_id, reading_kind, systolic, diastolic, pulse, measured_at)
            VALUES (?, 'initial', ?, ?, ?, ?)
            """,
            (measurement_id, systolic, diastolic, pulse, measured_at),
        )
        database.executemany(
            """
            INSERT INTO symptom_entries (measurement_id, symptom_key, intensity)
            VALUES (?, ?, ?)
            """,
            [
                (measurement_id, key, symptoms[key])
                for key in SYMPTOM_KEYS
            ],
        )
        _update_measurement_alert(
            database,
            patient["id"],
            measurement_id,
            grade,
            measured_at,
        )
        current_app.logger.info(
            "Measurement stage=transaction_committed_pending patient_ref=%s "
            "measurement_id=%s grade=%s status=%s delay_seconds=%s",
            patient_ref,
            measurement_id,
            grade,
            status,
            delay,
        )
        database.execute(
            """
            UPDATE patient_profiles
            SET inactivity_email_at = NULL,
                measurement_due_email_at = NULL
            WHERE id = ?
            """,
            (patient["id"],),
        )
    if grade > 0:
        current_app.logger.info(
            "Measurement stage=alert_dispatch patient_ref=%s measurement_id=%s "
            "grade=%s result=deferred_until_confirmation",
            patient_ref,
            measurement_id,
            grade,
        )
    return {
        "id": measurement_id,
        "grade": grade,
        "status": status,
        "next_delay_seconds": delay,
        "pulse_pressure": systolic - diastolic,
        "symptom_total": symptom_total,
        "invalid_reading": has_invalid_vital_relationship(
            systolic,
            diastolic,
        ),
    }


def record_confirmation(
    database, patient, measurement_id, systolic, diastolic, pulse
):
    with database:
        database.execute("BEGIN IMMEDIATE")
        measurement = database.execute(
            """
            SELECT id, measured_at, grade, status,
                   confirmation_count, confirmation_grade, next_delay_seconds
            FROM measurements
            WHERE id = ? AND patient_profile_id = ?
            """,
            (measurement_id, patient["id"]),
        ).fetchone()
        if measurement is None or measurement["status"] != "pending_confirmation":
            raise LookupError("Pending measurement not found.")

        symptom_total = database.execute(
            """
            SELECT COALESCE(SUM(intensity), 0)
            FROM symptom_entries WHERE measurement_id = ?
            """,
            (measurement_id,),
        ).fetchone()[0]
        grade = classify_grade(systolic, diastolic, patient, symptom_total)
        measured_at = _timestamp()
        invalid = has_invalid_vital_relationship(systolic, diastolic)
        previous_confirmation_grade = measurement["confirmation_grade"]
        confirmation_count = measurement["confirmation_count"]

        if invalid:
            should_finalize = False
        else:
            should_finalize = (
                grade == measurement["grade"]
                or (
                    previous_confirmation_grade is not None
                    and grade == previous_confirmation_grade
                )
            )

        if should_finalize:
            delay = _next_delay(
                database,
                patient["id"],
                grade,
                symptom_total,
                exclude_id=measurement_id,
            )
            updated = database.execute(
                """
                UPDATE measurements
                SET grade = ?, status = 'recorded', next_delay_seconds = ?,
                    confirmation_count = confirmation_count + 1,
                    confirmation_grade = ?
                WHERE id = ? AND patient_profile_id = ?
                  AND status = 'pending_confirmation'
                """,
                (grade, delay, grade, measurement_id, patient["id"]),
            )
        else:
            delay = measurement["next_delay_seconds"]
            if invalid:
                updated = database.execute(
                    """
                    UPDATE measurements
                    SET confirmation_count = confirmation_count + 1
                    WHERE id = ? AND patient_profile_id = ?
                      AND status = 'pending_confirmation'
                    """,
                    (measurement_id, patient["id"]),
                )
            else:
                updated = database.execute(
                    """
                    UPDATE measurements
                    SET confirmation_count = confirmation_count + 1,
                        confirmation_grade = ?
                    WHERE id = ? AND patient_profile_id = ?
                      AND status = 'pending_confirmation'
                    """,
                    (grade, measurement_id, patient["id"]),
                )
        if updated.rowcount != 1:
            raise LookupError("Pending measurement not found.")
        database.execute(
            """
            DELETE FROM vital_readings
            WHERE measurement_id = ? AND reading_kind = 'confirmation'
            """,
            (measurement_id,),
        )
        database.execute(
            """
            INSERT INTO vital_readings
                (measurement_id, reading_kind, systolic, diastolic, pulse, measured_at)
            VALUES (?, 'confirmation', ?, ?, ?, ?)
            """,
            (measurement_id, systolic, diastolic, pulse, measured_at),
        )
        if should_finalize:
            _update_measurement_alert(
                database,
                patient["id"],
                measurement_id,
                grade,
                measured_at,
                confirmed=True,
            )
            database.execute(
                """
                UPDATE patient_profiles
                SET inactivity_email_at = NULL,
                    measurement_due_email_at = NULL
                WHERE id = ?
                """,
                (patient["id"],),
            )
            should_notify = grade > 0
    if should_finalize and should_notify:
        current_app.logger.info(
            "Measurement stage=confirmation_alert_dispatch patient_ref=%s "
            "measurement_id=%s grade=%s result=calling_doctor_notification",
            patient["id"],
            measurement_id,
            grade,
        )
        alert_sent = send_doctor_alert_email(
            database,
            patient["id"],
            grade,
            systolic,
            diastolic,
        )
        current_app.logger.info(
            "Measurement stage=confirmation_alert_dispatch patient_ref=%s "
            "measurement_id=%s result=%s",
            patient["id"],
            measurement_id,
            "accepted" if alert_sent else "not_accepted",
        )
    return {
        "id": measurement_id,
        "grade": grade,
        "status": "recorded" if should_finalize else "pending_confirmation",
        "next_delay_seconds": delay,
        "pulse_pressure": systolic - diastolic,
        "symptom_total": symptom_total,
        "invalid_reading": invalid,
    }
