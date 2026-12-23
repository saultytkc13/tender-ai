"""
TenderAI — Auth Module (auth.py)
===================================
Handles user registration, login, and password management.
"""

import os
import secrets
import bcrypt
from supabase import create_client, Client

# bcrypt ignores (and since version 5 rejects) anything past 72 bytes.
MAX_PASSWORD_BYTES = 72


def get_admin_client() -> Client:
    """Get Supabase client with service role key (bypasses RLS)."""
    url = os.environ.get("SUPABASE_URL")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or os.environ.get("SUPABASE_SERVICE_KEY")

    if not url:
        raise EnvironmentError("SUPABASE_URL is not set.")
    if not key:
        raise EnvironmentError("SUPABASE_SERVICE_ROLE_KEY (or SUPABASE_SERVICE_KEY) is not set.")

    return create_client(url, key)


def _find_user(admin: Client, email: str, columns: str = "id, email") -> dict | None:
    """The account for an email, whether or not the capitals match what was typed."""
    result = admin.table("users") \
                  .select(columns) \
                  .in_("email", list({email, email.lower()})) \
                  .execute()
    rows = result.data or []
    return next((r for r in rows if r["email"] == email), rows[0] if rows else None)


# ── Register ──────────────────────────────────────────────────

def register_user(email: str, password: str) -> dict:
    """Register a new user. Returns {success, user?} or {success, error?}."""
    try:
        admin = get_admin_client()

        if _find_user(admin, email):
            return {"success": False, "error": "Email already registered"}
        email = email.lower()

        password_hash = bcrypt.hashpw(
            password.encode("utf-8"),
            bcrypt.gensalt()
        ).decode("utf-8")

        result = admin.table("users").insert({
            "email": email,
            "password_hash": password_hash,
            "role": "user"
        }).execute()

        user = result.data[0]
        return {"success": True, "user": user}

    except Exception as e:
        print(f"[auth] Register error: {e}")
        return {"success": False, "error": "Registration failed. Please try again."}


# ── Login ─────────────────────────────────────────────────────

def login_user(email: str, password: str) -> dict:
    """Login by checking hashed password."""
    try:
        admin = get_admin_client()

        user = _find_user(admin, email, "id, email, password_hash, role")

        if not user:
            return {"success": False, "error": "Invalid email or password"}

        # Cut to 72 bytes: how older bcrypt versions hashed longer passwords.
        if bcrypt.checkpw(password.encode("utf-8")[:MAX_PASSWORD_BYTES],
                          user["password_hash"].encode("utf-8")):
            safe_user = {
                "id": user["id"],
                "email": user["email"],
                "role": user.get("role", "user")
            }
            return {"success": True, "user": safe_user}
        else:
            return {"success": False, "error": "Invalid email or password"}

    except Exception as e:
        print(f"[auth] Login error: {e}")
        return {"success": False, "error": "Login failed. Please try again."}


# ── Password Reset ────────────────────────────────────────────

def create_reset_token(email: str) -> tuple | None:
    """(stored email, new token) for an existing account, or None."""
    try:
        user = _find_user(get_admin_client(), email)
        if not user:
            return None  # User not found — don't reveal this
        return user["email"], secrets.token_urlsafe(32)

    except Exception as e:
        print(f"[auth] Create reset token error: {e}")
        return None


def update_password(email: str, new_password: str) -> dict:
    """Update a user's password."""
    try:
        admin = get_admin_client()

        password_hash = bcrypt.hashpw(
            new_password.encode("utf-8"),
            bcrypt.gensalt()
        ).decode("utf-8")

        admin.table("users") \
             .update({"password_hash": password_hash}) \
             .eq("email", email) \
             .execute()

        return {"success": True}

    except Exception as e:
        print(f"[auth] Update password error: {e}")
        return {"success": False, "error": "Could not update the password."}
