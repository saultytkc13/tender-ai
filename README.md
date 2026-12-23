# TenderAI

A Flask app that reads an Indian tender (PDF or pasted text), compares it with a
company profile and produces a bid / no-bid report with quotes checked against
the document.

## Run it locally

Needs Python 3.10 or newer and a Supabase project.

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then fill it in
python app.py                 # http://localhost:5000
```

Create the database tables by running `schema.sql` in the Supabase SQL editor.
Existing data is kept. Columns missing from tables made by an earlier version are
added (with turnover and experience copied across), and row-level security is
switched on for all eight tables. The app is unaffected because it uses the
service-role key; anything else that reads them with the anon key would lose access.

Make someone an admin with `update users set role = 'admin' where email = '...';`.

## Deploy (Render)

* Build: `pip install -r requirements.txt`
* Start: the `Procfile` command, `gunicorn app:app --bind 0.0.0.0:$PORT`.
  `gunicorn.conf.py` adds threads and a longer timeout either way.
* Environment: see `.env.example`. Set `APP_ENV=production` and
  `FLASK_SECRET_KEY`.

**Password reset** needs `RESEND_API_KEY` and `MAIL_FROM` ([Resend](https://resend.com),
with a verified sending domain) and the `password_resets` table. Until then the
page asks people to email support.

## Limits worth knowing

* The Groq free tier allows 8,000 tokens per request and per minute. Long
  tenders are cut down to their opening lines and the parts about eligibility,
  money, documents and dates, and the report says how much was read. The second
  step of an analysis can wait up to a minute for the limit to reset.
* Scanned (image-only) pages are not read. There is no OCR.
* Rate limits are kept in memory, so they reset on restart and are per worker.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

No network or database is needed.

## Layout

| File | What it does |
| --- | --- |
| `app.py` | Routes |
| `analyzer.py` | PDF text, excerpting, prompts, citation checks, scores |
| `ai_providers.py` | Groq, with Gemini as an optional fallback |
| `auth.py`, `db.py` | Supabase: accounts and data |
| `mailer.py` | Password reset email |
| `schema.sql` | Database tables |
