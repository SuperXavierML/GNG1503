import sqlite3
from pathlib import Path
from threading import Lock

from flask import current_app, g


SCHEMA_VERSION = 8


def get_db():
    if "db" not in g:
        if not current_app.extensions["database_schema_initialized"]:
            with current_app.extensions["database_schema_lock"]:
                if not current_app.extensions["database_schema_initialized"]:
                    initialize_database(current_app)
                    current_app.extensions["database_schema_initialized"] = True

        database_path = Path(current_app.config["DATABASE"])
        database_path.parent.mkdir(parents=True, exist_ok=True)
        g.db = sqlite3.connect(database_path, timeout=10)
        g.db.execute("PRAGMA foreign_keys = ON")
        g.db.row_factory = sqlite3.Row
    return g.db


def close_db(error=None):
    database = g.pop("db", None)
    if database is not None:
        database.close()


def init_app(app):
    app.teardown_appcontext(close_db)
    app.extensions["database_schema_lock"] = Lock()
    app.extensions["database_schema_initialized"] = False


def initialize_database(app):
    database_path = Path(app.config["DATABASE"])
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path, timeout=10)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"Database schema version {version} is newer than "
                f"supported version {SCHEMA_VERSION}."
            )
        if version == 0:
            schema_path = Path(__file__).with_name("schema.sql")
            schema = schema_path.read_text(encoding="utf-8")
            connection.executescript(
                "BEGIN IMMEDIATE;\n"
                + schema
                + f"\nPRAGMA user_version = {SCHEMA_VERSION};\nCOMMIT;"
            )
            version = SCHEMA_VERSION
        elif version == 1:
            connection.executescript(
                """
                BEGIN IMMEDIATE;
                ALTER TABLE users
                    ADD COLUMN theme_preference TEXT NOT NULL DEFAULT 'light'
                    CHECK (theme_preference IN ('light', 'dark'));
                PRAGMA user_version = 2;
                COMMIT;
                """
            )
            version = 2
        if version == 2:
            connection.executescript(
                """
                BEGIN IMMEDIATE;
                ALTER TABLE users
                    ADD COLUMN display_name TEXT NOT NULL DEFAULT '';
                UPDATE users
                SET display_name = substr(email, 1, instr(email, '@') - 1)
                WHERE display_name = '';
                CREATE TABLE messages (
                    id INTEGER PRIMARY KEY,
                    patient_profile_id INTEGER NOT NULL
                        REFERENCES patient_profiles(id) ON DELETE CASCADE,
                    sender_user_id INTEGER NOT NULL
                        REFERENCES users(id) ON DELETE RESTRICT,
                    body TEXT NOT NULL CHECK (length(trim(body)) > 0),
                    sent_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX idx_messages_patient_time
                    ON messages(patient_profile_id, sent_at, id);
                PRAGMA user_version = 3;
                COMMIT;
                """
            )
            version = 3
        if version == 3:
            connection.executescript(
                """
                BEGIN IMMEDIATE;
                ALTER TABLE messages ADD COLUMN read_at TEXT;
                UPDATE messages SET read_at = sent_at;
                CREATE INDEX idx_messages_unread
                    ON messages(patient_profile_id, sender_user_id, read_at);
                PRAGMA user_version = 4;
                COMMIT;
                """
            )
            version = 4
        if version == 4:
            connection.execute("BEGIN IMMEDIATE")
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }

            def table_columns(table_name):
                if table_name not in tables:
                    return set()
                return {
                    row[1]
                    for row in connection.execute(
                        f"PRAGMA table_info({table_name})"
                    )
                }

            if "users" in tables:
                user_columns = table_columns("users")
                additions = (
                    (
                        "patient_due_alert_enabled",
                        "INTEGER NOT NULL DEFAULT 1 "
                        "CHECK (patient_due_alert_enabled IN (0, 1))",
                    ),
                    (
                        "doctor_alert_email_enabled",
                        "INTEGER NOT NULL DEFAULT 1 "
                        "CHECK (doctor_alert_email_enabled IN (0, 1))",
                    ),
                    (
                        "doctor_inactivity_email_enabled",
                        "INTEGER NOT NULL DEFAULT 1 "
                        "CHECK (doctor_inactivity_email_enabled IN (0, 1))",
                    ),
                    (
                        "hide_analysis_tables",
                        "INTEGER NOT NULL DEFAULT 0 "
                        "CHECK (hide_analysis_tables IN (0, 1))",
                    ),
                )
                for column, definition in additions:
                    if column not in user_columns:
                        connection.execute(
                            f"ALTER TABLE users ADD COLUMN {column} {definition}"
                        )

            if "patient_profiles" in tables:
                if "inactivity_email_at" not in table_columns("patient_profiles"):
                    connection.execute(
                        "ALTER TABLE patient_profiles "
                        "ADD COLUMN inactivity_email_at TEXT"
                    )

            if "measurements" in tables:
                measurement_columns = table_columns("measurements")
                if "confirmation_count" not in measurement_columns:
                    connection.execute(
                        "ALTER TABLE measurements "
                        "ADD COLUMN confirmation_count INTEGER NOT NULL DEFAULT 0"
                    )
                if "confirmation_grade" not in measurement_columns:
                    connection.execute(
                        "ALTER TABLE measurements "
                        "ADD COLUMN confirmation_grade INTEGER "
                        "CHECK (confirmation_grade BETWEEN 0 AND 3)"
                    )

            connection.execute("PRAGMA user_version = 5")
            connection.execute("COMMIT")
            version = 5
        if version == 5:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                columns = {row[1] for row in connection.execute("PRAGMA table_info(users)")}
                if columns and "notification_email" not in columns:
                    connection.execute("ALTER TABLE users ADD COLUMN notification_email TEXT")
                connection.execute("PRAGMA user_version = 6")
            version = 6
        if version == 6:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }
                if "patient_profiles" in tables:
                    profile_columns = {
                        row[1]
                        for row in connection.execute("PRAGMA table_info(patient_profiles)")
                    }
                    if "initial_delay_seconds" in profile_columns:
                        connection.execute(
                            "UPDATE patient_profiles SET initial_delay_seconds = 28800 "
                            "WHERE initial_delay_seconds = 86400"
                        )
                if "measurements" in tables:
                    measurement_columns = {
                        row[1]
                        for row in connection.execute("PRAGMA table_info(measurements)")
                    }
                    if "next_delay_seconds" in measurement_columns:
                        connection.execute(
                            "UPDATE measurements SET next_delay_seconds = 28800 "
                            "WHERE next_delay_seconds = 86400"
                        )
                connection.execute("PRAGMA user_version = 7")
            version = 7
        if version == 7:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }
                if "patient_profiles" in tables:
                    columns = {
                        row[1]
                        for row in connection.execute(
                            "PRAGMA table_info(patient_profiles)"
                        )
                    }
                    if "measurement_due_email_at" not in columns:
                        connection.execute(
                            "ALTER TABLE patient_profiles "
                            "ADD COLUMN measurement_due_email_at TEXT"
                        )
                connection.execute("PRAGMA user_version = 8")
    finally:
        connection.close()
