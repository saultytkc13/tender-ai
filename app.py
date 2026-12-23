"""
TenderAI — Flask Application
============================
See README.md for setup and environment variables.
"""

import hashlib
import json
import os
import secrets
import threading
import warnings
from datetime import timedelta

from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, jsonify, send_from_directory
)
from flask_wtf.csrf import CSRFProtect
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.utils import secure_filename
from dotenv import load_dotenv

load_dotenv()  # before the imports below: some read their settings at import

import mailer
from auth import (
    register_user, login_user, create_reset_token, update_password,
    MAX_PASSWORD_BYTES
)
from db import (
    get_company_profile, save_company_profile, save_tender, get_tender,
    save_analysis, get_analysis, get_analysis_history,
    get_dashboard_stats, create_lead, get_leads, update_lead,
    save_feedback, is_admin, get_admin_stats,
    save_password_reset, get_password_reset, expire_password_resets,
    save_contact_message
)
from analyzer import (
    extract_text_from_pdf, pages_from_text, pages_to_text, pages_from_stored,
    extract_questions, analyze_tender, normalize_questions, normalize_report,
    MAX_PDF_PAGES
)

app = Flask(__name__, static_folder="static")

APP_ENV = os.environ.get("APP_ENV", "development")
IS_STAGING = APP_ENV != "production"


# ── Config ────────────────────────────────────────────────────
def _session_secret():
    secret = os.environ.get("FLASK_SECRET_KEY") or os.environ.get("SECRET_KEY")
    if secret:
        return secret
    warnings.warn("FLASK_SECRET_KEY is not set. Set it to a long random string.", stacklevel=2)
    # Never a value written in the source code: anyone could forge a login with it.
    private = os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or os.environ.get("SUPABASE_SERVICE_KEY")
    if private:
        return hashlib.sha256(f"tenderai-session:{private}".encode()).hexdigest()
    return secrets.token_hex(32)


app.secret_key = _session_secret()

# Render (like most hosts) puts a proxy in front of the app. Without this every
# visitor appears to have the proxy's address and shares one rate limit.
PROXY_HOPS = int(os.environ.get("TRUSTED_PROXY_HOPS") or 1)
if PROXY_HOPS:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=PROXY_HOPS, x_proto=1)

# ── Session cookie security ───────────────────────────────────
app.config["SESSION_COOKIE_SECURE"] = APP_ENV == "production"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)

# ── CSRF Protection ───────────────────────────────────────────
app.config["WTF_CSRF_TIME_LIMIT"] = 3600  # 1 hour
# The extra Referer check only applies to requests known to be HTTPS, which the
# app could not tell before ProxyFix. Off, so form posts behave as they did.
app.config["WTF_CSRF_SSL_STRICT"] = False
csrf = CSRFProtect(app)

# ── Uploads ───────────────────────────────────────────────────
MAX_FILE_SIZE = 10 * 1024 * 1024  # 10 MB
ALLOWED_EXTENSIONS = {"pdf"}
app.config["MAX_CONTENT_LENGTH"] = 14 * 1024 * 1024
app.config["MAX_FORM_MEMORY_SIZE"] = 3 * 1024 * 1024  # long pasted tenders

# ── Rate Limiting ─────────────────────────────────────────────
limiter = Limiter(
    key_func=get_remote_address,
    app=app,
    default_limits=["120 per minute", "2000 per hour"],
    storage_uri="memory://"
)

CALENDLY_URL = os.environ.get("CALENDLY_URL", "https://calendly.com")
SUPPORT_EMAIL = "support@tenderai.in"

# Per-analysis overrides: form field -> profile column.
OVERRIDE_TEXT = (("override_domain", "domain"),
                 ("override_turnover", "annual_turnover_lakhs"),
                 ("override_experience", "years_experience"))
OVERRIDE_YES_NO = (("override_similar_work", "similar_work_certificates_available"),
                   ("override_gst", "gst_available"),
                   ("override_msme", "msme_available"),
                   ("override_iso", "iso_available"))


# ── Template context globals ──────────────────────────────────
@app.context_processor
def inject_globals():
    return {
        "ga_id": os.environ.get("GA_MEASUREMENT_ID", ""),
        "clarity_id": os.environ.get("CLARITY_PROJECT_ID", ""),
        "is_staging": IS_STAGING,
    }


# ── Security headers on every response ────────────────────────
@app.after_request
def set_security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if request.endpoint == "reset_password":  # the URL holds the token
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cache-Control"] = "no-store"
    if APP_ENV == "production":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if IS_STAGING:
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


# ── Helpers ───────────────────────────────────────────────────
def logged_in():
    return "user_id" in session


def require_login():
    if not logged_in():
        # Save the page the user was trying to access
        if request.method == "GET":
            session["next_url"] = request.full_path.rstrip("?")
        flash("Please login to continue.", "error")
        return redirect(url_for("login"))
    return None


def safe_next(target):
    """A path on this site, or None (blocks redirects to other websites)."""
    if (target and target.startswith("/") and not target.startswith("//")
            and "\\" not in target and all(c >= " " for c in target)):
        return target
    return None


def user_or_ip():
    return session.get("user_id") or get_remote_address()


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def password_problem(password, confirm_password):
    if len(password) < 8:
        return "Password must be at least 8 characters."
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        return "Password is too long. Please use 72 characters or fewer."
    if password != confirm_password:
        return "Passwords do not match."
    return None


# ================================================================
# PUBLIC PAGES
# ================================================================

@app.route("/")
def landing():
    # Logged-in users: go straight to dashboard (no need to see landing)
    if logged_in():
        return redirect(url_for("dashboard"))
    return render_template("landing.html")


@app.route("/about")
def about():
    return render_template("about.html")


@app.route("/pricing")
def pricing():
    return render_template("pricing.html")


@app.route("/contact", methods=["GET", "POST"])
@limiter.limit("5 per minute", methods=["POST"])
def contact():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip()
        message = request.form.get("message", "").strip()

        if not name or not email or not message:
            flash("Please fill in all fields.", "error")
            return render_template("contact.html")

        if "@" not in email or "." not in email:
            flash("Please enter a valid email address.", "error")
            return render_template("contact.html")

        if len(message) < 10:
            flash("Message is too short. Please provide more detail.", "error")
            return render_template("contact.html")

        result = save_contact_message(name, email, message)
        if result["success"]:
            flash("Thank you! Your message has been sent. We'll get back to you within 24 hours.", "success")
        else:
            flash(f"Error sending message. Please email us at {SUPPORT_EMAIL}", "error")

        return render_template("contact.html")

    return render_template("contact.html")


@app.route("/sample-report")
def sample_report():
    return render_template("sample_report.html")


@app.route("/terms")
def terms():
    return render_template("terms.html")


@app.route("/privacy")
def privacy():
    return render_template("privacy.html")


@app.route("/refund")
def refund():
    return render_template("refund.html")


# ================================================================
# AUTH
# ================================================================

@app.route("/register", methods=["GET", "POST"])
@limiter.limit("5 per minute", methods=["POST"])
def register():
    if logged_in():
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "").strip()
        confirm_password = request.form.get("confirm_password", "").strip()
        terms_agreed = request.form.get("terms_agreed")

        # Validation
        if not email or not password:
            flash("Email and password are required.", "error")
            return render_template("register.html")

        problem = password_problem(password, confirm_password)
        if problem:
            flash(problem, "error")
            return render_template("register.html")

        if not terms_agreed:
            flash("You must agree to the Terms of Service and Privacy Policy.", "error")
            return render_template("register.html")

        result = register_user(email, password)

        if result["success"]:
            user = result["user"]
            user_id = user["id"]

            # Save company profile from registration form
            profile_data = {
                "company_name": request.form.get("company_name", ""),
                "registration_number": request.form.get("registration_number", ""),
                "pan_number": request.form.get("pan_number", ""),
                "annual_turnover_lakhs": request.form.get("turnover", 0),
                "years_experience": request.form.get("experience", 0),
                "domain": request.form.get("domain", ""),
                "sub_domains": request.form.get("sub_domains", ""),
                "employee_count": request.form.get("employee_count", 0),
                "certifications": request.form.get("certifications", ""),
                "address": request.form.get("address", ""),
                "phone": request.form.get("phone", ""),
                "company_email": request.form.get("company_email", email),
            }
            saved = save_company_profile(user_id, profile_data)

            # Only set session on success — do NOT touch session on failure
            # to avoid clearing an existing logged-in session
            session["user_id"] = user_id
            session["user_email"] = user.get("email", email)
            session["user_role"] = user.get("role", "user")
            flash("Account created successfully! Welcome to TenderAI.", "success")
            if not saved["success"]:
                flash("We couldn't save your company details. Please add them on the Profile page.", "error")
            # Redirect to the page the user was trying to access, or dashboard
            next_url = safe_next(session.pop("next_url", None))
            return redirect(next_url or url_for("dashboard"))
        else:
            # On failure, do NOT modify session at all
            flash(result["error"], "error")

    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def login():
    if logged_in():
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "").strip()

        result = login_user(email, password)

        if result["success"]:
            user = result["user"]
            session["user_id"] = user["id"]
            session["user_email"] = user["email"]
            session["user_role"] = user.get("role", "user")
            flash("Welcome back!", "success")
            # Redirect to the page the user was trying to access, or dashboard
            next_url = safe_next(session.pop("next_url", None))
            return redirect(next_url or url_for("dashboard"))
        else:
            flash(result["error"], "error")

    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("landing"))


# ── Forgot / Reset Password ───────────────────────────────────
def public_url():
    """The site's own address. Never taken from the request, which can be forged."""
    return (os.environ.get("APP_BASE_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")


def send_reset_link(email, base_url):
    """Email a reset link to the account holder. The token goes nowhere else."""
    created = create_reset_token(email)
    if not created:
        return
    address, token = created
    if not save_password_reset(address, token)["success"]:
        return
    mailer.send_email(
        address,
        "Reset your TenderAI password",
        "Someone asked to reset the password for this TenderAI account.\n\n"
        "Choose a new password here (the link works once, for one hour):\n"
        f"{base_url}/reset-password/{token}\n\n"
        "If this wasn't you, ignore this email. Your password has not changed.",
    )


@app.route("/forgot-password", methods=["GET", "POST"])
@limiter.limit("5 per minute", methods=["POST"])
@limiter.limit("3 per hour", methods=["POST"],
               key_func=lambda: "reset:" + request.form.get("email", "").strip().lower())
def forgot_password():
    if request.method == "POST":
        email = request.form.get("email", "").strip()
        if not email:
            flash("Please enter your email address.", "error")
        elif not (mailer.is_configured() and public_url()):
            app.logger.warning("Password reset requested, but email is not set up: "
                               "RESEND_API_KEY, MAIL_FROM and APP_BASE_URL are needed.")
            flash(f"Password reset by email isn't available yet. "
                  f"Please write to {SUPPORT_EMAIL} and we'll help.", "error")
        else:
            # In the background, so the reply is the same, and takes the same
            # time, whether or not the account exists.
            threading.Thread(target=send_reset_link, args=(email, public_url()), daemon=True).start()
            flash("If an account exists for that email, we've sent it a reset link. "
                  "It works for one hour.", "success")

    return render_template("forgot_password.html")


@app.route("/reset-password/<token>", methods=["GET", "POST"])
@limiter.limit("10 per minute")
def reset_password(token):
    def page():
        # no_analytics: the page address contains the token
        return render_template("reset_password.html", token=token, no_analytics=True)

    reset_data = get_password_reset(token)
    if not reset_data:
        flash("This reset link is invalid or has expired. Please request a new one.", "error")
        return redirect(url_for("forgot_password"))

    if request.method == "POST":
        password = request.form.get("password", "").strip()
        confirm_password = request.form.get("confirm_password", "").strip()

        problem = password_problem(password, confirm_password)
        if problem:
            flash(problem, "error")
            return page()

        result = update_password(reset_data["email"], password)

        if result["success"]:
            expire_password_resets(reset_data["email"])
            flash("Password updated successfully! Please login with your new password.", "success")
            return redirect(url_for("login"))
        flash("Error updating password. Please try again.", "error")

    return page()


# ================================================================
# PROTECTED PAGES
# ================================================================

@app.route("/dashboard")
def dashboard():
    redir = require_login()
    if redir:
        return redir

    user_id = session["user_id"]
    stats = get_dashboard_stats(user_id)
    profile = get_company_profile(user_id)
    calendly_url = CALENDLY_URL

    # Use company name for greeting instead of email
    company_name = ""
    if profile and profile.get("company_name"):
        company_name = profile["company_name"]

    return render_template("dashboard.html",
                           email=session.get("user_email"),
                           company_name=company_name,
                           profile=profile,
                           calendly_url=calendly_url,
                           **stats)


@app.route("/profile", methods=["GET", "POST"])
def profile():
    redir = require_login()
    if redir:
        return redir

    user_id = session["user_id"]

    if request.method == "POST":
        profile_data = {
            "company_name": request.form.get("company_name", ""),
            "registration_number": request.form.get("registration_number", ""),
            "pan_number": request.form.get("pan_number", ""),
            "gst_available": request.form.get("gst_available") == "yes",
            "msme_available": request.form.get("msme_available") == "yes",
            "iso_available": request.form.get("iso_available") == "yes",
            "gem_seller": request.form.get("gem_seller") == "yes",
            "annual_turnover_lakhs": request.form.get("annual_turnover_lakhs", 0),
            "years_experience": request.form.get("years_experience", 0),
            "employee_count": request.form.get("employee_count", 0),
            "domain": request.form.get("domain", ""),
            "sub_domains": request.form.get("sub_domains", ""),
            "certifications": request.form.get("certifications", ""),
            "locations_served": request.form.get("locations_served", ""),
            "past_government_tender_experience": request.form.get("past_government_tender_experience") == "yes",
            "similar_work_certificates_available": request.form.get("similar_work_certificates_available") == "yes",
            "audited_financials_available": request.form.get("audited_financials_available") == "yes",
            "bank_solvency_available": request.form.get("bank_solvency_available") == "yes",
            "preferred_tender_size": request.form.get("preferred_tender_size", ""),
            "major_past_projects": request.form.get("major_past_projects", ""),
            "oem_authorization": request.form.get("oem_authorization", ""),
            "company_email": request.form.get("company_email", ""),
            "phone": request.form.get("phone", ""),
            "address": request.form.get("address", ""),
        }
        result = save_company_profile(user_id, profile_data)
        if result["success"]:
            flash("Profile updated successfully!", "success")
            # Redirect to ?next= page if provided (e.g. /analyze)
            next_url = safe_next(request.args.get("next") or request.form.get("next"))
            if next_url:
                return redirect(next_url)
        else:
            flash("Error updating profile. Please try again.", "error")

    company = get_company_profile(user_id)
    next_url = safe_next(request.args.get("next", "")) or ""
    return render_template("profile.html", profile=company, next_url=next_url)


# ================================================================
# ANALYZE
# ================================================================
# Nothing is kept in the session between the two steps: the tender is in the
# database, and everything else travels in the questions form. That keeps
# personal data out of the cookie and lets two tabs work side by side.

def read_overrides(form):
    names = [name for name, _ in OVERRIDE_TEXT + OVERRIDE_YES_NO]
    return {name: form.get(name, "").strip()[:200] for name in names if form.get(name, "").strip()}


def apply_overrides(profile, overrides):
    merged = dict(profile)
    for name, column in OVERRIDE_TEXT:
        if name in overrides:
            merged[column] = overrides[name]
    for name, column in OVERRIDE_YES_NO:
        if name in overrides:
            merged[column] = overrides[name] == "yes"
    return merged


def upload_page(profile, error=None):
    if error:
        flash(error, "error")
    return render_template("analyze.html", profile=profile)


def questions_page(profile, tender_id, questions_data, overrides, answers=None):
    return render_template("analyze.html",
                           profile=profile,
                           show_questions=True,
                           tender_id=tender_id,
                           questions_data=questions_data,
                           questions_json=json.dumps(questions_data),
                           overrides=overrides,
                           answers=answers or {})


def analyze_upload(user_id, profile):
    """Step 1: read the tender, store it, ask the clarifying questions."""
    pasted_text = request.form.get("pasted_tender_text", "").replace("\x00", "").strip()
    pdf_file = request.files.get("pdf_file")
    extraction = None
    file_name = ""

    if pdf_file and pdf_file.filename:
        if not allowed_file(pdf_file.filename):
            return upload_page(profile, "Only PDF files are allowed. Please upload a PDF or paste text manually.")

        pdf_file.stream.seek(0, os.SEEK_END)
        if pdf_file.stream.tell() > MAX_FILE_SIZE:
            return upload_page(profile, "This PDF is too large for free analysis (max 10 MB). "
                                        "Please paste relevant tender text instead.")
        pdf_file.stream.seek(0)

        file_name = secure_filename(pdf_file.filename)
        extraction = extract_text_from_pdf(pdf_file.stream)
        if not extraction["success"] and not pasted_text:
            return upload_page(profile, "We could not read this PDF properly (it may be scanned images). "
                                        "Please paste the tender text manually.")

    if extraction and extraction["success"]:
        pages = extraction["pages"]
        tender_text = pages_to_text(pages)
        status, page_count = "ok", extraction["page_count"]
    elif pasted_text:
        pages = pages_from_text(pasted_text)
        tender_text = pasted_text
        status, page_count = "pasted", 0
    else:
        return upload_page(profile, "Please upload a PDF or paste tender text.")

    if len(tender_text.strip()) < 50:
        return upload_page(profile, "Tender text is too short. Please provide more content.")

    saved = save_tender(user_id, {
        "tender_title": request.form.get("tender_title", "").strip(),
        "tender_category": request.form.get("tender_category", "").strip(),
        "tender_value": request.form.get("tender_value", "").strip(),
        "tender_deadline": request.form.get("tender_deadline", "").strip(),
        "tender_source_url": request.form.get("tender_source_url", "").strip(),
        "file_name": file_name,
        "extracted_text": tender_text,
        "pasted_text": pasted_text,
        "final_tender_text": tender_text,
        "text_extraction_status": status,
        "page_count": page_count,
    })
    if not saved.get("tender_id"):
        return upload_page(profile, "We couldn't save your tender. Please try again in a minute.")

    overrides = read_overrides(request.form)
    questions = extract_questions(pages, apply_overrides(profile, overrides))
    if not questions["success"]:
        return upload_page(profile, questions["error"])

    return questions_page(profile, saved["tender_id"], questions["data"], overrides)


def analyze_answers(user_id, profile):
    """Step 2: run the full analysis with the user's answers."""
    tender_id = request.form.get("tender_id", "")
    tender = get_tender(tender_id, user_id) if tender_id else None
    text = (tender or {}).get("final_tender_text") or ""
    if not text:
        return upload_page(profile, "We couldn't find that tender. Please upload it again.")

    if tender.get("text_extraction_status") == "ok":
        pages = pages_from_stored(text)
        page_count = int(tender.get("page_count") or 0)
    else:
        pages, page_count = pages_from_text(text), 0

    try:
        sent = json.loads(request.form.get("questions_json") or "{}")
    except ValueError:
        sent = {}
    sent = sent if isinstance(sent, dict) else {}
    questions_data = {"tender_title": str(sent.get("tender_title") or ""),
                      "questions": normalize_questions(sent.get("questions"))}
    answers = {q["id"]: request.form.get(f"answer_{q['id']}", "").strip()
               for q in questions_data["questions"]}
    answers = {key: value for key, value in answers.items() if value}
    overrides = read_overrides(request.form)

    result = analyze_tender(
        pages, apply_overrides(profile, overrides), answers, questions_data["questions"],
        page_count=page_count,
        unreadable_pages=max(0, min(page_count, MAX_PDF_PAGES) - len(pages)),
        skipped_pages=max(0, page_count - MAX_PDF_PAGES),
    )
    if not result["success"]:
        # Show the questions again, answers filled in, so nothing is lost.
        flash(result["error"], "error")
        return questions_page(profile, tender_id, questions_data, overrides, answers)

    report_data = result["data"]
    summary = report_data["executive_summary"]
    summary["tender_title"] = summary["tender_title"] or tender.get("tender_title") or ""
    saved = save_analysis(user_id, report_data,
                          tender_id=tender["id"],
                          company_profile_id=profile.get("id"))
    if not saved.get("analysis_id"):
        flash("Your report is below, but we couldn't save it to your history. "
              "Please print or copy it now.", "error")

    return render_template("analyze.html",
                           profile=profile,
                           result=report_data,
                           analysis_id=saved.get("analysis_id"),
                           calendly_url=CALENDLY_URL)


@app.route("/analyze", methods=["GET", "POST"])
@limiter.limit("20 per hour", methods=["POST"], key_func=user_or_ip)
def analyze():
    redir = require_login()
    if redir:
        return redir

    user_id = session["user_id"]
    profile = get_company_profile(user_id)

    # Profile must exist and have a domain set — otherwise analysis has
    # no company context.  Use .get() because Supabase returns dicts,
    # not objects (profile.domain would AttributeError).
    if not profile or not profile.get("domain"):
        flash("Please complete your company profile before running an analysis. We need your industry domain at minimum.", "info")
        return redirect(url_for("profile", next="/analyze"))

    if request.method == "POST":
        if request.form.get("step") == "upload":
            return analyze_upload(user_id, profile)
        if request.form.get("step") == "answers":
            return analyze_answers(user_id, profile)

    return render_template("analyze.html", profile=profile)


# ================================================================
# HISTORY
# ================================================================

@app.route("/history")
def history():
    redir = require_login()
    if redir:
        return redir

    records = get_analysis_history(session["user_id"])
    return render_template("history.html", history=records, calendly_url=CALENDLY_URL)


# ================================================================
# REPORT
# ================================================================

@app.route("/report/<analysis_id>")
def report(analysis_id):
    redir = require_login()
    if redir:
        return redir

    user_id = session["user_id"]
    analysis = get_analysis(analysis_id, user_id)

    if not analysis:
        flash("Report not found or you don't have access.", "error")
        return redirect(url_for("history"))

    # Older reports were stored exactly as the AI wrote them.
    report_data = normalize_report(analysis.get("full_report_json"))

    return render_template("report.html",
                           analysis=analysis,
                           report=report_data,
                           analysis_id=analysis_id,
                           calendly_url=CALENDLY_URL)


# ================================================================
# EXPERT REVIEW
# ================================================================

@app.route("/lead/expert-review/<analysis_id>", methods=["POST"])
def expert_review(analysis_id):
    redir = require_login()
    if redir:
        return redir

    user_id = session["user_id"]
    lead_data = {
        "contact_name": request.form.get("contact_name", ""),
        "email": request.form.get("email", ""),
        "phone": request.form.get("phone", ""),
        "notes": request.form.get("notes", "User requested expert review"),
        "account_email": session.get("user_email", ""),
    }
    if not create_lead(user_id, analysis_id, lead_data)["success"]:
        flash(f"We couldn't record your request. Please email {SUPPORT_EMAIL}.", "error")
        return redirect(url_for("report", analysis_id=analysis_id))
    return redirect(CALENDLY_URL)


# ================================================================
# FEEDBACK
# ================================================================

@app.route("/feedback/<analysis_id>", methods=["POST"])
def feedback(analysis_id):
    redir = require_login()
    if redir:
        return redir

    user_id = session["user_id"]
    feedback_data = {
        "rating": request.form.get("rating", type=int),
        "useful": request.form.get("useful", ""),
        "would_pay": request.form.get("would_pay", ""),
        "comments": request.form.get("comments", ""),
    }
    save_feedback(user_id, analysis_id, feedback_data)
    flash("Thank you for your feedback!", "success")
    return redirect(url_for("report", analysis_id=analysis_id))


# ================================================================
# ADMIN
# ================================================================

@app.route("/admin")
def admin_dashboard():
    redir = require_login()
    if redir:
        return redir

    if not is_admin(session["user_id"]):
        flash("Access denied.", "error")
        return redirect(url_for("dashboard"))

    stats = get_admin_stats()
    leads = get_leads()
    return render_template("admin.html", stats=stats, leads=leads)


@app.route("/admin/leads")
def admin_leads():
    redir = require_login()
    if redir:
        return redir

    if not is_admin(session["user_id"]):
        flash("Access denied.", "error")
        return redirect(url_for("dashboard"))

    status_filter = request.args.get("status", "")
    leads = get_leads(status=status_filter) if status_filter else get_leads()
    return render_template("admin_leads.html", leads=leads, current_filter=status_filter)


@app.route("/admin/leads/<lead_id>/update", methods=["POST"])
def admin_update_lead(lead_id):
    redir = require_login()
    if redir:
        return redir

    if not is_admin(session["user_id"]):
        flash("Access denied.", "error")
        return redirect(url_for("dashboard"))

    data = {
        "status": request.form.get("status", ""),
        "notes": request.form.get("notes", ""),
    }
    update_lead(lead_id, data)
    flash("Lead updated.", "success")
    return redirect(url_for("admin_leads"))


# ================================================================
# ERROR HANDLERS (Branded 404 / 500)
# ================================================================

@app.errorhandler(404)
def page_not_found(e):
    return render_template("404.html"), 404


@app.errorhandler(413)
def upload_too_large(e):
    flash("That upload is too large. PDFs can be up to 10 MB.", "error")
    return redirect(url_for("analyze"))


@app.errorhandler(500)
def internal_error(e):
    # Log the actual error so we can debug on Render
    app.logger.error(f"500 Error: {e}", exc_info=True)
    return render_template("500.html"), 500


@app.errorhandler(429)
def rate_limit_exceeded(e):
    return render_template("429.html"), 429


# ================================================================
# UTILITY
# ================================================================

@app.route("/health")
@app.route("/ping")
@limiter.exempt
def health():
    return jsonify({"status": "ok"}), 200


@app.route("/robots.txt")
def robots():
    return send_from_directory(app.root_path, "robots.txt")


@app.route("/sitemap.xml")
def sitemap():
    return send_from_directory(app.root_path, "sitemap.xml", mimetype="application/xml")


# ================================================================
# RUN
# ================================================================

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    # The debugger runs any code typed into it, so it is opt-in only.
    app.run(host="0.0.0.0", port=port, debug=os.environ.get("FLASK_DEBUG") == "1")
