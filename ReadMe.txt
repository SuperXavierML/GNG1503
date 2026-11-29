AIA : Partie assistée par Claude, Anthropic, 08/11/2026

J'ai utilisé Claude afin de m'aider à corriger et à nettoyer mes tests. 
J'ai également utilisé Claude pour créer des cas de test permettant de vérifier le fonctionnement de 
l'application. Le résultat final demeure le reflet de ma logique et le fruit de mon travail.

Notification email setup
========================
The existing Flask services send doctor alerts through POST https://api.resend.com/emails.
Set RESEND_API_KEY and RESEND_FROM_EMAIL in the server environment before starting
the application. Do not put the API key in source control. Restart after changing them.
RESEND_FROM_EMAIL should use a domain verified in your Resend account.
The default onboarding@resend.dev sender can only send to your Resend account email:
https://resend.com/docs/knowledge-base/403-error-resend-dev-domain

Doctor emails use the notification email saved in settings and the account language.
An empty notification email falls back to the account email; the sign-in address
does not change. Both doctor and patient settings expose this optional field.
Patient email triggers are not added. Existing databases migrate automatically.
Both alert and inactivity emails
can be disabled independently in doctor settings. Initial abnormal readings and
finalized updates to existing alerts notify the doctor, including a final grade 0.
Patient five-minute reminders remain in-app/browser alerts on the open dashboard;
the requirements do not request patient email reminders.

Inactivity checks run on startup and every 30 minutes while the server is running.
Only linked profiles with inactivity emails enabled are eligible. The reference is
the latest recorded measurement, or profile creation if none exists. More than 48
hours must elapse. Successful requests mark the episode sent; failed requests are
retried on the next check. TESTING disables the background scheduler.

The sender retries network errors, HTTP 429, and HTTP 5xx up to three total attempts.
Retries reuse an idempotency key. Inactivity checks use a stable episode key across
workers. Resend retains these keys for 24 hours:
https://resend.com/docs/dashboard/emails/idempotency-keys
Acceptance requires a successful HTTP response containing an email ID; the ID is
logged at INFO level. This is API acceptance, not proof of inbox delivery. Inspect
the Resend dashboard to verify delivery or bounces.

Run the focused tests with: python -m unittest discover -s tests -p test_notifications.py
These tests mock the REST transport and never send real email.

Operational limits of the preserved architecture: measurement emails still run
inside the existing database transaction. After three failed attempts, they are
logged but are not persisted for later retry. There is no durable queue or delivery
webhook. Each app process starts its own scheduler; provider idempotency reduces
duplicate inactivity sends within its 24-hour window. Initial pending measurements
still reset the inactivity marker, although only recorded measurements determine
the inactivity reference. Changing that existing policy requires a separate decision.
