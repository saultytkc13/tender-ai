"""Test setup: no network, no database. Run with `python -m pytest`."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.update(FLASK_SECRET_KEY="test-secret", APP_ENV="test")
for name in ("GROQ_API_KEY", "GEMINI_API_KEY", "RESEND_API_KEY", "MAIL_FROM",
             "APP_BASE_URL", "RENDER_EXTERNAL_URL", "AI_TOKEN_LIMIT"):
    os.environ[name] = ""  # set, so a local .env file cannot fill them in
