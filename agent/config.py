# config.py

import os
from pathlib import Path


def _load_dotenv(path):
    """
    Minimal, dependency-free .env loader: KEY=value per line, tolerant of
    surrounding whitespace around '=', blank lines, and '#' comments.
    Never overwrites a variable already set in the real environment.
    """
    if not path.exists():
        return

    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()

        if not line or line.startswith("#") or "=" not in line:
            continue

        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


PROJECT_ROOT = Path.cwd()

INVENTORY_DB = PROJECT_ROOT / "inventory.db"

_load_dotenv(PROJECT_ROOT / ".env")

# Shared-secret auth for agent_server.py. Unlike ~/ai-agent's server
# (only ever reachable through an adb-reverse tunnel to one specific,
# physically-connected phone -- private by construction), this one is
# meant to sit behind a public EC2/ECS endpoint, reachable by anyone who
# finds the URL. There is no separate per-user login here -- one shared
# token for the one shop owner -- but agent_server.py refuses to even
# start without one set, so "forgot to configure auth" can't silently
# mean "wide open on the internet." See agent_server.py's check.
AGENT_API_TOKEN = os.environ.get("AGENT_API_TOKEN", "")

# "Sign in with Google" for the web UI, layered on top of the token above
# (which keeps working for scripts, curl and local dev). All three must be
# set for it to turn on -- an allowlist is mandatory, never "any Google
# account", since a public sign-in button with no allowlist would let
# anyone on the internet in. Fails closed: a missing piece disables Google
# sign-in rather than weakening it.
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
ALLOWED_GOOGLE_EMAILS = {
    email.strip().lower()
    for email in os.environ.get("ALLOWED_GOOGLE_EMAILS", "").split(",")
    if email.strip()
}
# Signs the session cookie. Generate with:
#   python3 -c "import secrets; print(secrets.token_urlsafe(48))"
SESSION_SECRET = os.environ.get("SESSION_SECRET", "")
SESSION_TTL_SECONDS = int(os.environ.get("SESSION_TTL_DAYS", "30")) * 24 * 3600
GOOGLE_AUTH_ENABLED = bool(
    GOOGLE_CLIENT_ID and ALLOWED_GOOGLE_EMAILS and SESSION_SECRET
)


def _flag(raw):
    return (raw or "").strip().lower() in ("1", "true", "yes", "on")


# Demo mode: no sign-in, one shared sample shop with made-up stock, so anyone
# can open the app and try it. On by default when no way to sign in is
# configured (no AGENT_API_TOKEN and no Google sign-in) -- that is how the app
# starts from a fresh clone or `docker compose up` with no .env. Set
# DEMO_MODE=0 to refuse to start instead, as a real deployment should.
# Never put real shop data on a demo-mode server: everyone who opens it can
# read and change it.
_demo_raw = os.environ.get("DEMO_MODE", "").strip()
DEMO_MODE = _flag(_demo_raw) if _demo_raw else not (AGENT_API_TOKEN or GOOGLE_AUTH_ENABLED)


def parse_email_set(raw):
    return {email.strip().lower() for email in (raw or "").split(",") if email.strip()}


def admin_emails(raw, allowed):
    """
    Who may open the admin dashboard: the emails in ADMIN_GOOGLE_EMAILS
    that are ALSO on the sign-in allowlist. An admin who can't sign in
    can't be an admin, so an address listed only as admin is dropped
    rather than trusted. Empty/unset means nobody is an admin (fails
    closed), and the shared bearer token is never an admin either --
    it is one secret held by a phone and scripts, not a person.
    """
    return parse_email_set(raw) & set(allowed)


ADMIN_GOOGLE_EMAILS = admin_emails(
    os.environ.get("ADMIN_GOOGLE_EMAILS", ""), ALLOWED_GOOGLE_EMAILS
)
ADMIN_ENABLED = GOOGLE_AUTH_ENABLED and bool(ADMIN_GOOGLE_EMAILS)

# Several businesses can share this app (see agent/business.py). The shop
# that existed before that is business number 1: everyone on
# ALLOWED_GOOGLE_EMAILS belongs to it (the people in ADMIN_GOOGLE_EMAILS as its
# admins), and so does the shared bearer token. Operators of every other
# business are managed inside the app by that business's admin.
LEGACY_BUSINESS_ID = 1

# Name shown on bills until the shop's admin fills in the business details.
SHOP_BUSINESS_NAME = os.environ.get("SHOP_BUSINESS_NAME", "").strip() or (
    "Demo Auto Spares" if DEMO_MODE else "My Shop"
)

# Registration of NEW businesses. Off by default (fails closed: only the
# server's allowlist and operators a business admin has added can sign in).
# When on, any verified Google account may sign in and submit the
# registration form, but the business stays "pending", with no access to
# any inventory, until a system admin approves it in /admin.
ALLOW_BUSINESS_REGISTRATION = os.environ.get(
    "ALLOW_BUSINESS_REGISTRATION", ""
).strip().lower() in ("1", "true", "yes", "on")

# A "session" is a run of one user's activity with no gap longer than
# this. The signed cookie itself lives for SESSION_TTL_DAYS, far too long
# to mean "one sitting", so sessions are tracked server-side (see
# agent/sessions.py).
SESSION_IDLE_SECONDS = int(os.environ.get("SESSION_IDLE_MINUTES", "30")) * 60

# Timezone the dashboard buckets days and hours in (the shop's, not UTC).
ADMIN_TIMEZONE = os.environ.get("ADMIN_TIMEZONE", "Asia/Kolkata")

# ---------------------------------------------------------------------------
# LLM provider selection -- same provider-agnostic setup as ~/ai-agent's
# llm_client.py: every provider here exposes an OpenAI-compatible
# /chat/completions endpoint, so switching is just picking a different
# base_url/api_key/model triple, never a code change. Set LLM_PROVIDER in
# .env to one of the keys below; override the model with LLM_MODEL.
# ---------------------------------------------------------------------------

LLM_PROVIDERS = {
    "ollama": {
        "base_url": os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1"),
        "api_key": os.environ.get("OLLAMA_API_KEY", "ollama"),
        "default_model": "qwen2.5:1.5b",
    },
    "deepseek": {
        "base_url": os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        "api_key": os.environ.get("DEEPSEEK_API", ""),
        "default_model": "deepseek-chat",
    },
    "openrouter": {
        "base_url": os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
        "api_key": os.environ.get("OPENROUTER_API", ""),
        "default_model": "openai/gpt-4o-mini",
    },
    "agentrouter": {
        "base_url": os.environ.get("AGENTROUTER_BASE_URL", "https://agentrouter.org/v1"),
        "api_key": os.environ.get("AGENTROUTER_API", ""),
        "default_model": "openai/gpt-4o-mini",
    },
    # Google's own OpenAI-compatibility endpoint -- same /chat/completions
    # shape as every other provider here, so no new SDK dependency (the
    # `google-genai` package the quickstart sample uses is a separate,
    # native client this codebase deliberately doesn't need).
    "gemini": {
        "base_url": os.environ.get(
            "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai"
        ),
        "api_key": os.environ.get("GEMINI_API_KEY", ""),
        "default_model": "gemini-flash-lite-latest",
    },
}

def _pick_provider():
    """LLM_PROVIDER if set; otherwise the first provider that has a key, so
    setting just GEMINI_API_KEY (free tier) is enough."""
    chosen = os.environ.get("LLM_PROVIDER", "").strip()

    if chosen:
        return chosen

    for name in ("gemini", "openrouter", "deepseek", "agentrouter"):
        if LLM_PROVIDERS[name]["api_key"]:
            return name

    return "gemini"


LLM_PROVIDER = _pick_provider()

if LLM_PROVIDER not in LLM_PROVIDERS:
    raise ValueError(
        f"Unknown LLM_PROVIDER {LLM_PROVIDER!r} in .env -- expected one of "
        f"{sorted(LLM_PROVIDERS)}"
    )

_active_provider = LLM_PROVIDERS[LLM_PROVIDER]

LLM_BASE_URL = _active_provider["base_url"]
LLM_API_KEY = _active_provider["api_key"]

# .env.example's placeholder copied as-is is the same as no key.
if LLM_API_KEY.startswith("your-"):
    LLM_API_KEY = ""

# Without a key the chat still works for everyday sentences ("2 bolt bik
# gaye", "do darjan oil filter aaye", "BOLT 12MM kitna hai"): see
# agent/offline.py. The AI handles everything else once a key is set.
LLM_ENABLED = bool(LLM_API_KEY)

# An empty LLM_MODEL (docker-compose passes one when it is unset) means the
# provider's default, not an empty model name.
DEFAULT_MODEL = os.environ.get("LLM_MODEL", "").strip() or _active_provider["default_model"]

DEFAULT_MAX_ITERATIONS = 10

# ---------------------------------------------------------------------------
# Voice safety nets
# ---------------------------------------------------------------------------

# "300 bolt? Sahi hai?": a spoken sale or restock is only recorded after the
# owner confirms it when it is at least LARGE_QUANTITY_MIN AND at least
# LARGE_QUANTITY_FACTOR times the item's usual size -- or, for an item with
# no history yet, at least LARGE_QUANTITY_NO_HISTORY.
LARGE_QUANTITY_FACTOR = float(os.environ.get("LARGE_QUANTITY_FACTOR", "10"))
LARGE_QUANTITY_MIN = float(os.environ.get("LARGE_QUANTITY_MIN", "20"))
LARGE_QUANTITY_NO_HISTORY = float(os.environ.get("LARGE_QUANTITY_NO_HISTORY", "100"))

# How long after a sale/restock/correction the Undo button still works.
UNDO_WINDOW_SECONDS = int(os.environ.get("UNDO_WINDOW_MINUTES", "15")) * 60

# ---------------------------------------------------------------------------
# Speech-to-text through the Wispr Flow API (see agent/speech.py). Off unless
# WISPR_API_KEY is set; then the page records audio and the server sends it
# to Wispr. Without it the page uses the browser's own speech recognition.
# Spoken replies always use the browser's voice: Wispr has no text-to-speech.
# ---------------------------------------------------------------------------

WISPR_API_KEY = os.environ.get("WISPR_API_KEY", "").strip()

# .env.example's placeholder copied as-is is the same as no key.
if WISPR_API_KEY.startswith("your-"):
    WISPR_API_KEY = ""
WISPR_API_URL = os.environ.get(
    "WISPR_API_URL", "https://platform-api.wisprflow.ai/api/v1/dash/api"
).strip()
# ISO 639-1 codes. Two or more lets Wispr pick per recording (Hinglish);
# exactly one forces that language.
WISPR_LANGUAGES = [
    code.strip() for code in os.environ.get("WISPR_LANGUAGES", "hi,en").split(",") if code.strip()
]
WISPR_TIMEOUT_SECONDS = float(os.environ.get("WISPR_TIMEOUT_SECONDS", "20"))
