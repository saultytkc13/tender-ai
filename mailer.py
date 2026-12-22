"""
Transactional email through Resend's HTTPS API.

HTTPS rather than SMTP because Render's free web services block SMTP ports.
Needs two environment variables: RESEND_API_KEY and MAIL_FROM
(for example "TenderAI <no-reply@yourdomain.com>", on a domain verified in Resend).
"""

import logging
import os

import requests

log = logging.getLogger(__name__)

API_URL = "https://api.resend.com/emails"


def is_configured() -> bool:
    return bool(os.environ.get("RESEND_API_KEY") and os.environ.get("MAIL_FROM"))


def send_email(to: str, subject: str, text: str) -> bool:
    """Send a plain-text email. Returns False (and logs why) if it could not be sent."""
    if not is_configured():
        return False
    try:
        response = requests.post(
            API_URL,
            timeout=15,
            headers={"Authorization": f"Bearer {os.environ['RESEND_API_KEY']}",
                     "User-Agent": "tenderai/1.0"},
            json={"from": os.environ["MAIL_FROM"], "to": [to], "subject": subject, "text": text},
        )
        response.raise_for_status()
        return True
    except requests.RequestException as e:
        log.error("Could not send email: %s", e)
        return False
