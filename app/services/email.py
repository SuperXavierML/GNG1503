import json
import time
from urllib.error import HTTPError, URLError
from urllib import request
from uuid import uuid4

from flask import current_app


def send_resend_email(to_email, subject, body, *, idempotency_key=None):
    """Submit an email; True means API acceptance, not inbox delivery."""
    api_key = current_app.config.get("RESEND_API_KEY")
    if not api_key:
        current_app.logger.error(
            "Email stage=configuration result=skipped reason=missing_api_key"
        )
        return False

    sender = current_app.config.get("RESEND_FROM_EMAIL")
    if not sender or not to_email:
        current_app.logger.error(
            "Email stage=configuration result=skipped reason=missing_sender_or_recipient"
        )
        return False

    recipient_domain = (
        to_email.rsplit("@", 1)[-1].lower() if "@" in to_email else "invalid"
    )
    sender_domain = (
        sender.rsplit("@", 1)[-1].lower() if "@" in sender else "invalid"
    )
    current_app.logger.info(
        "Email stage=request_prepared recipient_domain=%s sender_domain=%s "
        "subject_kind=%s idempotent=%s",
        recipient_domain,
        sender_domain,
        "measurement_alert" if "alert" in subject.lower() else "inactivity_or_other",
        bool(idempotency_key),
    )

    payload = json.dumps(
        {
            "from": sender,
            "to": [to_email],
            "subject": subject,
            "text": body,
        }
    ).encode("utf-8")
    http_request = request.Request(
        "https://api.resend.com/emails",
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Idempotency-Key": idempotency_key or str(uuid4()),
            "User-Agent": "Solutions-SPHM/1.0",
        },
        method="POST",
    )
    for attempt in range(3):
        try:
            with request.urlopen(http_request, timeout=10) as response:
                if not 200 <= response.status < 300:
                    current_app.logger.error("Resend rejected email: HTTP %s", response.status)
                    return False
                result = json.loads(response.read())
                if not isinstance(result, dict) or not result.get("id"):
                    current_app.logger.error(
                        "Email stage=resend_response result=rejected reason=missing_email_id"
                    )
                    return False
                current_app.logger.info(
                    "Email stage=resend_response result=accepted provider_id=%s",
                    result["id"],
                )
                return True
        except HTTPError as error:
            status = error.code
            try:
                error_body = error.read().decode("utf-8", "replace")
            except (AttributeError, OSError, UnicodeError):
                error_body = ""
            error.close()
            current_app.logger.warning(
                "Email stage=resend_response result=failed http_status=%s%s",
                status,
                f" ({error_body})" if error_body else "",
            )
            if status != 429 and not 500 <= status < 600:
                return False
        except (URLError, TimeoutError, OSError) as error:
            current_app.logger.warning(
                "Email stage=resend_request result=failed reason=network_error "
                "error_type=%s",
                type(error).__name__,
            )
        except Exception as error:
            current_app.logger.exception(
                "Email stage=resend_request result=failed reason=unexpected_error "
                "error_type=%s",
                type(error).__name__,
            )
            return False
        if attempt < 2:
            time.sleep(2 ** attempt)
    current_app.logger.error(
        "Email stage=resend_request result=failed reason=retry_limit attempts=3"
    )
    return False
