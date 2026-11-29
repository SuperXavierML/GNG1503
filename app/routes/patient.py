from datetime import datetime, timedelta, timezone

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from app.database import get_db
from app.repositories.messages import (
    create_message,
    list_messages,
    mark_messages_read,
)
from app.repositories.patient import (
    get_latest_measurement,
    get_linked_patient,
    get_owned_measurement,
)
from app.security import patient_required
from app.services.monitoring import (
    parse_symptoms,
    parse_vitals,
    record_confirmation,
    record_measurement,
)
from app.services.patient_history import (
    SYMPTOMS,
    SYMPTOM_ICONS,
    TIMEFRAMES,
    generate_measurement_csv,
    get_measurement_log,
    get_patient_analysis,
)
from app.translations import translate


patient = Blueprint("patient", __name__, url_prefix="/patient")


@patient.before_request
def require_pending_confirmation():
    if session.get("user_role") != "patient":
        return None

    profile = get_linked_patient(get_db(), session["user_id"])
    if profile is None:
        return None
    latest = get_latest_measurement(get_db(), profile["id"])
    if latest is None or latest["status"] != "pending_confirmation":
        return None
    if (
        request.endpoint == "patient.confirm_measurement"
        and request.view_args
        and request.view_args.get("measurement_id") == latest["id"]
    ):
        return None
    return redirect(
        url_for("patient.confirm_measurement", measurement_id=latest["id"])
    )


def _current_patient():
    profile = get_linked_patient(get_db(), session["user_id"])
    if profile is None:
        abort(404)
    return profile


def _parse_utc(value):
    if value.endswith("Z"):
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    else:
        parsed = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    return parsed.replace(tzinfo=timezone.utc)


def _next_due_at(patient_profile, latest):
    if latest is not None:
        base = _parse_utc(
            latest["next_due_base"] or latest["measured_at"]
        )
        delay = latest["next_delay_seconds"] or patient_profile[
            "initial_delay_seconds"
        ]
    else:
        base = _parse_utc(patient_profile["patient_created_at"])
        delay = patient_profile["initial_delay_seconds"]
    return (base + timedelta(seconds=delay)).strftime("%Y-%m-%dT%H:%M:%SZ")


@patient.route("/")
@patient_required
def dashboard():
    profile = _current_patient()
    latest = get_latest_measurement(get_db(), profile["id"])
    return render_template(
        "patient/dashboard.html",
        patient=profile,
        account_display_name=session.get("display_name", profile["display_name"]),
        latest=latest,
        due_alert_enabled=bool(
            get_db().execute(
                "SELECT patient_due_alert_enabled FROM users WHERE id = ?",
                (session["user_id"],),
            ).fetchone()["patient_due_alert_enabled"]
        ),
        next_due_at=None if latest and latest["status"] == "pending_confirmation"
        else _next_due_at(profile, latest),
    )


@patient.route("/measurements/new", methods=("GET", "POST"))
@patient_required
def new_measurement():
    database = get_db()
    profile = _current_patient()
    form_values = {}
    latest = get_latest_measurement(database, profile["id"])
    if latest is not None and latest["status"] == "pending_confirmation":
        return redirect(
            url_for("patient.confirm_measurement", measurement_id=latest["id"])
        )

    if request.method == "POST":
        current_app.logger.info("Patient route stage=measurement_post result=received")
        form_values = request.form.to_dict()
        try:
            systolic, diastolic, pulse = parse_vitals(request.form)
            symptoms = parse_symptoms(request.form)
            result = record_measurement(
                database, profile, systolic, diastolic, pulse, symptoms
            )
        except ValueError:
            current_app.logger.warning(
                "Patient route stage=measurement_post result=rejected reason=invalid_input"
            )
            flash("measurement_invalid", "error")
        else:
            current_app.logger.info(
                "Patient route stage=measurement_post result=processed grade=%s "
                "status=%s measurement_id=%s",
                result["grade"],
                result["status"],
                result["id"],
            )
            if result["symptom_total"] == 5:
                flash("symptom_boundary_review", "warning")
            elif result["invalid_reading"]:
                flash("confirmation_values_incorrect", "error")
            elif result["status"] == "pending_confirmation":
                flash("measurement_confirmation_required")
            else:
                flash("measurement_saved")
            if result["status"] == "pending_confirmation":
                return redirect(
                    url_for(
                        "patient.confirm_measurement",
                        measurement_id=result["id"],
                    )
                )
            return redirect(url_for("patient.dashboard"))

    return render_template(
        "patient/measurement.html",
        patient=profile,
        symptoms=SYMPTOMS,
        symptom_icons=SYMPTOM_ICONS,
        form_values=form_values,
    )


@patient.route(
    "/measurements/<int:measurement_id>/confirm", methods=("GET", "POST")
)
@patient_required
def confirm_measurement(measurement_id):
    database = get_db()
    profile = _current_patient()
    measurement = get_owned_measurement(database, profile["id"], measurement_id)
    if measurement is None or measurement["status"] != "pending_confirmation":
        abort(404)
    confirmation_error = None

    if request.method == "POST":
        try:
            systolic, diastolic, pulse = parse_vitals(request.form)
            result = record_confirmation(
                database, profile, measurement_id, systolic, diastolic, pulse
            )
        except ValueError:
            confirmation_error = "measurement_invalid"
        except LookupError:
            abort(404)
        else:
            if result["status"] == "pending_confirmation":
                if result["invalid_reading"]:
                    confirmation_error = "confirmation_values_incorrect"
                else:
                    flash("measurement_confirmation_required", "warning")
                    return redirect(
                        url_for(
                            "patient.confirm_measurement",
                            measurement_id=measurement_id,
                        )
                    )
            else:
                flash("measurement_saved")
                return redirect(url_for("patient.dashboard"))

    return render_template(
        "patient/confirmation.html",
        measurement=measurement,
        patient=profile,
        confirmation_error=confirmation_error,
    )


@patient.route("/history")
@patient_required
def history():
    return redirect(url_for("patient.analysis"))


@patient.route("/history.csv")
@patient_required
def export_history():
    return redirect(url_for("patient.analysis"))


@patient.route("/analysis.csv")
@patient_required
def export_analysis_history():
    profile = _current_patient()
    measurements = get_measurement_log(get_db(), profile)
    response = make_response(generate_measurement_csv(measurements))
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = (
        'attachment; filename="measurements.csv"'
    )
    return response


@patient.route("/analysis")
@patient_required
def analysis():
    profile = _current_patient()
    timeframe = request.args.get("range", "week")
    if timeframe not in TIMEFRAMES:
        timeframe = "week"
    analysis_data = get_patient_analysis(get_db(), profile, timeframe)
    for symptom in analysis_data["symptom_datasets"]:
        symptom["label"] = translate(symptom["label_key"])
    return render_template(
        "patient/analysis.html",
        patient=profile,
        account_display_name=session.get("display_name", profile["display_name"]),
        analysis=analysis_data,
        all_measurements=get_measurement_log(get_db(), profile),
        timeframe=timeframe,
        hide_analysis_tables=bool(
            get_db().execute(
                "SELECT hide_analysis_tables FROM users WHERE id = ?",
                (session["user_id"],),
            ).fetchone()["hide_analysis_tables"]
        ),
    )


@patient.route("/messages", methods=("GET", "POST"))
@patient_required
def messages():
    database = get_db()
    profile = _current_patient()
    mark_messages_read(database, profile["id"], session["user_id"])
    if request.method == "POST":
        body = request.form.get("body", "").strip()
        if not body:
            flash("message_required", "error")
        elif len(body) > 2000:
            flash("message_too_long", "error")
        else:
            create_message(database, profile["id"], session["user_id"], body)
            return redirect(url_for("patient.messages"))
    return render_template(
        "messages.html",
        conversation_name=translate("your_doctor"),
        messages=list_messages(database, profile["id"]),
        form_action=url_for("patient.messages"),
        back_url=url_for("patient.dashboard"),
        back_label=translate("home"),
    )


@patient.route("/settings", methods=("GET", "POST"))
@patient_required
def settings():
    if request.method == "POST":
        language = request.form.get("language")
        theme = request.form.get("theme")
        display_name = request.form.get("display_name")
        due_alert_enabled = 1 if request.form.get("patient_due_alert_enabled") == "1" else 0
        hide_analysis_tables = 1 if request.form.get("hide_analysis_tables") == "1" else 0
        if (
            language not in ("en", "fr")
            or theme not in ("light", "dark")
        ):
            abort(400)
        if display_name is not None:
            display_name = display_name.strip()
            if not display_name or len(display_name) > 100:
                abort(400)
        notification_email = request.form.get("notification_email")
        if notification_email is not None:
            notification_email = notification_email.strip()
            if notification_email and (
                len(notification_email) > 254
                or notification_email.count("@") != 1
                or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in notification_email)
                or not all(notification_email.split("@"))
            ):
                flash("email_required")
                return redirect(url_for("patient.settings"))
        database = get_db()
        if display_name is None:
            database.execute(
                """
                UPDATE users
                SET preferred_language = ?, theme_preference = ?,
                    patient_due_alert_enabled = ?, hide_analysis_tables = ?
                WHERE id = ? AND role = 'patient'
                """,
                (language, theme, due_alert_enabled, hide_analysis_tables, session["user_id"]),
            )
        else:
            database.execute(
                """
                UPDATE users
                SET preferred_language = ?, theme_preference = ?, display_name = ?,
                    patient_due_alert_enabled = ?, hide_analysis_tables = ?
                WHERE id = ? AND role = 'patient'
                """,
                (language, theme, display_name, due_alert_enabled, hide_analysis_tables, session["user_id"]),
            )
        if notification_email is not None:
            database.execute(
                "UPDATE users SET notification_email = ? WHERE id = ? AND role = ?",
                (notification_email or None, session["user_id"], "patient"),
            )
        database.commit()
        session["language"] = language
        session["theme"] = theme
        if display_name is not None:
            session["display_name"] = display_name
        flash("settings_saved")
        return redirect(url_for("patient.settings"))

    preferences = get_db().execute(
        """
        SELECT preferred_language, theme_preference, email, notification_email,
               patient_due_alert_enabled, hide_analysis_tables,
               COALESCE(NULLIF(display_name, ''), substr(email, 1, instr(email, '@') - 1))
                   AS display_name
        FROM users WHERE id = ? AND role = 'patient'
        """,
        (session["user_id"],),
    ).fetchone()
    return render_template("patient/settings.html", preferences=preferences)
