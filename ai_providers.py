"""
AI Provider Abstraction Layer
==============================
Primary:  Groq API
Fallback: Gemini API (optional — only used if GEMINI_API_KEY is set)

Usage:
    from ai_providers import call_ai_json, AIError
    try:
        data = call_ai_json(prompt, max_tokens=4000)
    except AIError as e:
        show_to_user(str(e))
"""

import json
import logging
import math
import os
import re
import time

log = logging.getLogger(__name__)

# ── Provider config ────────────────────────────────────────────
AI_PROVIDER    = os.environ.get("AI_PROVIDER", "groq")
GROQ_API_KEY   = os.environ.get("GROQ_API_KEY", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")

DEFAULT_GROQ_MODEL   = "openai/gpt-oss-120b"
DEFAULT_GEMINI_MODEL = "gemini-3.6-flash"

# Switched off by the provider. An old env var naming one of these would make
# every analysis fail, so it is replaced.
RETIRED_MODELS = {
    "llama-3.3-70b-versatile": DEFAULT_GROQ_MODEL,
    "gemini-2.0-flash": DEFAULT_GEMINI_MODEL,
}


def _model(env_name: str, default: str) -> str:
    name = os.environ.get(env_name) or default
    if name in RETIRED_MODELS:
        log.warning("%s=%s has been retired; using %s", env_name, name, RETIRED_MODELS[name])
        return RETIRED_MODELS[name]
    return name


GROQ_MODEL   = _model("GROQ_MODEL", DEFAULT_GROQ_MODEL)
GEMINI_MODEL = _model("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)

# Your Groq tokens-per-minute limit for GROQ_MODEL (8000 on the free tier).
# Groq rejects any single request whose prompt plus requested output is larger.
# Raise this after upgrading: more of each tender is then analysed.
AI_TOKEN_LIMIT = int(os.environ.get("AI_TOKEN_LIMIT") or 8000)

# Longest we'll hold a web request open waiting for a rate limit to clear.
MAX_RATE_LIMIT_WAIT = 60


class AIError(Exception):
    """An AI call failed. The message is written to be shown to the user."""


class AITooLarge(AIError):
    """The request is over the provider's size limit; a shorter one may work."""


# Tender text is full of numbers, codes and tables, which take far more tokens
# per character than prose, so count by kind of run rather than by length.
_TOKEN_RUNS = re.compile(
    r"(?P<caps>[A-Z]{2,}(?![a-z]))|(?P<word>[A-Za-z]+)|(?P<digits>\d+)"
    r"|(?P<punct>([!-/:-@\[-`{-~])\5*)|(?P<gap>\n+| +(?=\d))|(?P<other>[^\x00-\x7f]+)")
_CHARS_PER_TOKEN = {"caps": 4, "word": 6, "digits": 3, "punct": 4}


def estimate_tokens(text: str) -> int:
    """Token count without a tokenizer dependency, erring on the high side."""
    total = 0.0
    for match in _TOKEN_RUNS.finditer(text):
        kind, length = match.lastgroup, len(match.group())
        if kind == "gap":
            total += 1
        elif kind == "other":  # Hindi and other non-Latin scripts
            total += length / 2
        else:
            total += math.ceil(length / _CHARS_PER_TOKEN[kind])
    return int(total) + 1


# ── Groq ──────────────────────────────────────────────────────
def call_groq(prompt: str, max_tokens: int, json_mode: bool = False) -> str:
    """Call Groq. Returns the text of the reply ("" if Groq rejected it as bad JSON)."""
    if not GROQ_API_KEY:
        raise AIError("The AI service is not configured yet. Please contact support.")

    from groq import APIError, APIStatusError, Groq

    client = Groq(api_key=GROQ_API_KEY, timeout=60, max_retries=0)
    params = {
        "model": GROQ_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_completion_tokens": max_tokens,
    }
    if json_mode:
        params["response_format"] = {"type": "json_object"}
    if GROQ_MODEL.startswith("openai/gpt-oss"):
        # Reasoning uses the same output budget as the answer: keep it short.
        params.update(reasoning_effort="low", include_reasoning=False)

    for attempt in (1, 2):
        try:
            response = client.chat.completions.create(**params)
            break
        except APIStatusError as e:
            log.error("Groq error %s: %s", e.status_code, e)
            if e.status_code == 429:
                wait = _retry_after(e)
                if attempt == 1 and wait is not None and wait <= MAX_RATE_LIMIT_WAIT:
                    time.sleep(wait)
                    continue
                raise AIError("The AI service has hit its usage limit. Please wait a few minutes and try again.")
            if e.status_code == 413:
                raise AITooLarge("This tender is too large for the current AI plan. "
                                 "Try pasting only the eligibility and financial sections.")
            if "json_validate_failed" in str(e):
                return ""
            raise AIError("The AI service rejected the request. Please try again later or contact support.")
        except APIError as e:
            log.error("Groq connection error: %s", e)
            raise AIError("Couldn't reach the AI service. Please try again in a minute.")

    choice = response.choices[0]
    if choice.finish_reason == "length":
        raise AIError("The AI ran out of space before finishing. Please try again.")
    return (choice.message.content or "").strip()


def _retry_after(error):
    try:
        return max(0.0, float(error.response.headers.get("retry-after")))
    except (AttributeError, TypeError, ValueError):
        return None


# ── Gemini ─────────────────────────────────────────────────────
def call_gemini(prompt: str, max_tokens: int, json_mode: bool = False) -> str:
    """Call Gemini. Only used if GEMINI_API_KEY is set."""
    if not GEMINI_API_KEY:
        raise AIError("The AI service is not configured yet. Please contact support.")

    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=GEMINI_API_KEY,
                              http_options=types.HttpOptions(timeout=90_000))
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                # Gemini's thinking also counts against this limit.
                max_output_tokens=max(max_tokens * 2, 8192),
                response_mime_type="application/json" if json_mode else None,
            ),
        )
        text = response.text
    except Exception as e:
        log.error("Gemini error: %s", e)
        raise AIError("The backup AI service had a problem. Please try again in a few minutes.")

    if not text:
        raise AIError("The backup AI service returned nothing. Please try again.")
    return text.strip()


# ── Main entry point ──────────────────────────────────────────
def call_ai(prompt: str, max_tokens: int = 4000, json_mode: bool = False) -> str:
    """
    Call the preferred provider (AI_PROVIDER), falling back to the other one if
    it is configured. Raises AIError with the preferred provider's message.
    """
    providers = [("Groq", GROQ_API_KEY, call_groq), ("Gemini", GEMINI_API_KEY, call_gemini)]
    if AI_PROVIDER == "gemini":
        providers.reverse()
    configured = [(name, fn) for name, key, fn in providers if key]
    if not configured:
        raise AIError("The AI service is not configured yet. Please contact support.")

    first_error = None
    for name, fn in configured:
        try:
            return fn(prompt, max_tokens, json_mode)
        except AIError as e:
            log.warning("%s failed: %s", name, e)
            first_error = first_error or e
    raise first_error


# ── JSON-specific call with one retry ─────────────────────────
def parse_json_object(raw: str):
    """The JSON object in a reply, ignoring code fences or chatter around it."""
    start = raw.find("{")
    if start == -1:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(raw, start)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def call_ai_json(prompt: str, max_tokens: int = 4000) -> dict:
    """Call AI and parse the reply as a JSON object, retrying once."""
    data = parse_json_object(call_ai(prompt, max_tokens, json_mode=True))
    if data is None:
        log.warning("AI reply was not valid JSON, retrying")
        data = parse_json_object(call_ai(
            prompt + "\n\nIMPORTANT: Return ONLY one valid JSON object. No other text.",
            max_tokens,
        ))
    if data is None:
        raise AIError("The AI returned an unreadable answer. Please try again.")
    return data
