import os
import resend
from dotenv import load_dotenv

load_dotenv()

resend.api_key = os.getenv("RESEND_API_KEY")

if not resend.api_key:
    raise ValueError("RESEND_API_KEY non configurée.")

try:
    response = resend.Emails.send({
        "from": "Test <onboarding@resend.dev>",
        "to": ["xavier.levac07@gmail.com"],
        "subject": "Test de notification",
        "html": "<h1>Test réussi</h1><p>Resend fonctionne.</p>"
    })

    print("Courriel envoyé avec succès !")
    print(response)

except Exception as e:
    print("Erreur :", e)
