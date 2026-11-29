import os


class Config:
    DATABASE = os.environ.get("DATABASE_PATH")
    SECRET_KEY = os.environ.get("SECRET_KEY")
    TESTING = False
    RESEND_API_KEY = os.environ.get("RESEND_API_KEY")
    RESEND_FROM_EMAIL = os.environ.get(
        "RESEND_FROM_EMAIL",
        "Solutions SPHM <onboarding@resend.dev>",
    )
