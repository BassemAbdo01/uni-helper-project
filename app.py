import os
import re
import html as html_module
import urllib.request
import urllib.error
import urllib.parse
import json
import hashlib
import hmac
import secrets
import io
import time
import threading
import smtplib
from email.message import EmailMessage
import zipfile
import base64
from datetime import datetime, timedelta, date, timezone
from zoneinfo import ZoneInfo
import calendar as calendar_module
from functools import wraps
from uuid import uuid4
from pathlib import Path

from flask import Flask, render_template, request, redirect, url_for, jsonify, Response, send_file, session, abort, g
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text, or_, func
from flask_login import (
    LoginManager,
    UserMixin,
    login_user,
    logout_user,
    current_user,
    login_required,
)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
# pypdf, python-pptx and python-docx are imported where they are USED, not here.
# Measured with -X importtime: they cost ~0.5s of the 2.7s it takes to import
# this module, and Render gives the web service half a vCPU, so that is several
# seconds of every worker boot. They are needed by one function -- pulling text
# out of an uploaded lecture -- and by no request that does not upload a file.
from ics import Calendar

try:
    from PIL import Image, ImageOps, ImageEnhance, ImageFilter
    import pytesseract
except Exception:  # OCR remains optional; PDF/DOCX parsing still works.
    Image = ImageOps = ImageEnhance = ImageFilter = pytesseract = None

# Error reporting is opt-in: without SENTRY_DSN this is inert, so the app runs
# unchanged for anyone who has not set one up. Until something like this is
# configured, a crash in production is only discovered by a student hitting it
# and telling you.
_sentry_dsn = os.environ.get("SENTRY_DSN", "").strip()
if _sentry_dsn:
    try:
        import sentry_sdk
        from sentry_sdk.integrations.flask import FlaskIntegration

        sentry_sdk.init(
            dsn=_sentry_dsn,
            integrations=[FlaskIntegration()],
            traces_sample_rate=float(os.environ.get("SENTRY_TRACES_SAMPLE_RATE", "0.0")),
            # Grades, marks and outline text are the student's private record and
            # have no place in an error report.
            send_default_pii=False,
            environment=os.environ.get("SENTRY_ENVIRONMENT", "production"),
        )
    except Exception:  # never let monitoring take the site down
        pass

app = Flask(__name__)

database_url = os.environ.get("DATABASE_URL")

# DATABASE_URL is the most reliable signal that this is the deployed service
# rather than someone's laptop: Render sets it, local development deliberately
# leaves it unset so the app falls back to throwaway SQLite.
IS_PRODUCTION = bool(database_url)

_secret_key = os.environ.get("SECRET_KEY", "").strip()
if not _secret_key:
    if IS_PRODUCTION:
        # Falling back to a shared constant here would sign every session cookie
        # with a string that is public in the repository, so anyone could forge a
        # session for any user id. Refusing to boot is far safer than serving a
        # site whose logins can be minted by a stranger.
        raise RuntimeError(
            "SECRET_KEY is not set. Set it in the service environment before "
            "starting: python -c \"import secrets; print(secrets.token_urlsafe(48))\""
        )
    _secret_key = "dev-secret-key-change-later"
app.config["SECRET_KEY"] = _secret_key

# Session hardening. HTTPONLY already defaults on; the rest never were.
app.config["SESSION_COOKIE_SECURE"] = IS_PRODUCTION  # HTTPS-only in production
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"  # states the CSRF defence we relied on browsers to guess
# Stay signed in for a month. This said 14 days and delivered a browser-session
# cookie: PERMANENT_SESSION_LIFETIME applies only to a session marked permanent,
# and `login_user(user)` was called with no `remember`, so Flask-Login never set
# a remember cookie at all. Reported as being logged out at least once a day --
# which, for an app a student opens to check what is due tonight, is enough to
# stop them opening it.
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
app.config["REMEMBER_COOKIE_DURATION"] = timedelta(days=30)
app.config["REMEMBER_COOKIE_REFRESH_EACH_REQUEST"] = True
app.config["REMEMBER_COOKIE_SECURE"] = IS_PRODUCTION
app.config["REMEMBER_COOKIE_HTTPONLY"] = True
app.config["REMEMBER_COOKIE_SAMESITE"] = "Lax"

if database_url and database_url.startswith("postgres://"):
    database_url = database_url.replace("postgres://", "postgresql://", 1)

# NAME THE DRIVER. A bare postgresql:// lets SQLAlchemy pick its default DBAPI,
# and that default is not a constant: a Render rebuild installed a newer
# SQLAlchemy whose default became psycopg (v3) instead of psycopg2, and every
# worker died at import with `ModuleNotFoundError: No module named 'psycopg'`
# -- on a deploy whose diff could not have touched it. requirements.txt pinned
# nothing, so the build that broke differed from the build that worked only by
# the day it ran. Pinning fixes that; saying which driver we mean makes it
# impossible for the same class of change to reach us again.
if database_url and database_url.startswith("postgresql://"):
    database_url = database_url.replace("postgresql://", "postgresql+psycopg2://", 1)

app.config["SQLALCHEMY_DATABASE_URI"] = database_url or "sqlite:///uni_helper.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
    "pool_pre_ping": True,
    "pool_recycle": 280,
}
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024  # up to 8 outline screenshots/pages

# OCR reads text no better above roughly 2600px on the long edge, and every pixel
# past that is memory this instance does not have. Below 1100px it starts losing
# small print, so images are scaled toward the band from whichever side they are on.
# A guard against an account with an implausible number of enrolments, not a
# page size: a student's courses should all be on their dashboard. Raised once
# the import stopped collapsing offerings of the same code into one row -- a
# four-year degree is comfortably past sixty enrolments, and the page groups by
# term, so the only thing a low cap bought was courses vanishing in silence.
DASHBOARD_COURSE_LIMIT = int(os.environ.get("DASHBOARD_COURSE_LIMIT", "400"))
# How many queue cards reach the DOM. Five are visible; the rest are one click
# away. Was a bare 12, which meant a student with eleven things due tomorrow
# could not see past the fifth without ticking things off.
TASK_PREVIEW_MAX = int(os.environ.get("TASK_PREVIEW_MAX", "200"))

# The most enrolments one sync will store. Same reasoning: a bound on a
# pathological payload, not an opinion about how many courses a student may
# have. Anything past it is REPORTED rather than dropped quietly -- see the
# `truncated` key on the import result.
COURSE_IMPORT_MAX = int(os.environ.get("COURSE_IMPORT_MAX", "400"))
# Items per content payload. It was a bare `[:1200]` in three places with
# nothing counting what fell off; the import result now says `truncated`.
CONTENT_IMPORT_MAX = int(os.environ.get("CONTENT_IMPORT_MAX", "1200"))
# A payload carrying less than this share of what a course already holds is
# refused its `replace_courses` delete. See the S1 comment in _import_content:
# the extension's "complete" is its own opinion, and a scrape that returns 3 of
# 40 topics with a 200 looks exactly like a complete one.
REPLACE_FLOOR = float(os.environ.get("SYNC_REPLACE_FLOOR", "0.5"))
ACADEMIC_UPDATE_KEEP_DAYS = int(os.environ.get("ACADEMIC_UPDATE_KEEP_DAYS", "45"))

# Render sets RENDER_GIT_COMMIT on every deploy. Reported by /healthz so "did it
# ship?" has an answer that does not depend on spotting a changed word somewhere.
BUILD_REVISION = (os.environ.get("RENDER_GIT_COMMIT", "").strip() or "dev")[:12]

OCR_MAX_EDGE = int(os.environ.get("OCR_MAX_EDGE", "2600"))
OCR_MIN_EDGE = int(os.environ.get("OCR_MIN_EDGE", "1800"))

db = SQLAlchemy(app)


def _rate_limit_identity():
    """Limit signed-in users by account, everyone else by address.

    Keying the AI routes on the account is the point: the expensive endpoints
    all sit behind @login_required, and one authenticated student rotating
    addresses should still not be able to spend the whole Gemini quota that
    every other student's outline analysis depends on.
    """
    try:
        if current_user.is_authenticated:
            return f"user:{current_user.id}"
    except Exception:
        pass
    # The extension authenticates with a bearer token and no session, so
    # `current_user` is anonymous on every route it calls and the limit would
    # fall back to the address. A university NATs its campus behind a handful
    # of addresses, so one student analysing outlines would spend the budget
    # for everyone on their network -- which is the opposite of what keying on
    # the account is for.
    #
    # The token already identifies the account uniquely, so it is hashed and
    # used directly. No database lookup: this runs on every rate-limited
    # request, and resolving the token to a user id here would add a query to
    # all of them to learn something the token already says. Hashed because
    # the key can reach a storage backend and a log, and the raw token is a
    # full-account sync credential.
    try:
        token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if token:
            return "ext:" + hashlib.sha256(token.encode("utf-8")).hexdigest()[:32]
    except Exception:                                          # noqa: BLE001
        pass
    return get_remote_address()


# With no shared store, counters live in each gunicorn worker's memory, so a
# limit of N is really N per worker and resets on restart. That still turns
# "unbounded" into "bounded", but the numbers mean what they say only when the
# workers share a store. Point REDIS_URL at a Redis / Render Key Value instance
# and the configured limits become exact, with no code change.
RATE_LIMIT_STORAGE = (
    os.environ.get("RATE_LIMIT_STORAGE_URI", "").strip()
    or os.environ.get("REDIS_URL", "").strip()
    or "memory://"
)

limiter = Limiter(
    key_func=_rate_limit_identity,
    app=app,
    storage_uri=RATE_LIMIT_STORAGE,
    strategy="fixed-window",
    headers_enabled=True,
    # A ceiling on every route, which the tighter per-route limits override.
    # Thirty-four API endpoints had none; decorating them by hand would have
    # left the thirty-fifth uncovered the day someone added it.
    default_limits=["600 per hour", "60 per minute"],
    # The .ics feed is polled by Google on its own schedule and carries its own
    # limit; page loads should not be counted against an API budget.
    default_limits_exempt_when=lambda: request.endpoint in {"static", "healthz"},
)

# Gemini work is the scarce resource: an outline analysis is a three-stage
# pipeline, so a handful of these is worth many ordinary requests.
#
# It was "40 per day; 12 per hour", which is plenty for a student using a
# feature that works and nowhere near enough for one troubleshooting a feature
# that does not. Reported from the calendar after a schedule import kept coming
# back empty: twelve attempts is about fifteen minutes of trying different
# wordings, and the reward for persevering was being locked out of the feature.
# Environment-tunable so the ceiling can move without a deploy.
AI_LIMIT = os.environ.get("AI_LIMIT", "150 per day; 40 per hour")


def ai_limit(view):
    """The AI allowance.

    Every call counts, including the ones that end in an error. Not charging
    for failures was tried and backed out: a vision call that reads an image and
    then answers 422 "nothing dated in that picture" has ALREADY spent the
    Gemini quota this limit exists to protect, so exempting it puts a hole in
    the guarantee rather than a kindness in the budget. Two existing tests
    caught it by hammering a route with failing requests and never being
    stopped. The reported lock-out was the ceiling being too low, which is
    fixed above, and not what it counted.
    """
    return limiter.limit(AI_LIMIT)(view)


# ============================
# Cross-site request forgery
# ============================
# `SESSION_COOKIE_SAMESITE = "Lax"` was the whole defence, and it is a browser
# default we were relying on rather than a check we were making. Lax is real
# protection and it is not sufficient on its own:
#
# - it stops a cross-site POST and does NOT stop a cross-site top-level GET,
#   so every state-changing GET was forgeable by a link or an <img> tag. That
#   is why `/logout` and `/sync` are POST-only now.
# - a browser that does not implement it, or a student on one that defaults
#   SameSite to None, has no defence at all. The app cannot know which.
# - it is same-SITE, not same-ORIGIN: anything served from a sibling host of
#   our own registrable domain is "same site" to it.
#
# So the token is the check we make ourselves. One per session, compared with
# `hmac.compare_digest`, required on every method that can change something.

_CSRF_SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}
_CSRF_SESSION_KEY = "_csrf"


def _rotate_csrf_token():
    """Called either side of a sign-in or sign-out.

    Flask-Login does not clear the session on login, so the token minted for
    an anonymous visitor would otherwise carry on being the token for the
    account they just signed into. That is session fixation's smaller cousin:
    anyone who could plant a session cookie would know the victim's CSRF token.
    Dropping it costs nothing -- the very next page render mints another.
    """
    session.pop(_CSRF_SESSION_KEY, None)


def csrf_exempt(view):
    """A route that is NOT authenticated by the session cookie.

    CSRF is an attack on the cookie: a page on another origin makes the
    browser attach it to a request the student never asked for. A route
    authenticated by a bearer token in a header is immune for nothing -- the
    attacker's page cannot read the token and the browser will not send it --
    and the extension has no page of ours to read a CSRF token from, so
    demanding one would simply break every sync.

    Exempting a route is therefore a claim about how it authenticates, not a
    convenience. `test_csrf.py` reads this file and fails if a route carrying
    this decorator does not authenticate by token, or if a cookie-authenticated
    route is on the list.
    """
    view._nexora_csrf_exempt = True
    return view


def _csrf_token():
    """The session's token, minted on first sight.

    Read by the context processor, so any rendered page has one -- including
    /login and /signup, which is what makes login CSRF (an attacker signing a
    student into an account the attacker controls) fail too.
    """
    token = session.get(_CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[_CSRF_SESSION_KEY] = token
    return token


# Off for the test suite, which posts to hundreds of routes with no browser in
# front of it -- the same reason conftest.py has to undo SESSION_COOKIE_SECURE.
# `tests/test_csrf.py` turns it back ON for its own module, so the protection
# itself is tested rather than merely switched off; a switch nobody tests is a
# switch that does not work the day it matters.
app.config["NEXORA_CSRF_ENABLED"] = True


@app.before_request
def _check_csrf_token():
    if not app.config.get("NEXORA_CSRF_ENABLED", True):
        return None
    if request.method in _CSRF_SAFE_METHODS:
        return None
    view = app.view_functions.get(request.endpoint)
    if view is not None and getattr(view, "_nexora_csrf_exempt", False):
        return None

    # The header is how every fetch in the app sends it (static/nexora-csrf.js);
    # the form field is for the nine ordinary HTML forms, which have to keep
    # working with no JavaScript at all.
    sent = (request.headers.get("X-CSRF-Token")
            or request.form.get("csrf_token") or "")
    held = session.get(_CSRF_SESSION_KEY) or ""
    if held and sent and hmac.compare_digest(str(sent), str(held)):
        return None

    # A forged request and an expired session are indistinguishable from here --
    # both arrive without a token that matches -- so the answer has to be the
    # same for both, and the message has to be useful to the student who is not
    # being attacked, which is almost all of them. "Reload the page" is the
    # whole fix on their side.
    app.logger.warning("CSRF check failed on %s %s (endpoint %s)",
                       request.method, request.path, request.endpoint)
    message = ("This page has been open long enough that Nexora could not "
               "confirm the request came from you. Reload the page and try "
               "again -- nothing was changed.")
    wants_json = (request.path.startswith("/api/")
                  or request.accept_mimetypes.best == "application/json"
                  or request.is_json)
    if wants_json:
        return jsonify({"error": message, "code": "csrf"}), 400
    return render_template("error.html", code="400",
                           title="Please reload the page",
                           message=message), 400


# ============================
# Access: a free month, then paid
# ============================
# Every number here is an environment variable because the pricing is not
# settled. Nothing in the code assumes an amount or a currency; the gate only
# ever asks _entitlement whether this account is active today.
TRIAL_DAYS = int(os.environ.get("TRIAL_DAYS", "30"))
REFERRAL_MONTH_DAYS = int(os.environ.get("REFERRAL_MONTH_DAYS", "30"))
REFERRAL_MONTHS_MAX = int(os.environ.get("REFERRAL_MONTHS_MAX", "6"))
# Existing accounts at the moment this shipped are not shown a paywall for
# something they have been using for free; they are granted a year.
GRANDFATHER_DAYS = int(os.environ.get("GRANDFATHER_DAYS", "365"))
# Set once there is something to charge. Until then the gate still works and
# the expiry copy simply says pricing is coming.
PRICE_LABEL = os.environ.get("PRICE_LABEL", "").strip()

# **Nexora is free for everyone while it is unlaunched, and this is the switch.**
# A tester's free month ran out and he was shown a paywall for a product that
# has never been sold -- the trial clock started at signup and kept running
# through a private beta, so the people finding the bugs were the first to be
# locked out of the AI features and syncing.
#
# OFF by default on purpose. Turning billing on is a decision with a price
# attached, so it has to be made deliberately (`BILLING_ENABLED=1` on Render)
# rather than arriving because a date passed. Nothing else changes: trials are
# still started, referrals still credited, expiries still stored, so flipping
# it on later picks up exactly where this left off.
BILLING_ENABLED = os.environ.get("BILLING_ENABLED", "0").strip().lower() in (
    "1", "true", "yes", "on")

# A ROLLBACK SWITCH, not a feature. There is no staging environment and no CI,
# so the grade engine's rewrite ships with a way to put the old arithmetic
# back without a deploy: set GRADE_RULES=legacy on Render.
#
# Everything it restores is a measured defect -- an unwritten final counted as
# a real zero (42.75% reported to a student on 91.7%), parts added to their own
# total, points summed where percentages belong, a drop applied before the
# instances were in, a Pre-Lab Quiz answering a lab requirement, and a missing
# threshold read as zero and reported SATISFIED. So `legacy` is never the right
# answer for long. It exists so that a surprise on live data costs an
# environment variable rather than a revert, and `scripts/shadow_grades.py`
# reports what the two disagree about BEFORE anyone has to choose.
GRADE_RULES_LEGACY = os.environ.get("GRADE_RULES", "").strip().lower() == "legacy"

# The public outline reader: the one endpoint strangers can spend money on.
# One Gemini call each, roughly a cent, so the ceiling is what keeps the bill
# predictable. Raise it when there is revenue behind it.
# How many structurally different outlines evals/outline_corpus.py covers. The
# landing page quotes it as proof, so it lives beside the other public-facing
# numbers rather than being typed into the template and left to rot.
# The public Chrome Web Store listing, live since 2026-10-07. It is the default
# rather than something to remember to set, because an unset env var here means
# every student is told to unzip a folder and load it unpacked -- six steps a
# first-time user will not finish. Still overridable, for a fork or a relisting.
EXTENSION_URL = (os.environ.get("EXTENSION_URL", "").strip()
                 or "https://chromewebstore.google.com/detail/nexora-sync/hoildppeiocamckogdoljglekifhcpkb")
# The packaged extension, served from the site itself. Until the Chrome Web
# Store listing exists there is NO way to get it -- the connect page could
# only tell students to search a store that has nothing on it, which is a
# first-run instruction that cannot be followed. The store link still wins
# when EXTENSION_URL is set, because one click beats unzipping.
EXTENSION_ZIP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "store", "nexora-sync.zip")
EXTENSION_ZIP_AVAILABLE = os.path.exists(EXTENSION_ZIP)

# Used only until a student's browser reports their own zone. UTC is the honest
# default: it is what every date meant before User.timezone existed.
DEFAULT_TIMEZONE = os.environ.get("DEFAULT_TIMEZONE", "UTC").strip() or "UTC"

# A shortlist for the Settings picker, not a limit: the page adds whatever the
# browser reports if it is not here, and /api/timezone accepts any IANA name
# zoneinfo can resolve. Ordered west to east across the places students are.
COMMON_TIMEZONES = [
    "America/Vancouver", "America/Edmonton", "America/Winnipeg", "America/Toronto",
    "America/Halifax", "America/St_Johns", "America/New_York", "America/Chicago",
    "America/Denver", "America/Los_Angeles", "America/Mexico_City",
    "America/Bogota", "America/Sao_Paulo", "Europe/London", "Europe/Dublin",
    "Europe/Lisbon", "Europe/Paris", "Europe/Berlin", "Europe/Madrid",
    "Europe/Rome", "Europe/Athens", "Europe/Istanbul", "Europe/Moscow",
    "Africa/Lagos", "Africa/Cairo", "Africa/Nairobi", "Africa/Johannesburg",
    "Asia/Jerusalem", "Asia/Riyadh", "Asia/Dubai", "Asia/Karachi",
    "Asia/Kolkata", "Asia/Dhaka", "Asia/Bangkok", "Asia/Shanghai",
    "Asia/Hong_Kong", "Asia/Singapore", "Asia/Seoul", "Asia/Tokyo",
    "Australia/Perth", "Australia/Adelaide", "Australia/Sydney",
    "Pacific/Auckland", "UTC",
]

OUTLINE_CORPUS_CASES = 16

PUBLIC_ANALYSES_PER_DAY = int(os.environ.get("PUBLIC_ANALYSES_PER_DAY", "150"))
PUBLIC_ANALYSES_PER_IP = os.environ.get("PUBLIC_ANALYSES_PER_IP", "3 per day")
# Whether the cap message mentions making an account. Off means it just says
# come back tomorrow -- a rate limit dressed as a sales pitch reads as
# manufactured scarcity, and students notice.
PUBLIC_CAP_MENTIONS_SIGNUP = os.environ.get("PUBLIC_CAP_MENTIONS_SIGNUP", "1") != "0"

# Email is configured entirely from the environment so any SMTP provider works
# without a code change -- Gmail with an app password costs nothing and is
# plenty at student volume, and moving to a dedicated sender later is a matter
# of changing these values. When nothing is configured the app says so honestly
# rather than accepting a reset request it cannot fulfil.
SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587") or 587)
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("SMTP_FROM", "").strip() or SMTP_USER
SMTP_USE_TLS = os.environ.get("SMTP_USE_TLS", "true").strip().lower() not in ("0", "false", "no")
# Someone locked out of their account cannot reach the in-app feedback page, so
# telling them to "contact support" is only useful with an address attached.
SUPPORT_EMAIL = os.environ.get("SUPPORT_EMAIL", "nexora.notify@gmail.com").strip()
PASSWORD_RESET_TTL = timedelta(hours=1)

# Reminders. **Nexora has no scheduler**: one gunicorn web service, so code
# runs when a request arrives and at no other time. Nothing in this process can
# wake up at nine in the morning, which is the whole difficulty with a reminder
# -- an external cron calls /api/reminders/dispatch instead, and the token below
# is the entire credential, the same reasoning as the .ics feed token, because
# the caller has no way to sign in. Unset, the route is a 404.
REMINDER_DISPATCH_TOKEN = os.environ.get("REMINDER_DISPATCH_TOKEN", "").strip()
# A reminder nobody could send for a day is not sent at all. If the dispatcher
# has been down, a student opening their mail to fourteen notices of things that
# already happened is worse than silence -- and every one is still on their
# calendar, which is where they will actually look.
REMINDER_CATCHUP_HOURS = int(os.environ.get("REMINDER_CATCHUP_HOURS", "12") or 12)
# A failed send may be retried inside that window, but not on every call: a mail
# server refusing connections must not be hammered once a minute.
REMINDER_RETRY_MINUTES = 15
# A reminder with no time given is for the morning. Midnight is a notification
# nobody is awake for.
REMINDER_DEFAULT_HOUR = int(os.environ.get("REMINDER_DEFAULT_HOUR", "9") or 9)
# One call must not be able to spend an unbounded amount of time sending mail:
# gunicorn's worker timeout is 300s and SMTP gets 20s per message.
REMINDER_BATCH_MAX = 60


def email_is_configured():
    return bool(SMTP_HOST and SMTP_FROM)


def send_email(to_address, subject, body):
    """Send a plain-text message. Returns True on success, False on failure.

    Never raises: a failure to send must not turn into a 500 that tells the
    caller which addresses exist.
    """
    if not email_is_configured():
        app.logger.warning("Email requested but SMTP is not configured; dropping message to %s", to_address)
        return False
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = SMTP_FROM
    message["To"] = to_address
    message.set_content(body)
    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as server:
            if SMTP_USE_TLS:
                server.starttls()
            if SMTP_USER:
                server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(message)
        return True
    except Exception as exc:
        app.logger.exception("Could not send email to %s: %s", to_address, exc)
        return False


login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"

AUTO_SYNC_MINUTES = 30


# Which academic term a course belongs to, and how terms sort. Brightspace
# terms arrive human-readable ("Winter 2026") or as D2L codes ("2026.10").
# This lived inside home() and the grade calculator then listed every course a
# student had ever taken in one flat dropdown -- thirty-one rows for a full
# degree, with no way to find this semester's. Two screens grouping courses by
# different rules is the same class of bug as two screens disagreeing about a
# grade, so there is one definition.
_TERM_RANK = {"winter": 1, "spring": 2, "summer": 2, "fall": 3, "autumn": 3, "other": 4}


def _term_meta(value):
    """(season, year) for a term string; ("Other", 0) when it says nothing."""
    raw = str(value or "").strip()
    m = re.search(r"(?i)\b(winter|spring|summer|fall|autumn)\s*(20\d{2})\b", raw)
    if m:
        return m.group(1).title().replace("Autumn", "Fall"), int(m.group(2))
    m = re.search(r"(?i)\b(20\d{2})[._ -]?(10|20|30)\b", raw)
    if m:
        return {"10": "Winter", "20": "Summer", "30": "Fall"}.get(m.group(2), "Other"), int(m.group(1))
    return "Other", 0


def _term_label(value):
    season, year = _term_meta(value)
    return f"{season} {year}" if year else "Other courses"


def _term_sort_key(value):
    """Newest term first. Sort a list of labels with reverse=True."""
    season, year = _term_meta(value)
    return (year, _TERM_RANK.get(season.lower(), 4))


# An org unit with no course code in its name gets `COURSE<orgUnitId>` from the
# extension's parser -- Carleton's "(MS LAP) Math and Stats Learning Assistance
# Program" is a real example, and so is a co-op or orientation shell. The code
# has to stay as it is, because it is the join key for content, deadlines and
# grades, but printing "COURSE1006" at the top of a card tells a student
# nothing and looks like a fault. The card shows the course's name instead.
_PLACEHOLDER_CODE = re.compile(r"^COURSE\d+$", re.I)


# ---------------------------------------------------------------------------
# Organising a course's material
# ---------------------------------------------------------------------------
# The workspace grouped by the FULL Brightspace breadcrumb, so every
# "Lectures › Topic 04 - OOP concepts, and Refactoring" became its own heading
# -- twenty headings over twenty-two lectures, most of them holding one item,
# each heading repeating the title directly underneath it. Reported, fairly, as
# "insanely disorganized".
_NUM_RUN = re.compile(r"(\d+)")
_BREADCRUMB = re.compile(r"\s*[›>/|»]\s*")


def _natural_key(text):
    """Sort "Topic 2" before "Topic 10".

    Plain string ordering puts 10 before 2, which on a course with more than
    nine of anything shuffles the list into nonsense -- and a lecture list out
    of order is the one thing a student cannot work around.
    """
    return [int(part) if part.isdigit() else part.lower()
            for part in _NUM_RUN.split(str(text or ""))]


def _strip_course_prefix(title, code):
    """"SYSC2004 - Topic 01 - ..." -> "Topic 01 - ...".

    Every row repeated the course code, on the one page that can only ever be
    about that course. The code on the row is often the bare one (SYSC2004)
    while the workspace is an offering (SYSC2004A), so the comparison is on the
    letters-and-digits stem.
    """
    title = str(title or "").strip()
    stem = re.sub(r"[^A-Za-z0-9]", "", str(code or "")).upper()
    if not stem:
        return title
    match = re.match(r"^([A-Za-z]{2,8})\s*([0-9]{3,5})[A-Za-z]?\s*[-–—:|]\s*", title)
    if match and (match.group(1) + match.group(2)).upper() == stem[:len(match.group(1) + match.group(2))]:
        return title[match.end():].strip() or title
    return title


def _organise_course_items(items, code=""):
    """Group a course's material the way a student reads it.

    By the TOP of the breadcrumb, not the whole of it. Brightspace nests
    "Lectures › Topic 04 › ..." and grouping on the full path makes a heading
    per topic; grouping on the first segment gives three real sections and puts
    the topic on the row, where it reads as context rather than as structure.

    Returns [{heading, items: [{row, title, label}]}] with both the groups and
    the rows in natural order, so Topic 2 precedes Topic 10.
    """
    groups = {}
    for row in items or []:
        crumbs = [c for c in _BREADCRUMB.split(str(getattr(row, "module_name", "") or "")) if c.strip()]
        heading = crumbs[0].strip() if crumbs else "Course material"
        label = " › ".join(c.strip() for c in crumbs[1:])
        entry = groups.setdefault(heading, {"heading": heading, "items": []})
        entry["items"].append({
            "row": row,
            "title": _strip_course_prefix(getattr(row, "title", ""), code),
            "label": label,
        })
    out = list(groups.values())
    for group in out:
        # Inside a topic, the lecture itself comes before the code samples and
        # loose files that sit beside it -- otherwise "Shape" and "Die" sort
        # above the Topic 05 and Topic 08 lectures they belong to.
        group["items"].sort(key=lambda x: (
            _natural_key(x["label"]),
            0 if re.match(r"^(topic|lecture|week|module|chapter|unit)\b", x["title"], re.I) else 1,
            _natural_key(x["title"])))
    # Groups in the order their first item would sort, so "Lecture recording"
    # and "Lectures" keep Brightspace's own shape rather than being alphabetised
    # into something the student has never seen.
    out.sort(key=lambda g: _natural_key(g["heading"]))
    return out


_RECORDING_WORD = re.compile(
    r"\b(recording|recordings|recorded|webinar)\b|\blecture\s+capture\b", re.I)
# A video or audio file sitting in the lecture list IS the recording, whatever
# the lecturer called it.
_RECORDING_EXT = {"mp4", "m4v", "mov", "webm", "avi", "mkv", "wmv", "m4a", "mp3", "wav"}

# Labs, tutorials and the rest of the timetabled small-group work. A student
# reads these on a different day from the slides, which is the whole reason
# they want them apart. `\blab\b` deliberately does not match "lab2_starter",
# which is a code archive and belongs with the resources.
_LAB_WORD = re.compile(
    r"\b(lab|labs|laboratory|tutorial|tutorials|workshop|workshops"
    r"|seminar|seminars|practical|practicals|recitation)\b", re.I)

# Words that name teaching material in the item's OWN title.
_LECTURE_WORD = re.compile(
    r"\b(lecture|lectures|slides|slide\s*deck|lesson|lessons|notes|handout)\b", re.I)
_LECTURE_NUMBERED = re.compile(
    r"\b(?:lecture|lec|slides?|week|wk|module|chapter|ch|lesson|unit|topic)"
    r"\s*[-_#:.]?\s*\d+"
    r"|\d+\s*[-_#:.]?\s*(?:lecture|lec|slides?|week|module|chapter|lesson|unit|topic)\b", re.I)
_LECTURE_EXT = {"ppt", "pptx", "key"}

# A module that names the MATERIAL, as opposed to one that names a WEEK.
# This distinction is the whole bug: "Week 1" is a time bucket and everything
# a course puts in it -- the Piazza link, the welcome note, the integrity
# policy -- is not thereby a lecture.
_LECTURE_MODULE = re.compile(
    r"\b(lecture|lectures|slides|notes|lesson|lessons|course\s*material"
    r"|courseware|readings?)\b", re.I)


def _is_lecture_recording(row):
    """Is this item the recording rather than the slides?

    Reported from a real ELEC2501B workspace: "Lecture_3" and "Lecture 3
    Recording" sat next to each other, as did Lecture 4, Lecture 05 and both
    parts of Lecture 06 -- eighteen rows alternating between the thing you read
    and the thing you watch. They classify identically (both `lecture`) and
    carry the same breadcrumb, so nothing downstream could tell them apart.

    Deliberately narrow. The cost of a wrong answer here is only a row under
    the wrong heading, but "video" on its own is a topic as often as it is a
    format -- "Lecture 5: Video Transmission" is a slide deck -- so the word
    is not matched. A genuine video lecture with a video file on it is caught
    by its extension instead, which is the half that cannot be wrong.
    """
    ext = str(getattr(row, "file_ext", "") or "").strip().lower().lstrip(".")
    if ext in _RECORDING_EXT:
        return True
    text = "%s %s" % (getattr(row, "title", "") or "",
                      getattr(row, "module_name", "") or "")
    return bool(_RECORDING_WORD.search(text))


def _material_section(row):
    """Which heading of the Lectures tab this row belongs under.

    `lecture` | `recording` | `lab` | `other`.

    Reported as *"theres like so many types recordings, then labs, then
    lectures again which arent lectures like theres SO much useless stuff"*.
    Measured against the published `classify.js`, with its own corpus shapes:
    "Piazza", "Welcome!", "Grades FAQ", "Academic Integrity Policy", "Java
    Install Guide" and a Zoom link were ALL classified `lecture`, because
    `LECTURE_NUMBERED` is tested against the item's text *plus its module name*
    and `"Week 1"` matches a week-plus-number pattern. Every item in such a module
    became a lecture.

    So the section is decided on a POSITIVE signal in the item's own title and
    the default is `other` -- never on a blacklist of junk words. A list of
    things to exclude is endless and wrong the first time a course invents a
    new kind of link; a list of things that mean "this is a lecture" is short,
    and anything unrecognised lands under "Other course material", where it is
    still on the page and still one click from the student.

    A module only counts when it names the MATERIAL ("Lectures", "Course
    material"), never when it names a week.
    """
    if _is_lecture_recording(row):
        return "recording"
    title = str(getattr(row, "title", "") or "")
    module = str(getattr(row, "module_name", "") or "")
    if _LAB_WORD.search(title) or _LAB_WORD.search(module):
        return "lab"
    ext = str(getattr(row, "file_ext", "") or "").strip().lower().lstrip(".")
    if ext in _LECTURE_EXT:
        return "lecture"
    if _LECTURE_WORD.search(title) or _LECTURE_NUMBERED.search(title):
        return "lecture"
    # A material module vouches for an item, but only one that is itself a
    # numbered item or a real file. Left to vouch on its own it has the same
    # fault as the week module, just rarer: a course that files everything
    # under one "Course material" folder would empty the whole folder back
    # into the Lectures list, Piazza link and all. A bare link with neither a
    # number nor a file behind it is the one shape that is never a lecture.
    # The number may be split across the two ("04" inside "Lecture Slides"),
    # which is the one place reading the module is safe -- the branch is
    # already gated on a module that names the material.
    if _LECTURE_MODULE.search(module) and (
            ext or _LECTURE_NUMBERED.search("%s %s" % (title, module))):
        return "lecture"
    return "other"


def _flatten_thin_groups(groups):
    """Drop the sub-headings when they are not organising anything.

    Brightspace courses are as often filed by WEEK as by topic, and a week
    holds one lecture. So a four-lecture section rendered as four headings
    reading "Week 1 (1)", "Week 2 (1)", "Week 3 (1)", "Week 4 (1)" -- more
    heading than content, and the week is already in every title. Same
    complaint `_organise_course_items` exists to answer ("thirteen headings
    over twenty-two lectures"), arriving by a different road.

    The test is whether the grouping pays for itself: more groups than half
    the items means the average group holds fewer than two, so it is costing
    a heading per row. The heading is then moved ONTO the row, where it still
    says which week without claiming to be structure.
    """
    groups = list(groups or [])
    items = sum(len(g["items"]) for g in groups)
    if len(groups) <= 1 or len(groups) * 2 <= items:
        return groups
    merged = []
    for group in groups:
        for entry in group["items"]:
            entry = dict(entry)
            crumbs = [c for c in (group["heading"], entry.get("label") or "") if c]
            entry["label"] = " › ".join(crumbs)
            merged.append(entry)
    return [{"heading": "", "items": merged}]


def _section_course_material(lectures, resources):
    """{'lecture': [...], 'recording': [...], 'lab': [...], 'other': [...]}.

    Both buckets are re-sectioned together on purpose. A lab can be sitting in
    either -- promoted into `lecture` by the module bug, or dropped to `page`
    because the extension has no lab rule at all -- and a student looking for
    Lab 3 does not care which. Nothing is dropped: whatever is not teaching
    material joins the resources under "Other course material", so this can
    only ever MOVE a row, never hide one.
    """
    out = {"lecture": [], "recording": [], "lab": [], "other": []}
    for row in list(lectures or []):
        out[_material_section(row)].append(row)
    for row in list(resources or []):
        section = _material_section(row)
        # A resource is only promoted when it is clearly lab or recording
        # material. Pulling every pdf that says "notes" out of the resource
        # list would be the same over-reach in the other direction.
        out[section if section in ("lab", "recording") else "other"].append(row)
    return out


def _display_code(code):
    """The code to print on a card, or "" when the code is a placeholder."""
    text = str(code or "").strip()
    return "" if _PLACEHOLDER_CODE.match(text) else text


# EHS, AODA, WHMIS, orientation and training shells are real Brightspace org
# units and arrive through the same import as a course: they have no outline,
# no grades and no deadlines, and on a four-year account they outnumber the
# five courses the student is actually taking.
#
# A POSITIVE signal with a safe default -- the `_material_section` decision
# again. A list of what IS non-academic is short; a list of every real course
# name is endless and wrong the first time a department invents one. And the
# two failure modes are not symmetric. Missing a training shell leaves one
# extra card, which is exactly what happens today. Filing a real course as
# non-academic hides its outline, its grades, its deadlines and its study
# plan. So anything unrecognised stays academic.
#
# Two tiers, because the words are not equally safe. The strong list is
# unmistakable whatever the course code says. The weak list holds words a real
# course can legitimately use -- "Orientation to Professional Practice" is a
# nursing course -- so those only count when the org unit has NO course code
# of its own, which is the shape a service shell has and a real offering does
# not.
# Safe with any course code, because none of these can be the name of a
# taught course: they are about the LMS itself, or they say "training module"
# in so many words.
_NON_ACADEMIC_STRONG = re.compile(r"""(
      \bWHMIS\b
    | welcome\s+to\s+(?:brightspace|d2l)
    | getting\s+started\s+(?:with|in|on)\s+(?:brightspace|d2l)
    | brightspace\s+(?:tutorial|training|help|support|orientation)
    | \bsandbox\b
    | (?:demo|template|practice)\s+course
    | training\s+(?:module|modules|shell|portal)
    | (?:mandatory|required|compliance|employee|staff|volunteer|safety)\s+training
)""", re.I | re.VERBOSE)

# Trusted only where the org unit has NO course code of its own. Every word
# here can legitimately name a course -- "OHSA 3000 Occupational Health and
# Safety Law" and "NURS 1000 Orientation to Professional Practice" are real,
# and EHS is a real subject code (Environmental Health Sciences), so the first
# cut of this list would have hidden a whole department. A compliance shell
# carries no code; a real offering does.
_NON_ACADEMIC_WEAK = re.compile(r"""(
      \bAODA\b
    | \bEHS\b
    | health\s*(?:and|&|\+)\s*safety
    | occupational\s+health
    | (?:laboratory|lab|radiation|fire|chemical)\s+safety
    | bio-?safety
    | workplace\s+(?:violence|harassment|hazard)
    | violence\s+prevention
    | respectful\s+workplace
    | academic\s+integrity
    | accessib\w*\s+(?:training|awareness)
    | \borientation\b
    | \bonboarding\b
    | student\s+services
    | career\s+services
    | library\s+(?:services|resources|guide)
    | co-?op\s+(?:program|services|portal)
)""", re.I | re.VERBOSE)


def _looks_non_academic(code, name):
    """Is this org unit a training or service shell rather than a course?

    Only ever consulted when a SyncedCourse row is CREATED, never on an
    update, so a student who restores a course Nexora guessed wrong about
    keeps it restored through every later sync. That is the
    `sync_state='dismissed'` rule: a decision the student made must not be
    undone by the next import.
    """
    text = f"{name or ''} {code or ''}"
    if _NON_ACADEMIC_STRONG.search(text):
        return True
    # No course code of its own -- the shape a service shell has. A real
    # offering carries one, so the looser words are only trusted here.
    return bool(not _display_code(code) and _NON_ACADEMIC_WEAK.search(text))


# How many courses the dashboard will work out a grade for. Not a page size --
# a guard, like DASHBOARD_COURSE_LIMIT. A student has five or six courses with
# marks in them; an account with forty is pathological and the page still has
# to render.
DASHBOARD_GRADE_MAX = 40


def _dashboard_course_grades(user_id, codes):
    """{course: {grade, letter, status, failed_rule}} for the cards that can have one.

    `_compute_official_result` is THE definition and this calls it. The grade
    calculator, the course workspace, the study planner's at-risk check and
    now the dashboard card all ask the same function the same question --
    anything else is how a card comes to say 78% beside a panel saying FAIL.

    Two queries decide who is worth asking about. Running the full computation
    for every course would be two more each, 800 on an account at the course
    limit, on the page a student opens first.
    """
    codes = [c for c in codes if c and c != "OTHER"]
    if not codes:
        return {}
    # A policy nobody confirmed is a reading of an outline that nobody checked,
    # and `_compute_official_result` refuses it with a 409 anyway. Asking is
    # the expensive part, so decide it here rather than there.
    confirmed = set()
    for row in CourseOutlineProfile.query.filter_by(user_id=user_id).all():
        try:
            analysis = json.loads(row.grading_json or "{}")
        except (ValueError, TypeError):
            continue
        if analysis and analysis.get("confirmed") is not False:
            confirmed.add(row.course_full)
    if not confirmed:
        return {}
    marked = {row[0] for row in db.session.query(GradeEntry.course_full)
              .filter(GradeEntry.user_id == user_id).distinct().all()}

    out = {}
    for code in codes:
        if code not in confirmed or code not in marked:
            continue
        if len(out) >= DASHBOARD_GRADE_MAX:
            break
        try:
            result, error = _compute_official_result(user_id, code)
        except Exception:
            # A card is decoration next to the page it sits on. An outline
            # shape this has never met must not take the dashboard down.
            app.logger.exception("dashboard grade failed for %s", code)
            continue
        if error or not result or result.get("official_grade") is None:
            continue
        failed = next((r.get("message") for r in (result.get("pass_rules") or [])
                       if r.get("passed") is False), "")
        out[code] = {
            "grade": result["official_grade"],
            "letter": result.get("letter_grade") or "",
            # FAIL is a real answer and the card has to be able to say it. The
            # standing panel on the grade calculator once printed D- beside an
            # official panel saying FAIL, because only the server knows a 49 on
            # the lecture component fails the course.
            "status": result.get("official_status") or "",
            "failed_rule": failed or "",
        }
    return out


# The fields `static/nexora-standing.js` reads, and nothing else. A PROJECTION
# of `_compute_official_result`, never a second opinion: the overview says what
# that module says, for the reason the module exists at all -- the workspace
# and the calculator once printed "84.67% so far" and "—" for the same student
# in the same minute. A third screen deciding for itself would be that bug with
# one more place to look.
_STANDING_FIELDS = ("official_grade", "letter_grade", "official_status", "mode",
                    "completed_weight", "current_on_completed", "remaining_weight")


def _grades_overview(user_id, courses):
    """One line per course for the Grades overview: where each one stands.

    **Term-scoped by the caller, and that is what makes it affordable.**
    `_compute_official_result` is two queries a course and the dashboard card
    goes to great lengths to avoid calling it per card, because
    `DASHBOARD_COURSE_LIMIT` is 400. A term is five or six courses, so here it
    can simply be asked -- which is why the overview opens on the current term
    rather than on everything a student has ever taken.

    `state` is tri-state in the `_evaluate_pass_rules` sense: a course with
    nothing to say says so, and never says it with a number.
    """
    profiles = {}
    for row in CourseOutlineProfile.query.filter_by(user_id=user_id).all():
        try:
            profiles[row.course_full] = json.loads(row.grading_json or "{}")
        except (ValueError, TypeError):
            profiles[row.course_full] = {}
    marked = {row[0] for row in db.session.query(GradeEntry.course_full)
              .filter(GradeEntry.user_id == user_id,
                      GradeEntry.score.isnot(None)).distinct().all()}

    out = []
    for course in courses:
        code = course["code"]
        card = dict(course, state="no_outline", result=None, failed_rule="")
        analysis = profiles.get(code)
        if analysis is None:
            out.append(card)
            continue
        if analysis.get("confirmed") is False:
            # A reading nobody checked. `_compute_official_result` refuses it
            # with a 409 anyway, and the honest answer is the one action that
            # unlocks the rest rather than a figure with a caveat on it.
            card["state"] = "unconfirmed"
            out.append(card)
            continue
        if code not in marked:
            card["state"] = "no_marks"
            out.append(card)
            continue
        try:
            result, error = _compute_official_result(user_id, code)
        except Exception:
            # A row in an overview is not worth taking the page down for. An
            # outline shape this has never met must not cost a student every
            # other course on the screen.
            app.logger.exception("grades overview failed for %s", code)
            result, error = None, "failed"
        if error or not result:
            card["state"] = "unavailable"
            out.append(card)
            continue
        card["state"] = "ok"
        card["result"] = {k: result.get(k) for k in _STANDING_FIELDS}
        # The two shapes the module needs beyond the flat fields.
        card["result"]["best_option"] = {
            "option_name": (result.get("best_option") or {}).get("option_name") or ""}
        card["result"]["options"] = [
            {"option_name": o.get("option_name") or "", "eligible": bool(o.get("eligible")),
             "standing": o.get("standing"), "counted_weight": o.get("counted_weight")}
            for o in (result.get("options") or [])]
        card["failed_rule"] = next((r.get("message") for r in (result.get("pass_rules") or [])
                                    if r.get("passed") is False), "")
        out.append(card)
    return out


def _newest_offering_per_code(rows):
    """{course_code: the offering that should represent it}.

    A course taken twice is two SyncedCourse rows sharing one code, and every
    screen that lists courses has to pick one. Left to a dict comprehension the
    winner is whichever row the query happened to yield last, so ECOR1031 --
    taken in first year and again this year -- turned up filed under Fall 2025
    with its old title, on a page a student uses to enter this term's marks.

    The newest term wins, because a student naming a course means the one they
    are in now. Keep this as the single definition: the dashboard, the grade
    calculator and the study room all answer the same question, and two of them
    disagreeing is the same class of bug as two disagreeing about a grade.
    """
    best = {}
    for row in rows:
        code = getattr(row, "course_code", "") or "OTHER"
        current = best.get(code)
        if current is None or _term_sort_key(row.term or "") > _term_sort_key(current.term or ""):
            best[code] = row
    return best


def _current_term_label(today=None):
    """September is Fall, January is Winter -- the date decides, never whichever
    group happens to sort first, or an early Winter enrolment made in November
    takes the page over."""
    today = today or date.today()
    season = "Winter" if today.month <= 4 else "Summer" if today.month <= 8 else "Fall"
    return f"{season} {today.year}"


# ============================
# Database Models
# ============================
class User(db.Model, UserMixin):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(200), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    feed_url = db.Column(db.Text, default="")
    last_sync = db.Column(db.DateTime, nullable=True)
    # The last ATTEMPT, so a feed that cannot succeed still backs off.
    last_sync_attempt = db.Column(db.DateTime, nullable=True)
    announce_scan_at = db.Column(db.DateTime, nullable=True)
    sync_status = db.Column(db.String(30), default="never")
    sync_message = db.Column(db.Text, default="Not synchronized yet.")
    extension_token = db.Column(db.String(128), default="")
    # The feed URL is handed to Google, which cannot log in, so the token in
    # the path is the whole of the authentication. It is issued on demand and
    # can be rotated, which is the only way to un-share a link once shared.
    calendar_token = db.Column(db.String(64), default="")
    # Whether the first-run tour has been seen. On the account rather than in
    # localStorage: a student signing in on a laptop after their phone has
    # already been shown it, and clearing site data should not start it again.
    tour_done = db.Column(db.Boolean, default=False)

    # --- access ---
    # A month free from signup, no card. After that the account goes read-only
    # rather than dark: what is already imported stays visible, nothing
    # refreshes, and nothing costs a Gemini call. See _entitlement.
    trial_ends_at = db.Column(db.DateTime, nullable=True)
    paid_until = db.Column(db.DateTime, nullable=True)
    # Referral: a month for each friend who actually starts using it. The code
    # is the student's own; referred_by is whoever sent them.
    referral_code = db.Column(db.String(12), default="", index=True)
    referred_by = db.Column(db.String(12), default="")
    referral_months = db.Column(db.Integer, default=0)
    referral_credited = db.Column(db.Boolean, default=False)
    # The student's own timezone, as an IANA name ("America/Toronto"), captured
    # from the browser. Without it every deadline was dated in UTC, and a
    # Brightspace due date of 11:59 PM Eastern -- the commonest deadline in a
    # university -- is 03:59Z the NEXT DAY. The calendar showed it a day late,
    # which is the one failure that makes a student miss the work.
    timezone = db.Column(db.String(64), default="")
    # So the "your month is nearly up" email is sent once, not on every visit.
    trial_notice_sent = db.Column(db.String(20), default="")

    tasks = db.relationship("Task", backref="user", lazy=True, cascade="all, delete-orphan")

class Feedback(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    message = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.String(40), default="")


class Task(db.Model):
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)

    group_id = db.Column(db.String(64), nullable=False)
    title = db.Column(db.Text, nullable=False)
    base_title = db.Column(db.Text, default="")
    course_full = db.Column(db.String(40), default="OTHER")
    course_prefix = db.Column(db.String(20), default="OTHER")
    due_raw = db.Column(db.String(20), default="")
    kind = db.Column(db.String(30), default="due")
    is_deadline = db.Column(db.Boolean, default=True)
    source = db.Column(db.String(30), default="manual")
    created_at = db.Column(db.String(40), default="")
    source_uid = db.Column(db.String(255), default="")
    source_hash = db.Column(db.String(64), default="")
    source_updated = db.Column(db.String(80), default="")
    # The instant the LMS actually gave, kept verbatim. `due_raw` is a calendar
    # day derived from it in the student's timezone, and a derived value alone
    # cannot be re-derived: when the zone was wrong, every date was wrong and
    # unrepairable without re-fetching from the university. Storing this makes
    # a timezone change a local recomputation -- see _recompute_task_dates.
    source_due_at = db.Column(db.String(40), default="")
    # Where this deadline lives in the LMS. Only ever a URL the LMS itself
    # gave us -- see _lms_link. Empty for anything the student typed, and for
    # a source that offered no link; the UI shows no button rather than
    # guessing one, because a link that 404s is the same class of failure as
    # a wrong date: confidently wrong on the screen they trust.
    source_link = db.Column(db.Text, default="")
    sync_state = db.Column(db.String(30), default="active")
    last_seen_sync = db.Column(db.String(40), default="")
    completed = db.Column(db.Boolean, default=False)
    # A midterm is a deadline that also has a clock time and a room. Rather than
    # a second table that the dashboard, calendar, feed and completion logic
    # would all have to learn about separately, an exam is a Task with `kind`
    # set and these three filled in -- so everything downstream already works.
    due_time = db.Column(db.String(5), default="")
    location = db.Column(db.String(255), default="")
    notes = db.Column(db.Text, default="")
    # A reminder is a Task too, for the same reason an exam is one: the
    # calendar, the dashboard, the feed, completion and deletion all already
    # understand Tasks, and a parallel table would have to be taught to every
    # one of them. `kind='reminder'` plus these two columns is the whole of it.
    #
    # `reminded_at` is the last ATTEMPT, not the success. That is the
    # `last_sync_attempt` lesson: a send that times out may never reach the
    # `except`, and a row that still claims nothing was tried gets tried again
    # for ever. `reminder_state` carries the outcome separately, because "could
    # not be sent" and "was sent" are different facts -- the same rule as
    # _evaluate_pass_rules, where collapsing two answers into one failed a
    # student with full marks.
    reminded_at = db.Column(db.DateTime, nullable=True)
    reminder_state = db.Column(db.String(20), default="")


class CourseContent(db.Model):
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    course_full = db.Column(db.String(40), default="OTHER", index=True)
    title = db.Column(db.Text, nullable=False)
    content_type = db.Column(db.String(30), default="resource")
    source_url = db.Column(db.Text, default="")
    source_uid = db.Column(db.String(255), default="", index=True)
    content_text = db.Column(db.Text, default="")
    module_name = db.Column(db.Text, default="")
    published_at = db.Column(db.String(80), default="")
    # The extension has sent this on every item for a long time and the server
    # dropped it, which is why a stale row cannot say whether it is a PDF or a
    # web page -- and therefore why a lecture link could never be turned into a
    # download. It is the ONLY thing that separates the two, measured against
    # D2L's own TypeIdentifier across ten real courses: 0 wrong out of 100
    # non-files. "A scraped value is worthless until something consumes it",
    # the same shape as `due_at` before `_import_deadlines` existed.
    file_ext = db.Column(db.String(12), default="")
    # Nexora's own copy of the file, when one was ever made. SEPARATE from
    # source_url, which must keep pointing at the university: the copy lives on
    # Render's filesystem, which is wiped by every deploy, so a row whose link
    # had been replaced by the copy was left pointing at nothing. The link the
    # LMS gave is the durable one and is never overwritten.
    stored_url = db.Column(db.Text, default="")
    content_hash = db.Column(db.String(64), default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)



class GradeEntry(db.Model):
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    course_full = db.Column(db.String(40), default="OTHER", index=True)
    name = db.Column(db.String(255), nullable=False)
    weight = db.Column(db.Float, default=0.0)
    score = db.Column(db.Float, nullable=True)
    max_score = db.Column(db.Float, default=100.0)
    category = db.Column(db.String(80), default="assessment")
    # The student saying "I did not write this". NOT the same as an empty
    # score: before a midterm happens its mark is empty too, and treating that
    # as missed makes a missed-midterm scheme eligible months early -- showing
    # a grade that assumes the student skips it. Only this flag opens one.
    missed = db.Column(db.Boolean, default=False)
    notes = db.Column(db.String(255), default="")
    # Where this mark came from, and it decides who may write it.
    #   ''            typed, or old enough that nobody recorded it
    #   'manual'      the student was shown a conflict and chose their own mark
    #   'brightspace' / 'canvas'   the LMS owns the row and may rewrite it
    # The sync may fill a row whose source is '' only while it has no score; a
    # typed mark with a score is a conflict and is never silently replaced.
    source = db.Column(db.String(20), default="")
    # Which LMS item(s) fed it. `notes` carried this for Canvas, which is a
    # 255-character field the student reads -- a join key has no business
    # living there, and the legacy value is migrated onto this column by the
    # first sync that touches the row.
    lms_uid = db.Column(db.String(255), default="", index=True)
    # When the LMS said the mark was posted. Brightspace never populates
    # ReleasedDate -- 0 of 482 values measured -- so this is LastModified.
    posted_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class SyncedGrade(db.Model):
    """One grade item as the LMS states it, kept beside the student's sheet.

    It is a second table rather than more columns on `GradeEntry` because the
    two are not the same thing and the mapping between them is many-to-one: an
    outline says "Labs 6%" and Brightspace has Lab 1 to Lab 12. Keeping the
    raw rows is what makes the three hard parts possible at all --

    - a conflict can be SHOWN ("Brightspace says 16/20, you typed 18/20")
      rather than settled by whichever side wrote last;
    - a mapping the student confirmed survives every later sync;
    - Brightspace's own weights can be compared against the outline's without
      either one overwriting the other.

    Rows are only ever upserted. A grade item that disappears from Brightspace
    leaves its row behind, because deleting it would remove a mark the student
    can still see in the LMS.
    """
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    course_full = db.Column(db.String(40), default="OTHER", index=True)
    origin = db.Column(db.String(20), default="brightspace")
    item_uid = db.Column(db.String(255), default="", index=True)
    # D2L's AssociatedTool.ToolItemId -- the dropbox `db` or quiz `qi` id that
    # Nexora already stores on the deadline it scraped. Present on 278 of 556
    # items measured, and where it is there is no name matching to get wrong.
    tool_item_id = db.Column(db.String(40), default="")
    task_uid = db.Column(db.String(255), default="")
    name = db.Column(db.String(255), default="")
    category_name = db.Column(db.String(120), default="")
    grade_type = db.Column(db.String(20), default="Numeric")
    points = db.Column(db.Float, nullable=True)
    max_points = db.Column(db.Float, nullable=True)
    displayed = db.Column(db.String(80), default="")
    is_bonus = db.Column(db.Boolean, default=False)
    excluded = db.Column(db.Boolean, default=False)
    # As the LMS gave it. For Brightspace this is CATEGORY-relative: a 0.5%
    # lab reads 8.333 because it is one of twelve inside a category weighted
    # 6. Reading it as a course weight is 16x wrong.
    lms_weight = db.Column(db.Float, nullable=True)
    # The course weight, derived from the category -- or None where it cannot
    # be derived honestly. No weight is better than a wrong one.
    course_weight = db.Column(db.Float, nullable=True)
    drop_lowest = db.Column(db.Integer, default=0)
    posted_at = db.Column(db.DateTime, nullable=True)
    comments = db.Column(db.Text, default="")
    # The component on the student's sheet this feeds, and how that was
    # decided: 'id' | 'name' | 'category' | 'student' | 'none' | 'skip', plus
    # the three a model can leave: 'model' (it was sure, and this is applied),
    # 'unsure' (it has a guess, in `suggested_to`, and NOTHING is applied
    # until the student says so) and 'nofit' (it looked and nothing on the
    # scheme fits). The last two record that the question was ASKED, which is
    # what stops a course with one genuinely unrelated orientation quiz
    # spending a Gemini call on every visit for the rest of term.
    mapped_to = db.Column(db.String(255), default="")
    map_source = db.Column(db.String(20), default="none")
    # A model's proposal, never a mapping. It is shown beside the item with a
    # yes and a no, and only the student's yes moves it to `mapped_to` -- a
    # guess that writes itself into a grade is the one thing this must not do.
    suggested_to = db.Column(db.String(255), default="")
    # '' | 'typed' (a hand-entered mark is in the way) | 'kept_mine' (the
    # student was asked and chose their own) | 'other_lms'
    conflict = db.Column(db.String(20), default="")
    seen_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class CourseOutlineProfile(db.Model):
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    course_full = db.Column(db.String(40), default="OTHER", index=True)
    source_uid = db.Column(db.String(255), default="")
    outline_title = db.Column(db.Text, default="")
    grading_json = db.Column(db.Text, default="{}")
    pass_mark = db.Column(db.Float, default=50.0)
    final_minimum = db.Column(db.Float, nullable=True)
    analysis_notes = db.Column(db.Text, default="")
    # What each assessment actually covers, read out of the outline once and
    # kept. The planner rebuilds constantly; a Gemini call per rebuild would
    # spend the quota the outline pipeline needs, and the answer never changes
    # between rebuilds anyway.
    study_brief_json = db.Column(db.Text, default="")
    brief_built_at = db.Column(db.DateTime, nullable=True)
    analyzed_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class StudyArtifact(db.Model):
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    course_full = db.Column(db.String(40), default="OTHER", index=True)
    source_uid = db.Column(db.String(255), default="", index=True)
    source_title = db.Column(db.Text, default="")
    artifact_type = db.Column(db.String(30), default="flashcards")
    title = db.Column(db.Text, default="")
    data_json = db.Column(db.Text, default="{}")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class SyncedFile(db.Model):
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    course_full = db.Column(db.String(40), default="OTHER", index=True)
    source_uid = db.Column(db.String(255), default="", index=True)
    original_source_url = db.Column(db.Text, default="")
    stored_url = db.Column(db.Text, default="")
    file_name = db.Column(db.Text, default="")
    mime_type = db.Column(db.String(255), default="")
    file_size = db.Column(db.Integer, default=0)
    content_hash = db.Column(db.String(64), default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)



class SyncedCourse(db.Model):
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    source_uid = db.Column(db.String(255), default="", index=True)
    course_code = db.Column(db.String(40), default="OTHER", index=True)
    course_name = db.Column(db.Text, default="")
    term = db.Column(db.String(120), default="")
    instructor = db.Column(db.String(255), default="")
    image_url = db.Column(db.Text, default="")
    brightspace_url = db.Column(db.Text, default="")
    content_count = db.Column(db.Integer, default=0)
    is_hidden = db.Column(db.Boolean, default=False, nullable=False)
    source_hash = db.Column(db.String(64), default="")
    last_sync_ok = db.Column(db.Boolean, default=True)
    last_sync_error = db.Column(db.Text, default="")
    last_sync_items = db.Column(db.Integer, default=0)
    last_sync_at = db.Column(db.DateTime, nullable=True)
    # ok | partial | error | never. `last_sync_ok` is a boolean and cannot say
    # "this sync arrived short and was refused its replace", which is neither
    # a success nor a failure and is the one state a student can act on.
    last_sync_state = db.Column(db.String(20), default="never")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ClassBlock(db.Model):
    """One recurring commitment in a student's week.

    Times are minutes from midnight rather than a time column: the planner does
    arithmetic on them constantly, and a weekly repeat has no date to anchor a
    timestamp to. Not only classes -- a shift at work or a commute blocks study
    time exactly as a lecture does, which is why `kind` is open.
    """
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    course_full = db.Column(db.String(40), default="")
    label = db.Column(db.String(200), default="")
    weekday = db.Column(db.Integer, default=0)          # 0 = Monday
    start_min = db.Column(db.Integer, default=0)
    end_min = db.Column(db.Integer, default=0)
    location = db.Column(db.String(255), default="")
    kind = db.Column(db.String(30), default="lecture")
    # Biweekly labs are ordinary, and a weekly-only model is wrong both ways:
    # entered as weekly it steals study time on the off weeks, and left out
    # entirely the planner schedules straight over the lab. 'weekly' | 'biweekly'.
    repeat = db.Column(db.String(16), default="weekly")
    # A date the block DOES fall on. Deliberately not "odd or even weeks":
    # whose numbering -- ISO, the term's, the department's? A student can
    # always answer "when is your next lab", and that is unambiguous.
    anchor_date = db.Column(db.String(10), default="")
    source = db.Column(db.String(20), default="manual")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class StudyPreference(db.Model):
    """When this student will actually work.

    A plan that ignores these is the thing everybody abandons: it schedules
    three hours at 7am for someone who does not exist before ten.
    """
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), primary_key=True)
    earliest_min = db.Column(db.Integer, default=9 * 60)
    latest_min = db.Column(db.Integer, default=22 * 60)
    session_min = db.Column(db.Integer, default=50)
    break_min = db.Column(db.Integer, default=10)
    max_daily_min = db.Column(db.Integer, default=240)
    # Weekdays kept clear, comma-separated, 0 = Monday.
    days_off = db.Column(db.String(20), default="")
    # Minutes to leave either side of a class, for getting there and back.
    buffer_min = db.Column(db.Integer, default=15)
    # What the plan is FOR. 'all' schedules every piece of coursework, which
    # buries revision under pre-lab quizzes and milestones -- a 2% quiz took a
    # block while a 30% midterm waited. 'exams' plans only tests, midterms and
    # finals, which is what a student asking "how do I organise my studying"
    # actually means.
    focus = db.Column(db.String(20), default="all")
    # Course codes to plan for, comma-separated. Empty means all of them.
    focus_courses = db.Column(db.String(400), default="")
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class StudySession(db.Model):
    """One block of the generated plan.

    Stored rather than recomputed on view so that ticking sessions off means
    something, and so the plan does not silently rearrange itself between two
    looks at the same week.
    """
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    on_date = db.Column(db.String(20), default="", index=True)
    start_min = db.Column(db.Integer, default=0)
    end_min = db.Column(db.Integer, default=0)
    course_full = db.Column(db.String(40), default="")
    title = db.Column(db.String(255), default="")
    focus = db.Column(db.String(500), default="")
    reason = db.Column(db.String(255), default="")
    task_id = db.Column(db.String(64), default="")
    item_kind = db.Column(db.String(30), default="work")
    # planned | done | skipped | missed. 'skipped' is a decision the student
    # made; 'missed' is a day that simply went by. They are different facts and
    # only one of them is worth apologising for -- neither, as it turns out.
    state = db.Column(db.String(20), default="planned")
    # How long it really took, in minutes. 0 means the student did not say, and
    # such a session is excluded from learning: recording the PLANNED length as
    # the actual one would teach the estimator its own guess back and it would
    # never improve. Nexora measured nothing about what a student actually did
    # until this existed -- `state` was written by Done/Skip and read by
    # nothing at all -- which is what blocked every "learn the student" idea.
    actual_minutes = db.Column(db.Integer, default=0)
    completed_at = db.Column(db.DateTime, nullable=True)
    generated_at = db.Column(db.DateTime, default=datetime.utcnow)


class PublicUsage(db.Model):
    """How many anonymous outline analyses have run today.

    A per-IP limit alone does not bound the bill -- a thousand people asking
    once each is a thousand analyses. This is the ceiling on the day, and it is
    in the database rather than in memory because a worker restart must not
    hand out a fresh allowance.
    """
    day = db.Column(db.String(10), primary_key=True)
    count = db.Column(db.Integer, default=0)


class HiddenCourse(db.Model):
    """A per-user tombstone so manually removed courses stay removed after sync."""
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    course_code = db.Column(db.String(40), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class CanvasAccount(db.Model):
    """One Canvas connection per student.

    The token is stored encrypted rather than hashed, because unlike a password
    it has to be replayed to Canvas on every sync. It is a bearer credential for
    the student's whole Canvas account, so the database holding it must not be
    enough to use it.
    """
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, unique=True, index=True)
    base_url = db.Column(db.String(400), nullable=False)
    token_encrypted = db.Column(db.Text, nullable=False)
    canvas_name = db.Column(db.String(255), default="")
    last_sync = db.Column(db.DateTime, nullable=True)
    last_error = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PasswordResetToken(db.Model):
    """A single-use, expiring password reset link.

    Only a hash of the token is stored. The plain token exists in the emailed
    link and nowhere else, so reading this table does not let anyone reset an
    account -- the same reasoning that applies to password_hash.
    """
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    token_hash = db.Column(db.String(128), nullable=False, index=True)
    expires_at = db.Column(db.DateTime, nullable=False)
    used_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class UserGradingScale(db.Model):
    """Persistent per-user university letter-grade mapping."""
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, unique=True, index=True)
    university_name = db.Column(db.String(255), default="")
    scale_json = db.Column(db.Text, default="[]")
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class DayNote(db.Model):
    """Something the student wants to do today, in their own words.

    Deliberately NOT a Task. A Task is a dated deadline, and the dashboard
    queue, the calendar, the .ics feed and the study planner all read Tasks --
    so "email my prof about the lab" would appear on a calendar as a deadline,
    be exported to Google, and have study hours allocated to it. Teaching each
    of those to ignore a new kind is the trap CLAUDE.md records with
    build_grouped_cards, where an unknown kind silently landed on no day.

    `day` is the student's own day, not the server's -- the same rule as every
    other date here.
    """
    __tablename__ = "day_note"
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    text = db.Column(db.String(500), nullable=False)
    day = db.Column(db.String(10), default="", index=True)
    done = db.Column(db.Boolean, default=False)
    done_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class CourseColour(db.Model):
    """A colour the student chose for a course, overriding the automatic one.

    The automatic map is alphabetical over the courses with dated work, so it
    is stable but arbitrary -- and it reshuffles the moment a course gains its
    first deadline, which is exactly when a student has started thinking of
    BIOL as "the amber one". A choice made here outranks it for good.

    Stored per account rather than per browser: the mapping is how a student
    reads a month at a glance, and it must be the same on their phone. It keeps
    the INDEX, not a hex value, so every choice stays inside the palette the
    dark theme was built around and no course can be made illegible.
    """
    __tablename__ = "course_colour"
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    # 40 to match COURSE_CODE_MAX, which is defined below the models -- the same
    # literal every other course column here uses.
    course_full = db.Column(db.String(40), nullable=False, index=True)
    colour_index = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class CourseTarget(db.Model):
    """The mark a student is actually aiming for in a course.

    `_compute_official_result` has always taken a `target` and computed
    `needed_average` and `required_final` from it -- but it defaulted to 50,
    so every screen except the grade calculator's own box answered "what do I
    need to PASS". For a student holding a B+ that is the wrong question, and
    the one they came to ask was "what do I need to KEEP this".

    Its own table rather than a column on `CourseOutlineProfile`, for the same
    reason `CourseColour` is one: the profile is Nexora's reading of the
    outline and is rewritten whenever the outline is re-analysed, while this is
    the student's own decision and must outlive that. Per account, not per
    browser, because a target is the thing every other number on the page is
    now measured against.

    The percentage is what is stored and `letter` is only how it was CHOSEN --
    a label, kept so the page can say "B+ (77%)" rather than a bare number.
    Storing the letter alone would re-resolve against a scale the student may
    later edit, and the target would move without them touching it.
    """
    __tablename__ = "course_target"
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    course_full = db.Column(db.String(40), nullable=False, index=True)
    target = db.Column(db.Float, default=50.0)
    letter = db.Column(db.String(4), default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AcademicUpdate(db.Model):
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    course_full = db.Column(db.String(40), default="OTHER")
    update_type = db.Column(db.String(40), default="content")
    title = db.Column(db.Text, nullable=False)
    detail = db.Column(db.Text, default="")
    related_uid = db.Column(db.String(255), default="")
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class AnalysisJob(db.Model):
    """An outline analysis running outside the request that asked for it.

    An analysis is 37-60 seconds of sequential Gemini calls. Done inside the
    request that is a minute in which the student must not refresh, navigate
    away or lose their connection: a reload abandoned the work, the quota had
    already been spent on it, and the page came back with no sign that
    anything had ever been tried. `gunicorn.conf.py` raising the worker
    timeout to 300s is only what made that survivable, and CLAUDE.md has said
    for as long as that comment has existed that the real fix is to run the
    analysis outside the request and let the browser ask.

    **The row is the only thing that remembers, and that is the whole point.**
    The page can be closed and reopened and still find its analysis, because
    the finished RESULT is stored here in exactly the shape the synchronous
    route returns rather than recomputed -- a second analysis would spend the
    quota a second time and could legitimately disagree with the first, which
    is two answers for one student by another road.

    `state` is `running` | `done` | `failed`, and the terminal state is a
    different fact from the HTTP status it carries: a `needs_content` 409 is
    not a failure, it is Nexora asking the extension for the file.

    `started_at` is what makes a LOST job detectable. A thread killed by a
    deploy, a restart or a worker recycle never reaches its `except`, so the
    row would otherwise go on claiming to be running for ever -- the
    `User.last_sync_attempt` and `Task.reminded_at` lesson, where the stamp is
    the only place anyone can learn that the work stopped rather than failed.
    """
    __tablename__ = "analysis_job"
    id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    course_full = db.Column(db.String(40), nullable=False, index=True)
    # Named rather than assumed, so the timetable read and anything else that
    # outgrows a request can share this table instead of parallelling it --
    # the reason an exam is a Task and a reminder is a Task.
    kind = db.Column(db.String(30), default="outline")
    content_id = db.Column(db.String(64), default="")
    source_uid = db.Column(db.String(255), default="")
    source_title = db.Column(db.Text, default="")
    guessed = db.Column(db.Boolean, default=False)
    # Whether anybody PRESSED Analyze grading. An analysis the student asked
    # for may read Nexora's best candidate and say which document it read; an
    # automatic one, fired by the workspace rendering, may not pick between
    # two documents that both look like the outline -- it writes a grading
    # policy, and a policy read off the wrong document is confidently wrong on
    # the one screen that decides whether someone is passing. The flag rides on
    # the row because the worker runs in its own thread and its own session,
    # with no request left to ask.
    auto = db.Column(db.Boolean, default=False)
    state = db.Column(db.String(20), default="running", index=True)
    http_status = db.Column(db.Integer, default=0)
    result_json = db.Column(db.Text, default="")
    error = db.Column(db.Text, default="")
    # Whether the outcome has been handed to the page yet. A job can end while
    # nobody is watching -- the server restarts, or it fails after the student
    # has navigated away -- and silence is indistinguishable from never having
    # tried. So it is said once: an error repeated on every visit for the rest
    # of term is noise, and noise is how a real one comes to be ignored.
    seen = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    started_at = db.Column(db.DateTime, default=datetime.utcnow)
    finished_at = db.Column(db.DateTime, nullable=True)


@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))


def ensure_schema_columns():
    """Add synchronization columns to existing SQLite/Postgres databases safely."""
    migrations = {
        "user": {
            "trial_ends_at": "TIMESTAMP NULL",
            "paid_until": "TIMESTAMP NULL",
            "referral_code": "VARCHAR(12) DEFAULT ''",
            "referred_by": "VARCHAR(12) DEFAULT ''",
            "referral_months": "INTEGER DEFAULT 0",
            "referral_credited": "BOOLEAN DEFAULT FALSE",
            "trial_notice_sent": "VARCHAR(20) DEFAULT ''",
            "timezone": "VARCHAR(64) DEFAULT ''",
            "calendar_token": "VARCHAR(64) DEFAULT ''",
            # When the automatic sync last TRIED, as opposed to last
            # succeeded. Without it a failing feed retried on every page
            # load, for ever -- see should_auto_sync.
            "last_sync_attempt": "TIMESTAMP NULL",
            # When the announcement scan last SPENT quota. The scan costs a
            # Gemini call, and a student who opens the calendar ten times a day
            # must not cost ten of them.
            "announce_scan_at": "TIMESTAMP NULL",
            "tour_done": "BOOLEAN DEFAULT FALSE",
            "sync_status": "VARCHAR(30) DEFAULT 'never'",
            "sync_message": "TEXT DEFAULT 'Not synchronized yet.'",
            "extension_token": "VARCHAR(128) DEFAULT ''",
        },
        "synced_course": {
            "is_hidden": "BOOLEAN DEFAULT FALSE",
            "last_sync_ok": "BOOLEAN DEFAULT TRUE",
            "last_sync_error": "TEXT DEFAULT ''",
            "last_sync_items": "INTEGER DEFAULT 0",
            "last_sync_at": "TIMESTAMP NULL",
            "last_sync_state": "VARCHAR(20) DEFAULT 'never'",
        },
        "task": {
            "due_time": "VARCHAR(5) DEFAULT ''",
            "location": "VARCHAR(255) DEFAULT ''",
            "notes": "TEXT DEFAULT ''",
            "source_uid": "VARCHAR(255) DEFAULT ''",
            "source_hash": "VARCHAR(64) DEFAULT ''",
            "source_updated": "VARCHAR(80) DEFAULT ''",
            "sync_state": "VARCHAR(30) DEFAULT 'active'",
            "last_seen_sync": "VARCHAR(40) DEFAULT ''",
            "completed": "BOOLEAN DEFAULT FALSE",
            # The instant the LMS gave, so a date can be re-derived without
            # going back to the university. See _recompute_task_dates.
            "source_due_at": "VARCHAR(40) DEFAULT ''",
            # Existing rows get theirs on the next sync, the same way the
            # timezone repair works. There is nothing to back-fill from.
            "source_link": "TEXT DEFAULT ''",
            # Reminders. Without these two lines every query against Task
            # raises UndefinedColumn on Postgres -- the dashboard, the
            # calendar, the feed, the planner -- while SQLite carries on
            # locally, which is exactly how it reaches production unnoticed.
            "reminded_at": "TIMESTAMP NULL",
            "reminder_state": "VARCHAR(20) DEFAULT ''",
        },
        "course_content": {
            # Without this line the model has a column Postgres does not, and
            # EVERY query against CourseContent raises UndefinedColumn -- the
            # course workspace, the dashboard's Recent updates, the study
            # tools. `db.create_all()` creates missing TABLES and never adds a
            # column to one that already exists, which is the whole reason this
            # function exists. Existing rows default to "" and gain a real
            # extension on the next sync, the same as every other backfill here.
            "file_ext": "VARCHAR(12) DEFAULT ''",
            "stored_url": "TEXT DEFAULT ''",
        },
        "analysis_job": {
            # `analysis_job` is a NEW table, so `create_all()` builds it whole
            # wherever it does not exist yet -- which is production. This line
            # is for everywhere it DOES: a developer's database, and anyone
            # who ran the commit that added the table before the one that
            # added this column. Caught exactly that way rather than by
            # reading the rule, and the symptom was a plain
            # `no such column: seen` where Postgres would have taken down
            # every analysis instead.
            "seen": "BOOLEAN DEFAULT FALSE",
            "auto": "BOOLEAN DEFAULT FALSE",
        },
        "grade_entry": {
            "notes": "VARCHAR(255) DEFAULT ''",
            "missed": "BOOLEAN DEFAULT FALSE",
            # Provenance. Without these three lines EVERY query against
            # GradeEntry raises UndefinedColumn on Postgres -- the grade
            # calculator, the dashboard cards, the planner's at-risk check --
            # while SQLite carries on locally, which is exactly how that
            # reaches production unnoticed. `source` defaults to '' so every
            # row already in the database reads as typed, which is what it is.
            "source": "VARCHAR(20) DEFAULT ''",
            "lms_uid": "VARCHAR(255) DEFAULT ''",
            "posted_at": "TIMESTAMP NULL",
        },
        "synced_grade": {
            # A model's PROPOSAL for an item the string tiers could not place.
            # `synced_grade` exists in production already, so without this
            # line every query against it raises UndefinedColumn -- the grade
            # calculator's own marks panel, the mapping routes, every
            # component figure on a synced course -- while SQLite carries on
            # locally. Verified against an old-shaped table rather than read
            # off this rule.
            "suggested_to": "VARCHAR(255) DEFAULT ''",
        },
        "course_outline_profile": {
            "study_brief_json": "TEXT DEFAULT ''",
            "brief_built_at": "TIMESTAMP NULL",
        },
        "study_session": {
            "actual_minutes": "INTEGER DEFAULT 0",
            "completed_at": "TIMESTAMP NULL",
        },
        "study_preference": {
            "focus": "VARCHAR(20) DEFAULT 'all'",
            "focus_courses": "VARCHAR(400) DEFAULT ''",
        },
        "class_block": {
            # Biweekly labs. Existing rows default to 'weekly', which is what
            # they already meant.
            "repeat": "VARCHAR(16) DEFAULT 'weekly'",
            "anchor_date": "VARCHAR(10) DEFAULT ''",
        },
    }

    inspector = db.inspect(db.engine)
    for table_name, columns in migrations.items():
        existing = {column["name"] for column in inspector.get_columns(table_name)}
        for column_name, definition in columns.items():
            if column_name not in existing:
                db.session.execute(text(
                    f'ALTER TABLE "{table_name}" ADD COLUMN "{column_name}" {definition}'
                ))
    db.session.commit()


def grandfather_existing_accounts():
    """Anyone already using Nexora when access control shipped keeps it.

    Showing a paywall to the people who used it while it was free -- including
    the early testers who found the bugs -- would be a poor way to say thank
    you. They get a year; new signups get the month.
    """
    stamp = datetime.utcnow() + timedelta(days=GRANDFATHER_DAYS)
    granted = 0
    for user in User.query.filter(
            User.trial_ends_at.is_(None), User.paid_until.is_(None)).all():
        user.paid_until = stamp
        granted += 1
    if granted:
        db.session.commit()
        app.logger.info("Granted %s existing account(s) %s days of access.",
                        granted, GRANDFATHER_DAYS)


with app.app_context():
    db.create_all()
    ensure_schema_columns()
    grandfather_existing_accounts()


# ============================
# Access: one place that decides
# ============================
# Every gated route asks this and nothing else. Two screens disagreeing about
# whether someone has paid is the same class of bug as two screens disagreeing
# about whether they passed -- and here it costs money in both directions.


def _referral_code_for(user):
    """A short, unambiguous code. No 0/O/1/I, because it gets read aloud."""
    if user.referral_code:
        return user.referral_code
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    for _ in range(12):
        code = "".join(secrets.choice(alphabet) for _ in range(7))
        if not User.query.filter_by(referral_code=code).first():
            user.referral_code = code
            db.session.commit()
            return code
    return ""          # astronomically unlikely; the caller shows nothing


def _entitlement(user, now=None):
    """Is this account active today, and why.

    `state` is one of trial / paid / expired. `active` is the only thing a
    gate should branch on.
    """
    now = now or datetime.utcnow()
    paid_until = user.paid_until
    trial_ends = user.trial_ends_at

    # While Nexora is unlaunched nobody is behind a paywall, and this is the
    # only place that has to know. `_entitlement` is what every gate consults,
    # so answering here covers the decorator, the extension's inline check,
    # the Canvas path and the banner in one -- and it covers an account whose
    # trial ALREADY ran out, which a longer TRIAL_DAYS would not.
    if not BILLING_ENABLED:
        return {"active": True, "state": "free", "until": None, "days_left": None,
                "message": ""}

    if paid_until and paid_until > now:
        left = (paid_until - now).days
        return {"active": True, "state": "paid", "until": paid_until.date().isoformat(),
                "days_left": left,
                "message": f"Active until {paid_until.strftime('%d %b %Y')}."}
    if trial_ends and trial_ends > now:
        left = (trial_ends - now).days
        return {"active": True, "state": "trial", "until": trial_ends.date().isoformat(),
                "days_left": left,
                "message": (f"Free month — {left} day{'' if left == 1 else 's'} left."
                            if left else "Free month — last day.")}
    ended = paid_until or trial_ends
    return {"active": False, "state": "expired",
            "until": ended.date().isoformat() if ended else None, "days_left": 0,
            "message": ("Your free month has ended. Everything you have already imported "
                        "stays here to read; syncing and the AI features need a "
                        "subscription." if not paid_until else
                        "Your subscription has ended. Everything you have already imported "
                        "stays here to read.")}


def _start_trial(user):
    """Called once, at signup. Idempotent so a re-run cannot extend anyone."""
    if user.trial_ends_at or user.paid_until:
        return
    user.trial_ends_at = datetime.utcnow() + timedelta(days=TRIAL_DAYS)


def _grant_days(user, days):
    """Add time, from a referral or a payment, on top of whatever is left.

    Extends from the later of now and the current expiry, so crediting someone
    mid-trial adds a month rather than replacing the days they had.
    """
    now = datetime.utcnow()
    base = max([d for d in (user.paid_until, user.trial_ends_at, now) if d])
    user.paid_until = base + timedelta(days=days)


def _credit_referrer(user):
    """Pay the person who referred this student, once they actually use it.

    Deliberately not on signup: "a month for every email address you can think
    of" is the whole exploit. It fires the first time the referred account does
    real work, and only ever once.
    """
    if user.referral_credited or not user.referred_by:
        return
    referrer = User.query.filter_by(referral_code=user.referred_by).first()
    user.referral_credited = True          # set either way; one shot per account
    if not referrer or referrer.id == user.id:
        db.session.commit()
        return
    if (referrer.referral_months or 0) >= REFERRAL_MONTHS_MAX:
        db.session.commit()
        return
    referrer.referral_months = (referrer.referral_months or 0) + 1
    _grant_days(referrer, REFERRAL_MONTH_DAYS)
    db.session.add(AcademicUpdate(
        id=uuid4().hex, user_id=referrer.id, course_full="",
        update_type="referral",
        title="A friend started using Nexora — a free month is on your account",
        detail=f"{REFERRAL_MONTH_DAYS} days added. "
               f"{REFERRAL_MONTHS_MAX - referrer.referral_months} left to earn."))
    db.session.commit()


def requires_active(view):
    """Gate the things that cost money or reach the outside world.

    What stays available on an expired account, on purpose: reading everything
    already imported, entering marks by hand, exporting, and deleting the
    account. Taking away work a student has already done is how you get told
    about it publicly.
    """
    @wraps(view)
    def wrapper(*args, **kwargs):
        state = _entitlement(current_user)
        if state["active"]:
            return view(*args, **kwargs)
        return jsonify({
            "error": state["message"],
            "subscription_required": True,
            "state": state["state"],
            # Nothing here names a price until there is one to name.
            "price": PRICE_LABEL or None,
        }), 402
    return wrapper


@app.route("/api/plan")
@login_required
def plan_api():
    state = _entitlement(current_user)
    code = _referral_code_for(current_user)
    return jsonify({
        "ok": True, **state,
        "referral": {
            "code": code,
            "url": url_for("signup", ref=code, _external=True) if code else "",
            "earned": current_user.referral_months or 0,
            "max": REFERRAL_MONTHS_MAX,
            "days_per_referral": REFERRAL_MONTH_DAYS,
        },
        "price": PRICE_LABEL or None,
        "trial_days": TRIAL_DAYS,
    })




# ============================
# Task Load / Save helpers
# ============================
def _lms_link(url):
    """A link into the student's LMS, or "" if it cannot be trusted.

    Every one of these arrives as scraped or fed text -- the extension reads
    D2L's own item ids, Canvas hands over `html_url`, an ICS feed may carry a
    `URL:` property -- so none of it may reach an `href` unchecked:

    - Only http(s) survives. A `javascript:` URL rendered into an anchor is
      cross-site scripting on our own dashboard, delivered by the university
      page we scraped.
    - Userinfo is refused outright. `https://brightspace.example.ca@evil.tld/`
      reads as the university at a glance and resolves to evil.tld, which is
      the whole phishing trick.
    - There must be a host, so a relative or malformed URL is dropped rather
      than rendered as a link to nowhere.

    Nothing here is ever constructed by Nexora. If the source gave no link the
    answer is "", and the UI shows no button.
    """
    text = str(url or "").strip()
    if not text or len(text) > 4000:
        return ""
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return ""
    if parts.scheme.lower() not in {"http", "https"}:
        return ""
    if "@" in parts.netloc or not parts.hostname:
        return ""
    return _browsable_d2l(text)


# D2L's content API endpoint and D2L's own page for the same topic. Both ids come
# out of the URL the LMS itself gave us; neither is guessed.
_D2L_TOPIC_FILE = re.compile(
    r"^(https?://[^/]+)/d2l/api/le/[^/]+/(\d+)/content/topics/(\d+)/file/?$", re.I)


def _browsable_d2l(text):
    """Turn a D2L *API* content URL into the page a browser can actually open.

    The extension stored `/d2l/api/le/<ver>/<ou>/content/topics/<id>/file` as the
    item's link. That endpoint is for a fetch carrying the student's session from
    inside Brightspace; opening it as a top-level navigation answers
    `{ Errors: [ {Message: "Forbidden"} ] }` on a blank white page. Reported from
    a phone: every lecture link in Nexora did this.

    This is NOT Nexora inventing a link -- the rule that it never constructs one
    still holds. Host, org unit and topic id are all read back out of the URL the
    LMS supplied, and rewritten into D2L's own viewer route for that same topic.
    Anything that does not match is returned untouched.

    It runs inside `_lms_link`, which is the single gate every rendered link
    passes through, so rows imported before this shipped are fixed on read -- no
    re-sync and no extension update required.
    """
    m = _D2L_TOPIC_FILE.match(text)
    if not m:
        return text
    return "%s/d2l/le/content/%s/viewContent/%s/View" % (m.group(1), m.group(2), m.group(3))


# D2L's own viewer route, which is what a stale row renders as. Both ids are
# read back out of it; neither is guessed.
_D2L_VIEW_TOPIC = re.compile(
    r"^(https?://[^/]+)/d2l/le/content/(\d+)/viewContent/(\d+)/View/?$", re.I)

# What may become a download. Deliberately documents only.
#
# Measured against D2L's own `TypeIdentifier` across ten of one student's real
# courses, 210 topics: this set turned 83 File topics into downloads and
# **never once** turned a non-File into one -- 0 wrong out of 100 Links and
# ContentService topics, which is the property that matters, because
# DirectFileTopicDownload answers **403** for those and a link that 403s is
# worse than one that opens.
#
# `html` is excluded on purpose and is most of what it passes over (100 of the
# 127 File topics it declines): those are course pages -- an EHS training
# module, a welcome note -- and a student clicking one wants to read it, not
# save it. Video is excluded for the same reason: a recording is for watching.
_DOWNLOADABLE_EXT = {"pdf", "ppt", "pptx", "doc", "docx", "xls", "xlsx",
                     "zip", "txt", "csv", "rtf", "odt", "ods", "odp"}


def _d2l_download_href(url, file_ext):
    """A lecture link that saves the lecture, where the row proves it is a file.

    `_browsable_d2l` already turns D2L's content API endpoint into its viewer,
    which opens -- so the Forbidden page went away and the lecture still did not
    download. The download route exists (`DirectFileTopicDownload`, 200 with
    `Content-Disposition: attachment`) but is only valid for a FILE topic, and
    nothing on a stale row said which ones those were.

    `file_ext` is what says it. The extension has always sent it; the server
    dropped it until now. Anything without a document extension is left exactly
    as it was, so this can only ever add downloads and never break a link.
    """
    ext = str(file_ext or "").strip().lower().lstrip(".")
    if ext not in _DOWNLOADABLE_EXT:
        return url
    match = _D2L_VIEW_TOPIC.match(str(url or "").strip())
    if not match:
        return url
    return "%s/d2l/le/content/%s/topics/files/download/%s/DirectFileTopicDownload" % (
        match.group(1), match.group(2), match.group(3))


# The URL Nexora wrongly invented for an assignment folder, and which some
# rows were SCRAPED with before it was withdrawn. D2L's own Assignments list
# never links here and Carleton answers /d2l/error/404, so a stored one is
# always our own damage and never something the LMS gave us.
_D2L_DEAD_DROPBOX = re.compile(
    r"^(https?://[^/]+)/d2l/le/dropbox/(\d+)/(\d+)/View/?$", re.I)


def _d2l_repair_assignment_href(url):
    """Put a stored `/d2l/le/dropbox/<ou>/<db>/View` back to the real route.

    The rewrite that produced these ran at RENDER time, so removing it repairs
    every row whose stored URL was the scraped `folder_submit_files.d2l` --
    which is all of them on the published 3.5.1 extension. But the unreleased
    builds put the invented URL into the payload itself, so any row scraped by
    one of those is stored broken, and only a re-import would clear it.

    Reversing it costs nothing and needs no re-import. This is not guessing at
    the LMS: no D2L page links to this shape, so anything carrying it came
    from Nexora and we are undoing our own edit.
    """
    match = _D2L_DEAD_DROPBOX.match(str(url or "").strip())
    if not match:
        return url
    return ("%s/d2l/lms/dropbox/user/folder_submit_files.d2l"
            "?db=%s&grpid=0&isprv=0&bp=0&ou=%s"
            % (match.group(1), match.group(3), match.group(2)))




def content_href(url, file_ext=""):
    """The href for a CourseContent row: the LMS gate, plus our own uploads.

    The course workspace rendered `row.source_url` straight into an `href` --
    every lecture, resource, assignment and quiz on the page -- so the gate that
    exists to stop a scraped `javascript:` URL becoming cross-site scripting on
    our own page was never on that path at all. It is also why the D2L API links
    kept answering `{ Errors: [ {Message: "Forbidden"} ] }` after the rewrite
    shipped: the rewrite lives in `_lms_link`, and this page never called it.

    A file the student uploaded is stored as a relative `/static/nexora_uploads/`
    path, which `_lms_link` refuses for having no host -- correctly, since it
    cannot tell a relative LMS link from a broken one. Those are ours, served by
    us, so they are allowed through explicitly rather than by loosening the gate.
    """
    text = str(url or "").strip()
    if text.startswith("/static/nexora_uploads/"):
        return text
    # The gate runs FIRST and every rewrite second, over what the gate allowed
    # -- so a scraped `javascript:` URL can never reach a rewrite, and a rewrite
    # can only ever move a link that was already safe to render.
    safe = _d2l_repair_assignment_href(_lms_link(text))
    return _d2l_download_href(safe, file_ext)


app.jinja_env.filters["content_href"] = content_href


def task_to_dict(t):
    return {
        "id": t.id,
        "group_id": t.group_id,
        "title": t.title,
        "base_title": t.base_title,
        "course_full": t.course_full,
        "course_prefix": t.course_prefix,
        "due_raw": t.due_raw,
        "kind": t.kind,
        "is_deadline": t.is_deadline,
        "source": t.source,
        "created_at": t.created_at,
        "source_uid": t.source_uid or "",
        "source_hash": t.source_hash or "",
        "source_updated": t.source_updated or "",
        "sync_state": t.sync_state or "active",
        "last_seen_sync": t.last_seen_sync or "",
        "completed": bool(t.completed),
        "due_time": t.due_time or "",
        "location": t.location or "",
        "notes": t.notes or "",
        "source_link": t.source_link or "",
    }


def load_tasks():
    if not current_user.is_authenticated:
        return []

    # 'dismissed' is a student deleting something the LMS gave them. It is a
    # state rather than a row deletion because the next sync would otherwise
    # import it again and it would look like the delete had not worked.
    tasks = Task.query.filter_by(user_id=current_user.id).filter(
        (Task.sync_state.is_(None)) | (Task.sync_state != "dismissed")).all()
    return [task_to_dict(t) for t in tasks]


def add_task(task_data):
    task = Task(
        id=task_data.get("id") or uuid4().hex,
        user_id=current_user.id,
        group_id=task_data.get("group_id", ""),
        title=task_data.get("title", ""),
        base_title=task_data.get("base_title", ""),
        course_full=task_data.get("course_full", "OTHER"),
        course_prefix=task_data.get("course_prefix", "OTHER"),
        due_raw=task_data.get("due_raw", ""),
        kind=task_data.get("kind", "due"),
        is_deadline=task_data.get("is_deadline", True),
        source=task_data.get("source", "manual"),
        created_at=task_data.get("created_at", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        source_uid=task_data.get("source_uid", ""),
        source_hash=task_data.get("source_hash", ""),
        source_updated=task_data.get("source_updated", ""),
        sync_state=task_data.get("sync_state", "active"),
        last_seen_sync=task_data.get("last_seen_sync", ""),
        completed=task_data.get("completed", False),
    )

    db.session.add(task)
    db.session.commit()


def load_feed_url():
    if not current_user.is_authenticated:
        return ""
    return current_user.feed_url or ""


def save_feed_url(feed_url):
    current_user.feed_url = feed_url.strip()
    db.session.commit()


def load_last_sync():
    if not current_user.is_authenticated:
        return None
    return current_user.last_sync


def save_sync_result(status, message, successful=False):
    current_user.sync_status = status
    current_user.sync_message = message
    if successful:
        # utcnow, not now: every other writer of a timestamp in this app stores
        # UTC, and `local_stamp` converts on the way out. Mixing the two means a
        # sync time that is right or four hours wrong depending on which code
        # path wrote it.
        current_user.last_sync = datetime.utcnow()
    db.session.commit()


def _last_sync_seen(user=None):
    """When ANY source last synced successfully, and whether there is data.

    `User.last_sync` is written in exactly one place -- `save_sync_result` --
    which only the `.ics` calendar-feed paths call. The Chrome extension's
    `/api/sync/courses|content|grades` never touch it, and the Canvas token
    sync writes `CanvasAccount.last_sync`, a different column on a different
    table. The rail in `app_base.html` read `current_user.last_sync` alone, so
    every student who connected the way the product actually tells them to was
    shown "Not synced -- Nexora has no course data yet" on EVERY page, beside a
    dashboard listing their courses, with a link inviting them to connect
    again. The "37 courses in the extension, 11 on the dashboard" bug one
    screen over: one screen contradicting another about the same fact.

    Read rather than written, deliberately. Stamping `User.last_sync` from the
    extension would repair the rail and break two other things: it is the
    fallback `should_auto_sync` measures the feed interval from, and
    `sync_status`/`sync_message` beside it describe the FEED. It would also
    leave every existing account wrong until its next sync. Deriving it fixes
    every row already in the database, which is the `file_ext` and
    `_material_section` rule.

    `last_sync_at` is stamped on failure too (`_record_sync_failure`), so the
    success flag is what is filtered on -- the `last_sync_attempt` split. A
    `partial` sync sets `last_sync_ok` False on purpose: it kept what it had
    rather than replacing it, which is not a sync anyone should be told
    succeeded.
    """
    user = user or (current_user if current_user.is_authenticated else None)
    if user is None or not getattr(user, "id", None):
        return {"at": None, "courses": 0}
    cached = getattr(g, "_nexora_sync_seen", None)
    if cached is not None and cached.get("_uid") == user.id:
        return cached
    stamps = [getattr(user, "last_sync", None)]
    try:
        newest, courses = db.session.query(
            func.max(SyncedCourse.last_sync_at), func.count(SyncedCourse.id)
        ).filter(SyncedCourse.user_id == user.id,
                 SyncedCourse.last_sync_ok.is_(True)).first() or (None, 0)
        # The count above only sees courses whose last sync went well, and
        # "we hold your courses" is a different question from "the last sync
        # worked". A student whose feed broke this morning still has a term of
        # imported work and must not be told the app is empty.
        held = db.session.query(func.count(SyncedCourse.id)).filter(
            SyncedCourse.user_id == user.id).scalar() or 0
    except Exception:                                          # noqa: BLE001
        # The rail is chrome on every page in the app. It may never be the
        # reason a page 500s.
        app.logger.exception("Could not read the sync state for the rail")
        newest, courses, held = None, 0, 0
    stamps.append(newest)
    try:
        canvas = CanvasAccount.query.filter_by(user_id=user.id).first()
        if canvas is not None:
            stamps.append(canvas.last_sync)
    except Exception:                                          # noqa: BLE001
        pass
    real = [s for s in stamps if s]
    seen = {"_uid": user.id, "at": max(real) if real else None,
            "courses": max(int(held or 0), int(courses or 0))}
    g._nexora_sync_seen = seen
    return seen


# ============================
# Dates + labels
# ============================
def local_stamp(value, fmt="%b %d at %I:%M %p", user=None):
    """A stored UTC timestamp, rendered on the student's own clock.

    Every datetime column in this app holds UTC. Templates were calling
    `.strftime()` on them directly, so a sync that happened at 10:04 PM in
    Ottawa displayed as **2:04 AM** -- next to a line claiming it was the last
    sync, which reads as the app being a day out or simply broken.

    Same fault as the deadline dates, in a place nobody thought to look: a
    derived local value was never derived. See "Every date is the student's
    day, not UTC".
    """
    if not value:
        return ""
    zone = _user_zone(user if user is not None else
                      (current_user if current_user.is_authenticated else None))
    aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return aware.astimezone(zone).strftime(fmt)


# Registered so a template can never accidentally print a raw UTC datetime
# again: `{{ row.last_sync|local_stamp }}`.
app.jinja_env.filters["local_stamp"] = local_stamp


def _term_from_dates(dates):
    """Which academic term a course's own deadlines put it in.

    Brightspace does not always state a term -- and a student who connected
    only the calendar feed has deadlines and no course rows at all -- so a
    course with work in it was landing in "Other courses". The dashboard opens
    on the CURRENT term, so that hid exactly the courses the student is taking
    right now behind a picker, while old enrolments filled the page.

    Their work says which term it is: the same season rule as
    `_current_term_label`, over the dates already held. Most common wins, and a
    tie goes to the later term -- a course straddling December and January is
    the one starting, not the one ending. Returns "" when there is nothing to
    go on, because inventing a term is worse than admitting to none.
    """
    counts = {}
    for value in dates:
        day = parse_iso_date(value)
        if not day:
            continue
        season = ("Winter" if day.month <= 4 else
                  "Summer" if day.month <= 8 else "Fall")
        key = (season, day.year)
        counts[key] = counts.get(key, 0) + 1
    if not counts:
        return ""
    season, year = max(counts, key=lambda k: (counts[k], k[1],
                                              _TERM_RANK.get(k[0].lower(), 4)))
    return f"{season} {year}"


def _recompute_task_dates(user):
    """Re-derive every deadline's calendar day from the instant the LMS gave.

    This is what makes a timezone correction instant and free. Before
    `source_due_at` existed the day was the only thing stored, so a wrong zone
    left every date wrong and only a re-fetch from the university could repair
    it -- which meant telling students to go and press sync, for a mistake that
    was ours.

    Rows imported before that column existed have nothing to recompute from
    and are left alone; the next sync rewrites them.
    """
    zone = _user_zone(user)
    changed = 0
    rows = Task.query.filter_by(user_id=user.id).all()
    for row in rows:
        stamp = (row.source_due_at or "").strip()
        if not stamp:
            continue
        # A stamp stored without an offset came from a floating feed time and
        # is wall-clock; one with an offset is an instant.
        floating = "+" not in stamp[10:] and "-" not in stamp[10:] and not stamp.endswith("Z")
        fresh = local_date_iso(stamp, zone, naive_is_utc=not floating)
        fresh_time = local_time_label(stamp, zone, naive_is_utc=not floating)
        if fresh and (fresh != (row.due_raw or "") or fresh_time != (row.due_time or "")):
            row.due_raw = fresh
            row.due_time = fresh_time
            changed += 1
    if changed:
        db.session.commit()
    return changed


def _user_zone(user=None):
    """The student's timezone, falling back to the deployment's and then UTC.

    A wrong guess here dates a deadline wrongly, so there is no clever guessing:
    the browser reports its own IANA zone and that is what gets stored.
    """
    name = ""
    if user is not None:
        name = (getattr(user, "timezone", "") or "").strip()
    if not name:
        name = DEFAULT_TIMEZONE
    try:
        return ZoneInfo(name)
    except Exception:
        # An unknown zone name must never take a page down; UTC is what the app
        # did everywhere before this existed.
        return timezone.utc


def _student_now(user_or_id=None):
    """The current moment on the student's own clock.

    The planner took `date.today()` -- the server's date, which on Render is
    UTC. At 8 PM in Ottawa on a Tuesday, UTC is already Wednesday: the plan
    would start tomorrow, Tuesday's evening slots were simply gone, and
    `_close_off_yesterday` marked the untouched Tuesday blocks MISSED while the
    student still had the whole evening to do them. "Every date is the
    student's day, not UTC" -- the same lesson the deadlines learnt, in the one
    feature that is entirely about which day it is.
    """
    user = user_or_id
    if user is not None and not hasattr(user, "timezone"):
        user = User.query.get(user)
    return datetime.now(_user_zone(user))


def _student_today(user_or_id=None):
    return _student_now(user_or_id).date()


def _valid_timezone(name):
    name = str(name or "").strip()[:64]
    if not name:
        return ""
    try:
        ZoneInfo(name)
    except Exception:
        return ""
    return name


def local_date_iso(value, zone=None, naive_is_utc=True):
    """The calendar day a source timestamp falls on, in the student's zone.

    `2026-10-16T03:59:00Z` is Wednesday 15 October at 23:59 in Toronto, and
    dating it the 16th tells a student their work is due tomorrow when it is
    due tonight. A bare date with no time is already a calendar day and is
    passed straight through -- shifting it by an offset it never had would
    move every all-day event.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    cleaned = text.replace("Z", "+00:00")
    try:
        stamp = datetime.fromisoformat(cleaned)
    except ValueError:
        m = re.match(r"(\d{4}-\d{2}-\d{2})", text)
        return m.group(1) if m else ""
    if stamp.tzinfo is None:
        if not naive_is_utc:
            # A "floating" iCalendar time carries no zone and means local
            # wall-clock. Converting it from UTC pulled an early-morning
            # deadline back a day: 00:30 became 20:30 the previous evening.
            return stamp.date().isoformat()
        # The LMS APIs send UTC, and assuming local for those would shift a
        # correct date the wrong way.
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(zone or timezone.utc).date().isoformat()


def local_time_label(value, zone=None, naive_is_utc=True):
    """The clock time a deadline falls at, in the student's zone, as HH:MM.

    Shown on the calendar so a student can check Nexora against their LMS at a
    glance. A day that agrees but a time that does not is a bug worth seeing;
    silence is what let a whole term of dates be wrong by one day.
    """
    text = str(value or "").strip()
    if not text or re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return ""
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if stamp.tzinfo is None:
        if not naive_is_utc:
            return f"{stamp.hour:02d}:{stamp.minute:02d}"
        stamp = stamp.replace(tzinfo=timezone.utc)
    local = stamp.astimezone(zone or timezone.utc)
    return f"{local.hour:02d}:{local.minute:02d}"


def parse_iso_date(s):
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None


def pretty_date(iso):
    d = parse_iso_date(iso)
    return d.strftime("%b %d, %Y") if d else ""


def _today_for_request():
    """Today, on the clock of whoever is asking.

    `date.today()` is the SERVER's date, and on Render the server is UTC. For a
    student in Eastern that is already tomorrow from 8pm, so between 8pm and
    midnight -- which is exactly when someone opens Nexora to decide what to do
    tonight -- every countdown was a day out: work due tonight at 11:59 computed
    to -1 and rendered **Overdue**, and "due in 2 days" read as tomorrow.

    This is the bug CLAUDE.md calls the worst this project has had, surviving in
    the one place that measures a date rather than stores one. `local_date_iso`
    fixed what day a deadline falls on; nothing fixed what day it is NOW.

    Falls back to the server's date outside a request, or for an anonymous
    page, which is what the public reader and the .ics feed want anyway.
    """
    try:
        if current_user and current_user.is_authenticated:
            return _student_today(current_user)
    except Exception:
        pass
    return date.today()


def days_until(iso, today=None):
    d = parse_iso_date(iso)
    if not d:
        return None
    return (d - (today or _today_for_request())).days


def status_for(iso):
    dleft = days_until(iso)

    if dleft is None:
        return ("nodate", "No date")
    if dleft < 0:
        return ("overdue", "Overdue")
    if dleft == 0:
        return ("today", "Due today")
    if dleft <= 3:
        return ("panic", f"Due in {dleft} day" + ("s" if dleft != 1 else ""))
    if dleft <= 7:
        return ("soon", f"Due in {dleft} days")

    return ("later", f"Due in {dleft} days")


# ============================
# Course extraction
# ============================
COURSE_REGEX = re.compile(
    r"\b(ECOR|SYSC|MATH|PHYS|CHEM|STAT|ELEC|COMP|BIOL|PHIL|PSCI|CCDP|ARCC|ARCS|ARCU|ARTH|BUSI|CGSC|CLCV|CRCJ|ENGL|GEOG|HIST|LING|PHIL|PSYC|SOCI)\s*[-]?\s*(\d{4})([A-Z]?)\b",
    re.IGNORECASE,
)


def normalize_course(m):
    dept = (m.group(1) or "").upper()
    num = (m.group(2) or "").upper()
    suf = (m.group(3) or "").upper()
    return f"{dept}{num}{suf}"


def course_prefix(course_full):
    return course_full[:4].upper() if course_full and len(course_full) >= 4 else ""


def extract_course_from_text(text):
    if not text:
        return ""

    m = COURSE_REGEX.search(text)
    if not m:
        return ""

    return normalize_course(m)


def extract_course_from_event(event):
    title = (getattr(event, "name", "") or "").strip()
    desc = (getattr(event, "description", "") or "").strip()
    loc = (getattr(event, "location", "") or "").strip()
    uid = (getattr(event, "uid", "") or "").strip()

    cats = ""
    try:
        categories = getattr(event, "categories", None)
        if categories:
            cats = " ".join([str(x) for x in categories])
    except Exception:
        cats = ""

    blob = " ".join([title, desc, loc, uid, cats]).strip()
    return extract_course_from_text(blob)


# ============================
# Date extraction
# ============================
DATE_IN_TEXT_REGEX = re.compile(
    r"\b(?:Due|Deadline|Available|Availability Ends|Closes|Opens)\s*:\s*([A-Za-z]{3,9}\s+\d{1,2},\s+\d{4})\b",
    re.IGNORECASE,
)


def parse_month_day_year(s):
    for fmt in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def _ics_floating_uids(ics_text):
    """UIDs whose DTSTART carries no zone at all.

    The `ics` library parses a floating time and labels it UTC, so after
    parsing it is indistinguishable from a real `...Z`. The raw text is the
    only place the difference survives, so it is read once, here.
    """
    floating = set()
    uid = ""
    for line in str(ics_text or "").splitlines():
        stripped = line.strip()
        upper = stripped.upper()
        if upper.startswith("BEGIN:VEVENT"):
            uid = ""
        elif upper.startswith("UID:"):
            uid = stripped[4:].strip()
        elif upper.startswith("DTSTART"):
            head, _, value = stripped.partition(":")
            # Zoned if it ends in Z, names a TZID, or is a date-only VALUE=DATE
            # (which is a calendar day already and needs no shifting).
            if not value.strip().upper().endswith("Z") and "TZID" not in head.upper() \
                    and "VALUE=DATE" not in head.upper():
                if uid:
                    floating.add(uid)
                else:
                    floating.add(f"__line__{stripped}")
    return floating


def _ics_all_day_uids(ics_text):
    """UIDs whose DTSTART is a bare calendar day (`DTSTART;VALUE=DATE:20261007`).

    An all-day event is a DAY, not an instant, and must never be converted. The
    `ics` library hands it back as midnight UTC, which after parsing is
    indistinguishable from a real `...T000000Z` -- so, exactly like the floating
    case, the raw text is the only place the difference survives.

    This was the Oct 7 career fair showing as **Oct 6 at 20:00**: midnight UTC on
    the 7th is 20:00 Eastern on the 6th, so one missing check produced both a day
    that was wrong and a time that was never in the feed. `_ics_floating_uids`
    already said a VALUE=DATE "is a calendar day already and needs no shifting",
    but excluding it from `floating` sent it down the branch that shifts.
    """
    all_day = set()
    uid = ""
    for line in str(ics_text or "").splitlines():
        stripped = line.strip()
        upper = stripped.upper()
        if upper.startswith("BEGIN:VEVENT"):
            uid = ""
        elif upper.startswith("UID:"):
            uid = stripped[4:].strip()
        elif upper.startswith("DTSTART"):
            head, _, _value = stripped.partition(":")
            if "VALUE=DATE" in head.upper():
                all_day.add(uid if uid else f"__line__{stripped}")
    return all_day


def _event_source_stamp(event, floating=False):
    """The instant the feed gave, verbatim, for later re-derivation."""
    for attr in ("begin", "end"):
        try:
            moment = getattr(event, attr, None)
            if moment is None:
                continue
            stamp = getattr(moment, "datetime", None) or moment
            if isinstance(stamp, datetime):
                if floating:
                    # Store it without an offset, so re-deriving it later knows
                    # it was wall-clock rather than UTC.
                    return stamp.replace(tzinfo=None).isoformat()[:40]
                return stamp.isoformat()[:40]
        except Exception:
            continue
    return ""


def get_event_date_iso(event, zone=None, floating=False, all_day=False):
    """The calendar day this event falls on, in the student's timezone.

    `event.begin.date()` is the UTC day, and a Brightspace deadline of 11:59 PM
    Eastern is 03:59Z the next morning -- so every late-evening deadline, which
    is most of them, was dated a day late. A student reading that believes the
    work is due tomorrow when it is due tonight.
    """
    zone = zone or timezone.utc
    for attr in ("begin", "end"):
        try:
            moment = getattr(event, attr, None)
            if moment is None:
                continue
            stamp = getattr(moment, "datetime", None) or moment
            if isinstance(stamp, datetime):
                if floating or all_day:
                    # Wall-clock, or a bare calendar day: the day is what the
                    # feed wrote, unshifted. Applying an offset an all-day event
                    # never had is how Oct 7 became Oct 6.
                    return stamp.replace(tzinfo=None).date().isoformat()
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                return stamp.astimezone(zone).date().isoformat()
            d = moment.date() if hasattr(moment, "date") else None
            if isinstance(d, date):
                return d.isoformat()
        except Exception:
            continue

    desc = (getattr(event, "description", "") or "")
    m = DATE_IN_TEXT_REGEX.search(desc)
    if m:
        d = parse_month_day_year(m.group(1))
        if d:
            return d.isoformat()

    return ""


# ============================
# Kind detection
# ============================
JUNK_KEYWORDS = [
    "lecture",
    "lec",
    "office hour",
    "drop-in",
    "seminar",
    "class time",
    "zoom",
    "meeting",
]

ASSESSMENT_WORDS = [
    "assignment",
    "quiz",
    "midterm",
    "exam",
    "test",
    "lab",
    "report",
    "project",
    "tutorial",
]


def detect_kind(text):
    t = (text or "").lower()

    if any(w in t for w in JUNK_KEYWORDS):
        return "junk"

    if "availability ends" in t or "closes" in t or "close" in t:
        return "closes"
    if "available" in t or "opens" in t:
        return "opens"
    if "due" in t or "deadline" in t:
        return "due"

    if any(w in t for w in ASSESSMENT_WORDS):
        return "due"

    return "general"


# ============================
# Grouping helpers
# ============================
SUFFIX_PATTERNS = [
    r"\s*-\s*available\s*$",
    r"\s*-\s*due\s*$",
    r"\s*-\s*availability\s*ends\s*$",
    r"\s*\(\s*available\s*\)\s*$",
    r"\s*\(\s*due\s*\)\s*$",
    r"\s*\(\s*availability\s*ends\s*\)\s*$",
]


def base_title(title):
    s = (title or "").strip()
    s2 = s

    for pat in SUFFIX_PATTERNS:
        s2 = re.sub(pat, "", s2, flags=re.IGNORECASE)

    s2 = re.sub(r"\s+", " ", s2).strip()
    return s2 if s2 else s


def make_group_id(course_full, base):
    raw = f"{course_full.upper()}|{base.lower()}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:16]


# D2L gives an assignment and the folder you upload it to two ids and two
# titles, so they arrived as two deadlines: "Assignment 3: Gate-level
# implementation" beside "Assignment 3: Place to upload your solution". The
# student sees one piece of work twice and ticks off half of it.
#
# The phrases are deliberately UNMISTAKABLE, because the two failure modes are
# not symmetric. Too narrow leaves two cards, which is exactly what happens
# today. Too broad merges two real assessments and hides one behind the other,
# which is the worse half of the "delete acts on the group, not the row" rule.
# The bare word "submission" is therefore NOT here: "Assignment 8c Innovation
# Proposal - Final Submission" is a real Carleton deadline, reported as one.
_UPLOAD_COMPANION = re.compile(
    r"(place\s+to\s+upload|submit\s+here|submission\s+folder|dropbox\s+folder|"
    r"upload\s+(your|here|the)\b|hand\s*-?\s*in\s+here)", re.I)


def _dropbox_stem(title):
    """The work this title is the upload folder FOR, or "" if it is not one.

    "" also covers a companion with nothing in front of it ("Submit here"):
    there is no stem to match a sibling with, and folding it into a guess
    would attach a deadline to work it may have nothing to do with.
    """
    text = str(title or "").strip()
    match = _UPLOAD_COMPANION.search(text)
    if not match:
        return ""
    stem = re.sub(r"[\s:;,\-\u2013\u2014(\[]+$", "", text[:match.start()]).strip()
    return stem


def _stem_owns(stem, base):
    """Does `base` name the work `stem` is the upload folder for?

    A prefix match on a TOKEN boundary, so "Assignment 3" can never claim
    "Assignment 30" -- the whole risk in this fold is a stem that is also the
    start of something else.
    """
    s = re.sub(r"\s+", " ", str(stem or "")).strip().lower()
    b = re.sub(r"\s+", " ", str(base or "")).strip().lower()
    if not s or not b or not b.startswith(s):
        return False
    rest = b[len(s):]
    return rest == "" or not rest[0].isalnum()


def _sibling_base_for(stem, course_full, user_id, payload_bases=None):
    """The base_title of the ONE sibling this companion belongs to, or "".

    Ambiguity is left alone on purpose. Two siblings could own it, and picking
    one hides a real assessment behind another -- two cards is the lesser
    failure, and the one the student can already see and work around.

    The payload is searched before the database so a first sync folds in the
    same pass, rather than showing two cards until the next one.
    """
    if not stem:
        return ""
    found = {b for b in (payload_bases or ()) if _stem_owns(stem, b)}
    if not found:
        rows = Task.query.filter_by(user_id=user_id, course_full=course_full).all()
        found = {(t.base_title or t.title or "") for t in rows
                 if not _dropbox_stem(t.title or "")
                 and _stem_owns(stem, t.base_title or t.title or "")}
    return found.pop() if len(found) == 1 else ""


# ============================
# Convert raw tasks to grouped cards
# ============================
def build_grouped_cards(raw_tasks, completed=False):
    """Group task rows into cards. `completed=True` builds the OTHER list --
    the things a student has ticked off -- which used to exist nowhere: a
    completed task was dropped before any view was built, a sync never
    un-completes one, and the undo toast lasts nine seconds. One wrong click
    after that and the deadline was gone from Nexora for good."""
    grouped = {}

    for t in raw_tasks:
        if t.get("kind") == "junk" or bool(t.get("completed")) != completed:
            continue

        course_full = (t.get("course_full") or "OTHER").strip().upper() or "OTHER"
        cprefix = t.get("course_prefix") or ("OTHER" if course_full == "OTHER" else course_prefix(course_full))

        base = t.get("base_title") or base_title(t.get("title", ""))
        gid = t.get("group_id") or make_group_id(course_full, base)

        if gid not in grouped:
            grouped[gid] = {
                "group_id": gid,
                "title": base,
                "course_full": course_full,
                "course_prefix": cprefix,
                "opens_raw": "",
                "due_raw": "",
                "closes_raw": "",
                "main_due_raw": "",
                "is_deadline": True,
                "source": t.get("source", "ics"),
                # What a calendar entry needs to be editable: which rows it is
                # made of, and the detail a student typed onto it.
                "task_ids": [],
                "kind": t.get("kind", "due"),
                "due_time": "",
                "location": "",
                "notes": "",
                "source_link": "",
            }

        g = grouped[gid]
        k = t.get("kind", "general")
        d = t.get("due_raw", "")
        g["task_ids"].append(t.get("id", ""))
        if t.get("due_time") and not g["due_time"]: g["due_time"] = t["due_time"]
        if t.get("location") and not g["location"]: g["location"] = t["location"]
        if t.get("notes") and not g["notes"]: g["notes"] = t["notes"]
        # A group is one card built from several rows -- opens, due, closes --
        # and only some of them carry the link. First one wins.
        if t.get("source_link") and not g["source_link"]: g["source_link"] = t["source_link"]

        if k == "opens" and d:
            if (not g["opens_raw"]) or (d < g["opens_raw"]):
                g["opens_raw"] = d
        elif k == "closes" and d:
            if (not g["closes_raw"]) or (d < g["closes_raw"]):
                g["closes_raw"] = d
        elif d:
            # 'due' and anything the student created ('exam', 'event'). A kind
            # that fell through here used to leave main_due_raw empty, so a
            # midterm someone added by hand never landed on a day at all.
            g["kind"] = k
            if (not g["due_raw"]) or (d < g["due_raw"]):
                g["due_raw"] = d

    for g in grouped.values():
        if g["due_raw"]:
            g["main_due_raw"] = g["due_raw"]
        elif g["closes_raw"]:
            g["main_due_raw"] = g["closes_raw"]
        elif g["opens_raw"]:
            g["main_due_raw"] = g["opens_raw"]
        else:
            g["main_due_raw"] = ""

    return list(grouped.values())


# ============================
# UI buckets
# ============================
def decorate_card(c):
    """Add the display fields every template reads off a card.

    This used to live inside group_for_ui, so only cards that went through the
    bucketing had status_label/main_due_pretty. The dashboard builds a second,
    unbucketed list for its course cards and deadline rail, which is why every
    course read "No date" and every deadline pill was empty regardless of the
    dates actually in the database."""
    status, label = status_for(c.get("main_due_raw", ""))
    c2 = dict(c)

    c2["status"] = status
    c2["status_label"] = label
    c2["main_due_pretty"] = pretty_date(c.get("main_due_raw", ""))
    c2["due_pretty"] = pretty_date(c.get("due_raw", ""))
    c2["opens_pretty"] = pretty_date(c.get("opens_raw", ""))
    c2["closes_pretty"] = pretty_date(c.get("closes_raw", ""))

    has_due = bool(c.get("due_raw"))

    if has_due:
        c2["show_opens"] = False
        c2["show_closes"] = False
    else:
        main = c.get("main_due_raw", "")
        c2["show_opens"] = bool(c.get("opens_raw")) and (c.get("opens_raw") != main)
        c2["show_closes"] = bool(c.get("closes_raw")) and (c.get("closes_raw") != main)

    return c2


def group_for_ui(cards):
    groups = {"overdue": [], "today": [], "panic": [], "soon": [], "later": [], "nodate": []}

    for c in cards:
        c2 = decorate_card(c)
        groups[c2["status"]].append(c2)

    return groups


def sort_cards(cards):
    def key(c):
        d = parse_iso_date(c.get("main_due_raw", ""))
        if d is None:
            return (1, date.max, (c.get("title") or "").lower())
        return (0, d, (c.get("title") or "").lower())

    return sorted(cards, key=key)


def view_filter(cards, view):
    def is_archived(c):
        dleft = days_until(c.get("main_due_raw", ""))
        return dleft is not None and dleft < -7

    if view == "archive":
        return [c for c in cards if is_archived(c)]

    cards = [c for c in cards if not is_archived(c)]

    if view == "today":
        out = []
        for c in cards:
            dleft = days_until(c.get("main_due_raw", ""))
            if dleft is None or dleft <= 0:
                out.append(c)
        return out

    if view == "week":
        out = []
        for c in cards:
            dleft = days_until(c.get("main_due_raw", ""))
            if dleft is None:
                continue
            if dleft <= 7:
                out.append(c)
        return out

    return cards


def apply_filters(cards, course_filter, deadlines_only):
    out = cards

    if course_filter and course_filter != "all":
        cf = course_filter.strip().upper()

        if len(cf) == 4 and cf.isalpha():
            out = [c for c in out if (c.get("course_prefix") or "").upper() == cf]
        else:
            out = [c for c in out if (c.get("course_full") or "").upper() == cf]

    if deadlines_only == "no":
        out = []

    return out


def get_course_options(raw_tasks):
    prefixes = sorted({
        t.get("course_prefix")
        for t in raw_tasks
        if t.get("course_prefix") and t.get("course_prefix") != "OTHER"
    })

    fulls = sorted({
        t.get("course_full")
        for t in raw_tasks
        if t.get("course_full") and t.get("course_full") != "OTHER"
    })

    has_other = any(t.get("course_full") == "OTHER" for t in raw_tasks)

    if has_other:
        prefixes.append("OTHER")

    return prefixes, fulls


# ============================
# ICS ingestion
# ============================
def _event_updated_text(event):
    for attr in ("last_modified", "created"): 
        try:
            value = getattr(event, attr, None)
            if value:
                return str(value)
        except Exception:
            pass
    return ""


def _event_uid(event, course_full, title, kind):
    uid = (getattr(event, "uid", "") or "").strip()
    if uid:
        return uid[:255]
    raw = f"{course_full}|{base_title(title)}|{kind}".lower().encode("utf-8")
    return "fallback-" + hashlib.sha1(raw).hexdigest()


def _event_hash(event, title, due_raw, course_full, kind):
    description = (getattr(event, "description", "") or "").strip()
    location = (getattr(event, "location", "") or "").strip()
    updated = _event_updated_text(event)
    raw = json.dumps({
        "title": title,
        "description": description,
        "location": location,
        "due": due_raw,
        "course": course_full,
        "kind": kind,
        "updated": updated,
    }, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def import_calendar_string(ics_text, mark_missing=True):
    """Upsert a full Brightspace feed and return detailed synchronization counts."""
    cal = Calendar(ics_text)
    now_text = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cutoff = date.today() - timedelta(days=7)

    existing = Task.query.filter_by(user_id=current_user.id, source="ics").all()
    existing_by_uid = {t.source_uid: t for t in existing if t.source_uid}
    seen_uids = set()
    counts = {"added": 0, "updated": 0, "unchanged": 0, "removed": 0, "ignored": 0}

    feed_zone = _user_zone(current_user)
    floating_uids = _ics_floating_uids(ics_text)
    all_day_uids = _ics_all_day_uids(ics_text)
    # The same fold the extension path does, built the same way. Two sibling
    # paths reading one payload differently is how every deadline once landed
    # under OTHER.
    feed_bases = {}
    for _ev in cal.events:
        _t = (getattr(_ev, "name", "") or "").strip()
        if not _t or _dropbox_stem(_t):
            continue
        feed_bases.setdefault(extract_course_from_event(_ev) or "OTHER",
                              set()).add(base_title(_t))

    for event in cal.events:
        title = (getattr(event, "name", "") or "").strip()
        if not title:
            counts["ignored"] += 1
            continue

        desc = (getattr(event, "description", "") or "")
        kind = detect_kind(title + " " + desc)
        if kind == "junk":
            counts["ignored"] += 1
            continue

        uid_text = getattr(event, "uid", "")
        is_floating = bool(uid_text and uid_text in floating_uids)
        is_all_day = bool(uid_text and uid_text in all_day_uids)
        due_raw = get_event_date_iso(event, feed_zone, floating=is_floating,
                                     all_day=is_all_day)
        source_stamp = _event_source_stamp(event, floating=is_floating or is_all_day)
        # An all-day event has no clock time. Deriving one from midnight gave
        # "20:00" on a career fair the feed only ever stated a DAY for, which
        # reads as a real start time and is not one.
        due_time_label = ("" if is_all_day else
                          local_time_label(source_stamp, feed_zone,
                                           naive_is_utc=not is_floating))
        due_date = parse_iso_date(due_raw)
        if not due_raw or (due_date and due_date < cutoff):
            counts["ignored"] += 1
            continue

        course_full = extract_course_from_event(event) or "OTHER"
        cprefix = "OTHER" if course_full == "OTHER" else course_prefix(course_full)
        base = base_title(title)
        _sibling = _sibling_base_for(_dropbox_stem(title), course_full,
                                     current_user.id, feed_bases.get(course_full))
        if _sibling:
            base = _sibling
        gid = make_group_id(course_full, base)
        source_uid = _event_uid(event, course_full, title, kind)
        source_hash = _event_hash(event, title, due_raw, course_full, kind)
        source_updated = _event_updated_text(event)
        # Brightspace does not always write one, and a feed that omits it is
        # not a fault -- the card simply gets no link.
        event_link = _lms_link(getattr(event, "url", ""))
        seen_uids.add(source_uid)

        task = existing_by_uid.get(source_uid)
        if task and task.sync_state == "dismissed":
            # Deleted on purpose. Re-importing it would undo the student's
            # decision every time the feed refreshed.
            counts["unchanged"] += 1
            continue
        if task:
            changed = task.source_hash != source_hash or task.sync_state != "active"
            task.group_id = gid
            task.title = title
            task.base_title = base
            task.course_full = course_full
            task.course_prefix = cprefix
            task.due_raw = due_raw
            task.source_due_at = source_stamp
            # The clock time, so the student can check Nexora against their LMS
            # rather than taking the day on trust.
            task.due_time = due_time_label
            task.kind = kind
            task.is_deadline = True
            task.source_hash = source_hash
            task.source_updated = source_updated
            task.source_link = event_link
            task.sync_state = "active"
            task.last_seen_sync = now_text
            counts["updated" if changed else "unchanged"] += 1
        else:
            task = Task(
                id=uuid4().hex, user_id=current_user.id, group_id=gid, title=title,
                base_title=base, course_full=course_full, course_prefix=cprefix,
                due_raw=due_raw, source_due_at=source_stamp,
                due_time=due_time_label,
                kind=kind, is_deadline=True, source="ics", source_link=event_link,
                created_at=now_text, source_uid=source_uid, source_hash=source_hash,
                source_updated=source_updated, sync_state="active", last_seen_sync=now_text,
            )
            db.session.add(task)
            existing_by_uid[source_uid] = task
            counts["added"] += 1

    if mark_missing:
        for task in existing:
            task_date = parse_iso_date(task.due_raw)
            if task.source_uid and task.source_uid not in seen_uids and (not task_date or task_date >= cutoff):
                db.session.delete(task)
                counts["removed"] += 1

    db.session.commit()
    return counts


def validate_feed_url(feed_url):
    try:
        parsed = urllib.parse.urlparse(feed_url.strip())
    except Exception:
        return False
    return parsed.scheme == "https" and parsed.hostname == "brightspace.carleton.ca"


def fetch_feed_ics(feed_url):
    if not validate_feed_url(feed_url):
        raise ValueError("Use the HTTPS calendar subscription link from Carleton Brightspace.")

    req = urllib.request.Request(feed_url, headers={"User-Agent": "NexoraSync/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = resp.read()

    text_data = data.decode("utf-8", errors="ignore")
    if "BEGIN:VCALENDAR" not in text_data:
        raise ValueError("Brightspace did not return a valid calendar feed.")
    return text_data


def should_auto_sync():
    """Whether to try the calendar feed on this page load.

    Gated on the last ATTEMPT, not the last success. It used to read
    `last_sync`, which `save_sync_result` only advances when the sync works --
    so a feed answering 403, which is what an expired Brightspace token does,
    retried on EVERY page load for ever. Every dashboard render then waited on
    a network call that could not succeed, and the university was hit once per
    page view. Seen in the local log: seven failures in two minutes of
    ordinary browsing.

    `utcnow`, not `now`: `last_sync` is written with `datetime.utcnow()`, and
    comparing it against local time is harmless only on a server that is
    already UTC. The same mistake was found and fixed in the writer; it was
    still here in the reader.
    """
    if not getattr(current_user, "is_authenticated", False):
        return False
    last_try = getattr(current_user, "last_sync_attempt", None) or load_last_sync()
    return last_try is None or datetime.utcnow() - last_try >= timedelta(minutes=AUTO_SYNC_MINUTES)


def perform_feed_sync():
    feed_url = load_feed_url()
    if not feed_url:
        raise ValueError("Connect your Brightspace calendar feed first.")

    ics_text = fetch_feed_ics(feed_url)
    counts = import_calendar_string(ics_text, mark_missing=True)
    summary = (
        f"Sync complete: {counts['added']} added, {counts['updated']} updated, "
        f"{counts['removed']} removed, {counts['unchanged']} unchanged."
    )
    save_sync_result("success", summary, successful=True)
    return counts, summary


def auto_sync_if_needed():
    """Run the feed sync if one is due, and say which of the three happened.

    `ran` and `ok` are separate on purpose. This returned a bare `None` for
    both "nothing was due" and "it tried and failed", which is the mistake
    `_evaluate_pass_rules` is a whole section of CLAUDE.md about: an answer
    that cannot be given and a bad answer are not the same fact. Here it means
    a student whose Brightspace token has expired cannot be told apart from one
    who simply synced ten minutes ago -- and the first of those needs telling.
    """
    if not load_feed_url() or not should_auto_sync():
        return {"ran": False, "ok": True, "counts": {}}
    # Stamped BEFORE the attempt and committed now, so a feed that times out
    # still backs off -- the except below may never be reached.
    current_user.last_sync_attempt = datetime.utcnow()
    db.session.commit()
    try:
        counts, _ = perform_feed_sync()
        return {"ran": True, "ok": True, "counts": counts}
    except Exception as exc:
        app.logger.warning("Automatic Brightspace sync failed: %s", exc)
        save_sync_result("error", f"Automatic sync failed: {exc}", successful=False)
        return {"ran": True, "ok": False, "counts": {}}


# ============================
# ROUTES
# ============================
@app.route("/")
def landing():
    # The page quotes the trial length and the corpus size. Both are facts that
    # move, and this is the most-read public page on the site, so it must never
    # carry a hardcoded number that has quietly stopped being true. "Free while
    # you study. No card." shipped for one deploy after the trial went live,
    # which reads as a promise of permanent free access.
    return render_template("landing.html")




def _gemini_model_candidates(vision=False, reasoning=False):
    """Return resilient Gemini model candidates, newest stable first.

    Environment values are honored first, but the app always includes current
    stable fallbacks so a retired/blocked model ID cannot break uploads.
    """
    env_names = []
    if vision:
        env_names.append(os.environ.get("GEMINI_VISION_MODEL", "").strip())
    env_names.extend([
        os.environ.get("GEMINI_MODEL", "").strip(),
        os.environ.get("GEMINI_FALLBACK_MODEL", "").strip(),
    ])
    # Ordered by MEASURED availability on the current key, newest first among
    # equals -- not by version number alone. Probed 2026-09-05, three passes:
    # 3.7-flash answered every time in about a second; 3.6-flash, which used to
    # lead this list, answered 429 on two of three; 3.8-flash answered 503 on
    # every attempt after the first and cost 6-12s each time before falling
    # through. Both Pro candidates 429 on every call, so the reasoning chain
    # lands here in practice, and whichever model leads this list is the one
    # that reads a student's outline.
    #
    # That mattered more than it looks: with 3.6 quota-exhausted the chain fell
    # all the way to gemini-3.5-flash-lite, and flash-lite is the model that
    # drops selection_rules on a multi-option outline (see the corpus note in
    # CLAUDE.md). The eval was failing on the weakest model in the list purely
    # because the two above it were unavailable.
    # Re-probed 2026-10-09 -- three text passes and two vision passes, on the
    # live key, against a real screenshot. The September order had
    # gemini-3.7-flash leading, and it now answers NOTHING:
    #
    #   model                     text (3)        vision (2)   fastest OK
    #   gemini-3.7-flash          timeout,503,503 timeout,503  never
    #   gemini-3.8-flash          503,200,503     timeout,x2   4.0s text only
    #   gemini-3.6-flash          200,200,503     503,200      1.1s / 9.1s
    #   gemini-3.5-flash-lite     200,200,200     200,200      0.4s / 1.8s
    #   gemini-flash-lite-latest  200,200,200     200,200      0.5s / 2.5s
    #   gemini-flash-latest       200,200,503     200,200      4.0s / 13.2s
    #   gemini-3.1-flash-lite     503,200,200     200,200      6.4s / 9.4s
    #
    # So the two models at the front of the chain were costing every call the
    # price of a timeout and a 503 before anything answered -- about seventy
    # seconds on the vision path. They are now last: kept, because availability
    # moves and they may come back, but never paid for first.
    #
    # Capability still leads where it survives. 3.6-flash answers two text calls
    # in three and is the strongest that does, so it stays in front of
    # flash-lite, which is the model documented as dropping selection_rules on a
    # multi-option outline. Ordering purely by uptime would put the weakest model
    # first on the one task where reasoning decides a student's grade.
    defaults = [
        "gemini-3.6-flash",
        "gemini-flash-latest",
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
        "gemini-flash-lite-latest",
        "gemini-3.1-flash-lite",
        "gemini-3.7-flash",
    ]
    if vision:
        # 3.8-flash timed out on BOTH vision passes while answering text once in
        # three, so one order cannot serve both. Reading an image is closer to
        # transcription than reasoning, and flash-lite transcribed a real
        # timetable completely in 1.8s, so it sits second rather than last.
        defaults = [
            "gemini-3.6-flash",
            "gemini-3.5-flash-lite",
            "gemini-flash-lite-latest",
            "gemini-flash-latest",
            "gemini-3.1-flash-lite",
            "gemini-3.8-flash",
            "gemini-3.7-flash",
        ]
    if reasoning:
        # Outline analysis is the one task where reasoning quality decides
        # whether a student is shown a correct grade. Prefer Pro-tier models
        # and fall back to flash only if the key cannot serve them at all.
        env_reasoning = os.environ.get("GEMINI_REASONING_MODEL", "").strip()
        # "gemini-3.6-pro" is not a real model ID -- it 404s on every call and
        # silently dropped outline analysis down to flash, defeating the whole
        # point of this branch. Only IDs the API actually serves belong here.
        defaults = [m for m in [
            env_reasoning,
            "gemini-pro-latest",
            "gemini-3.1-pro-preview",
        ] if m] + defaults
    result = []
    for model in [*env_names, *defaults]:
        model = (model or "").strip()
        if model and model not in result:
            result.append(model)
    return result


# A model that just answered 429 will answer 429 again, and on a free key the
# Pro-tier candidates do so on every single call. Remembering that for a few
# minutes stops each request paying the same toll, which matters most precisely
# when quota is short. Kept in memory deliberately: it is a hint, not state
# worth a database round trip, and each worker learns it within one request.
_QUOTA_COOLDOWN_SECONDS = 600
_MISSING_MODEL_COOLDOWN_SECONDS = 86400
# 503 is "overloaded", which is usually transient but can persist for a while:
# gemini-3.8-flash answered 503 on every probe, and each attempt burned 6-12
# seconds before the chain moved on. Retrying it once is right; retrying it on
# every call for the next minute is 20 wasted seconds per analysis on a path
# that already takes 37. Much shorter than the quota cooldown, because unlike
# quota this really does clear on its own.
_OVERLOADED_COOLDOWN_SECONDS = 120
_gemini_model_cooldowns = {}
_gemini_cooldown_lock = threading.Lock()


def _looks_like_quota_error(exc):
    """Tell 'we are out of quota' apart from 'something broke'.

    They need different words: one is a wait, the other is a fault, and telling
    a student to try again in a few minutes when the daily quota is gone just
    makes them try again in a few minutes.
    """
    text = str(exc or "")
    return "429" in text or "quota" in text.lower() or "rate limit" in text.lower()


def _fallback_is_usable(parsed):
    """Is the deterministic parse complete enough to put in front of a student?

    Weights that do not add up are the tell. A parse with no components at all,
    or one whose total is nowhere near 100, has not understood the outline --
    presenting it as a policy to confirm invites the student to accept a grading
    scheme that will quietly mis-state their grade all term.
    """
    if not isinstance(parsed, dict):
        return False
    if parsed.get('grading_options'):
        return True
    components = [c for c in (parsed.get('components') or []) if isinstance(c, dict)]
    if not components:
        return False
    total = sum(float(c.get('weight') or 0) for c in components)
    return 90.0 <= total <= 110.0


def _mark_gemini_model_unavailable(model, seconds):
    with _gemini_cooldown_lock:
        _gemini_model_cooldowns[model] = time.time() + seconds


def _usable_gemini_models(models):
    """Drop candidates known to be unavailable, unless that would leave none.

    Falling back to the full list when everything is cooling down matters: a
    cooldown is a guess, and a wrong guess must never be the reason a student
    gets no analysis at all.
    """
    now = time.time()
    with _gemini_cooldown_lock:
        usable = [m for m in models if _gemini_model_cooldowns.get(m, 0) <= now]
    return usable or list(models)


def _gemini_http_detail(exc):
    try:
        raw = exc.read().decode("utf-8", "replace")
        payload = json.loads(raw)
        message = (((payload.get("error") or {}).get("message")) or raw).strip()
    except Exception:
        message = str(exc)
    return re.sub(r"\s+", " ", message)[:500]


# Model orders for work that is not the outline pipeline. Measured 2026-09-14
# on a 1,500-word lecture summary, live key:
#
#   the default chain, as a student experiences it     46.8s
#   gemini-3.7-flash (first in that chain)              503, then a retry, then parked
#   gemini-3.6-flash, default thinking                  10.8s  -- 1,241 tokens of thinking
#   gemini-3.6-flash, thinkingLevel "low"                5.0s  -- same eight concepts
#   gemini-3.5-flash-lite                                2.5s  -- same eight concepts
#
# Thinking is the right tool for reading a grading policy and the wrong one for
# "summarise this lecture": it bought nothing visible and cost most of the
# wait. So a summary, a set of flashcards or a tutor answer starts from the
# models that answer in seconds, and the outline pipeline keeps the reasoning
# chain it was built on. `_usable_gemini_models` still skips anything parked.
_FAST_MODELS = ["gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-flash-lite-latest",
                "gemini-3.7-flash", "gemini-3.1-flash-lite", "gemini-flash-latest"]
_QUICK_MODELS = ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.7-flash",
                 "gemini-flash-lite-latest", "gemini-flash-latest"]
# Only the models that accept it. Sending thinkingConfig to one that does not
# is a 400, which reads as the model failing and burns a retry.
_THINKING_LEVEL_MODELS = re.compile(r"^gemini-3\.\d+-flash$")


def _gemini_json(system_prompt, user_prompt, max_tokens=4096, temperature=0.2, reasoning=False, used_model=None, mode=None):
    """Call Gemini for strict JSON with retries and a model fallback on transient 5xx errors.

    `mode` is None for the outline pipeline and anything else that needs the
    reasoning chain; "fast" starts from flash-lite (summaries, flashcards,
    quizzes -- 2-3s); "quick" starts from 3.6-flash with low thinking (the
    tutor -- ~5s, a little more reasoning). See _FAST_MODELS.
    """
    api_key = (os.environ.get("GEMINI_API_KEY", "").strip() or os.environ.get("GOOGLE_API_KEY", "").strip())
    if not api_key:
        raise RuntimeError("Gemini is not configured")
    if mode == "fast":
        models = _usable_gemini_models(list(_FAST_MODELS))
    elif mode == "quick":
        models = _usable_gemini_models(list(_QUICK_MODELS))
    else:
        models = _usable_gemini_models(_gemini_model_candidates(vision=False, reasoning=reasoning))
    body = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
            "responseMimeType": "application/json",
        },
    }
    last_error = None
    for model in models:
        endpoint = ("https://generativelanguage.googleapis.com/v1beta/models/" + urllib.parse.quote(model, safe='') + ":generateContent?key=" + urllib.parse.quote(api_key, safe=''))
        # Structured JSON responses of this size normally return in a few
        # seconds. A 90s timeout x 3 attempts x 5 model candidates gave a
        # worst-case of ~22 minutes for a SINGLE call in this pipeline, which
        # runs 3 of these sequentially -- easily explaining multi-minute
        # stalls on any transient rate limit or slow model. Tightening this
        # only shrinks the failure-path ceiling; a normal successful call
        # still returns immediately regardless of the timeout value.
        for attempt in range(2):
            try:
                # Thinking models bill internal reasoning against
                # maxOutputTokens, so a reply can be cut off before the JSON
                # closes. Retry with a larger budget instead of replaying the
                # same one that already ran out.
                if mode and _THINKING_LEVEL_MODELS.match(model):
                    body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": "low"}
                else:
                    body["generationConfig"].pop("thinkingConfig", None)
                body["generationConfig"]["maxOutputTokens"] = (
                    max_tokens if attempt == 0 else max(max_tokens * 2, 8192)
                )
                req = urllib.request.Request(endpoint, data=json.dumps(body).encode('utf-8'), headers={"Content-Type":"application/json"}, method='POST')
                with urllib.request.urlopen(req, timeout=30) as response:
                    result = json.loads(response.read().decode('utf-8'))
                candidate = (result.get('candidates') or [{}])[0]
                parts = (((candidate.get('content') or {}).get('parts')) or [])
                text_value = "\n".join(p.get('text','') for p in parts if isinstance(p,dict)).strip()
                if candidate.get('finishReason') == 'MAX_TOKENS':
                    raise ValueError('response truncated before the JSON closed')
                if not text_value:
                    raise ValueError('Gemini returned no JSON')
                text_value = re.sub(r'^```(?:json)?\s*|\s*```$', '', text_value, flags=re.I|re.S).strip()
                if isinstance(used_model, list):
                    used_model.append(model)
                return json.loads(text_value)
            except urllib.error.HTTPError as exc:
                detail = _gemini_http_detail(exc)
                last_error = RuntimeError(f"{model}: HTTP {exc.code}: {detail}")
                if exc.code == 429:
                    # Quota, not a blip. Retrying the same model 1.5s later spends
                    # another request to be told the same thing, and on a free key
                    # the Pro candidates 429 on every call -- roughly eight doomed
                    # requests per outline analysis, against the very quota the
                    # rest of the pipeline needs. Park the model and move on.
                    _mark_gemini_model_unavailable(model, _QUOTA_COOLDOWN_SECONDS)
                    break
                if exc.code == 404:
                    # This id is not served for this key at all; nothing will
                    # change within the life of the process.
                    _mark_gemini_model_unavailable(model, _MISSING_MODEL_COOLDOWN_SECONDS)
                    break
                if exc.code in (500, 502, 503, 504) and attempt < 1:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                if exc.code in (500, 502, 503, 504):
                    # Retried and still overloaded. Park it briefly so the next
                    # request does not pay the same wait to learn the same
                    # thing; _usable_gemini_models un-parks everything if the
                    # whole list ends up cold, so this can never be the reason
                    # a student gets nothing.
                    _mark_gemini_model_unavailable(model, _OVERLOADED_COOLDOWN_SECONDS)
                    break
                # 400/403/404 usually means this specific model is unavailable
                # for the current project/key. Move on to the next candidate.
                break
            except (urllib.error.URLError, TimeoutError) as exc:
                last_error = exc
                if attempt < 1:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break
            except ValueError as exc:
                # Covers JSONDecodeError plus the truncated/empty cases above.
                # These used to escape the loop entirely, so one malformed
                # reply killed every remaining retry and model candidate
                # instead of falling through to one that works.
                last_error = RuntimeError(f"{model}: {exc}")
                if attempt < 1:
                    continue
                break
    raise RuntimeError(f"Gemini could not complete the request: {type(last_error).__name__ if last_error else 'unknown error'}")



def _source_chunks(text_value, max_chunks=48):
    """Turn extracted lecture text into useful page/slide-aware chunks."""
    cleaned = _sanitize_extracted_text(text_value)
    if not cleaned:
        return []
    parts = re.split(r'(?=\[(?:Slide|Page)\s+\d+\])', cleaned, flags=re.I)
    chunks = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        label_match = re.match(r'\[((?:Slide|Page)\s+\d+)\]\s*', part, flags=re.I)
        label = label_match.group(1).title() if label_match else ''
        body = part[label_match.end():].strip() if label_match else part
        # Split very large pages while preserving the citation label.
        paras = [p.strip() for p in re.split(r'\n\s*\n|(?<=[.!?])\s+(?=[A-Z0-9])', body) if p.strip()]
        if not paras:
            paras = [body]
        bucket = ''
        for para in paras:
            candidate = (bucket + '\n' + para).strip()
            if len(candidate) > 2200 and bucket:
                chunks.append({'label': label, 'text': bucket})
                bucket = para
            else:
                bucket = candidate
        if bucket:
            chunks.append({'label': label, 'text': bucket})
        if len(chunks) >= max_chunks:
            break
    return chunks[:max_chunks]


def _key_sentences(text_value, limit=20):
    chunks = _source_chunks(text_value, 60)
    candidates=[]
    for chunk in chunks:
        for sent in re.split(r'(?<=[.!?])\s+|\n+', chunk['text']):
            sent=' '.join(sent.split()).strip(' -•\t')
            if 45 <= len(sent) <= 320 and not re.match(r'^(copyright|page \d+|slide \d+)$', sent, re.I):
                score=0
                if re.search(r'\b(is|are|means|defined as|refers to|used to|because|therefore|formula|equation|important|note)\b', sent, re.I): score+=3
                if re.search(r'[:=]|\b[A-Z][A-Za-z]+\b', sent): score+=1
                score += min(len(sent)//80,3)
                candidates.append((score,chunk['label'],sent))
    seen=set(); out=[]
    for _,label,sent in sorted(candidates,key=lambda x:x[0],reverse=True):
        key=re.sub(r'\W+','',sent.lower())[:140]
        if key in seen: continue
        seen.add(key); out.append({'label':label,'text':sent})
        if len(out)>=limit: break
    return out


def _local_study_artifact(artifact_type, title, text_value):
    """Guaranteed deterministic fallback when Gemini is unavailable."""
    points=_key_sentences(text_value, 24)
    chunks=_source_chunks(text_value, 18)
    source_name=title or 'Course material'
    if artifact_type=='flashcards':
        cards=[]
        for i,p in enumerate(points[:18],1):
            sentence=p['text']
            m=re.match(r'(.{3,80}?)\s+(?:is|are|means|refers to|is defined as)\s+(.+)',sentence,re.I)
            if m:
                front=f"What is {m.group(1).strip()}?"; back=m.group(2).strip()
            else:
                front=f"Explain this key idea from {source_name}: {sentence[:95]}{'…' if len(sentence)>95 else ''}"
                back=sentence
            cards.append({'front':front,'back':back,'source':p['label'] or source_name})
        return {'title':f'{source_name} Flashcards','cards':cards or [{'front':'What is the main idea?','back':_sanitize_extracted_text(text_value)[:500],'source':source_name}]}
    if artifact_type=='quiz':
        cards=_local_study_artifact('flashcards',title,text_value)['cards']
        answers=[c['back'] for c in cards]
        questions=[]
        for i,c in enumerate(cards[:12]):
            distractors=[]
            for j,a in enumerate(answers):
                if j!=i and a not in distractors and a!=c['back']:
                    distractors.append(a)
                if len(distractors)==3: break
            while len(distractors)<3: distractors.append('None of the provided course concepts')
            options=[c['back']]+distractors
            # deterministic rotation keeps correct index varied
            shift=i%4; options=options[shift:]+options[:shift]; answer=(4-shift)%4
            questions.append({'question':c['front'],'options':options,'answer':answer,'explanation':c['back'],'source':c['source']})
        return {'title':f'{source_name} Practice Quiz','questions':questions}
    if artifact_type=='summary':
        concepts=[]
        for p in points[:12]:
            concept=(p['text'].split(':',1)[0][:90] if ':' in p['text'] else 'Key concept')
            concepts.append({'concept':concept,'explanation':p['text'],'source':p['label'] or source_name})
        overview=' '.join(p['text'] for p in points[:3])[:1400] or _sanitize_extracted_text(text_value)[:1400]
        return {'title':f'{source_name} Summary','overview':overview,'key_concepts':concepts,'takeaways':[p['text'] for p in points[:8]]}
    sections=[]
    for idx,ch in enumerate(chunks[:14],1):
        heading=ch['label'] or f'Section {idx}'
        sections.append({'heading':heading,'content':ch['text'][:1800],'source':ch['label'] or source_name})
    return {'title':f'{source_name} Study Guide','sections':sections,'key_takeaways':[p['text'] for p in points[:10]],'practice_prompts':[f"Explain {p['text'][:100]}" for p in points[:6]]}



def _strip_bonus_sections(text_value):
    """Drop paragraphs about bonus marks / extra credit before grading-table extraction.

    These are the single biggest source of false positives: a sentence like "complete the
    quiz to earn your 1%" matches the same "label ... N%" shape as a real grading line, but
    it isn't a graded component at all. Cut the whole bonus section out before scanning.
    """
    lines = text_value.splitlines()
    out = []
    skipping = False
    bonus_start = re.compile(r'\bbonus\b|\bextra\s+credit\b', re.I)
    # A bonus section is short-lived; once we hit a clear new heading (a line that itself
    # looks like a real grading/administrative heading) we stop skipping.
    section_end = re.compile(r'^(evaluation|grading|assessment|schedule|course\s+policies|academic\s+integrity|notes?:)\b', re.I)
    for line in lines:
        stripped = line.strip()
        if not skipping and bonus_start.search(stripped) and len(stripped) < 200:
            skipping = True
            continue
        if skipping:
            if section_end.match(stripped) or not stripped:
                skipping = False
            else:
                continue
        out.append(line)
    return '\n'.join(out)


_JUNK_FRAGMENT_STARTS = re.compile(
    r'^(to|your|you|the|and|but|each|that|which|complete|earn|claim|receive|awarded|if|when|please|will|this|these|it|we|so|for|regardless|log|select|contact)\b',
    re.I,
)


# Matches text that is ENTIRELY a bracketed qualifier -- "out of 12)", "(best
# 4 of 5)", "worth 12 marks" -- with no real label attached. On its own this
# is never a usable component name; it only ever qualifies a name that
# belongs on a separate, adjacent line.
_QUALIFIER_ONLY_FRAGMENT = re.compile(
    r'^\(?\s*(?:out\s+of\s+\d+|worth\s+\d+(?:\s+\w+)?|(?:best|top|highest|lowest)\s+\d+\s+(?:out\s+of|of)\s+\d+|'
    r'min(?:imum)?\s+\d+|max(?:imum)?\s+\d+)\s*\)?$',
    re.I,
)


_LEADING_ARTICLE = re.compile(r'^(?:the|a|an)\s+', re.I)


# Phrases that only occur when a regex has matched part of a sentence stating a
# requirement, never when it has matched the name of an assessment.
_RULE_PROSE_FRAGMENT = re.compile(r'\b(?:must|obtain|achieve)\b', re.I)


def _looks_like_grading_label(name):
    """Reject sentence-fragment matches that only accidentally look like 'Label ... N%'."""
    lower = name.strip().lower()
    if not lower or len(lower.split()) > 8:
        return False
    # Rule prose reliably reads as an instruction to the student rather than as
    # the name of a thing. Without this, the sentence "Students must obtain at
    # least 30% from at least one test, ... obtain at least 50% on the total
    # course grade" contributed two components worth 30% and 50%, which pushed
    # the option they trailed past any sane weight total and silently discarded
    # the whole option.
    if _RULE_PROSE_FRAGMENT.search(lower):
        return False
    # A leading article is ordinary in a real label -- "The average of best two
    # written tests" -- but 'the' sits in the junk-start list because fragments
    # often open with it too. Judge the phrase after the article so a genuine
    # name is not thrown away for its first word.
    stripped = _LEADING_ARTICLE.sub('', lower, count=1).strip() or lower
    if _JUNK_FRAGMENT_STARTS.match(stripped):
        return False
    if any(x in lower for x in ['bonus', 'mentorship', 'claim your', 'awarded the', 'earn your', 'quiz to earn']):
        return False
    # An unbalanced trailing ')' (more closes than opens) almost always means
    # this text is the tail half of a parenthetical whose opening half was on
    # a previous, separately-consumed line -- e.g. a table cell "Assessment"
    # then "(out of 12)" on the next line, where the heading got dropped as
    # generic and only "out of 12)" survived as a fake component name.
    if lower.count(')') > lower.count('('):
        return False
    if _QUALIFIER_ONLY_FRAGMENT.match(lower):
        return False
    return True


def _component_category(name):
    lower=str(name or '').lower()
    if 'final' in lower: return 'final'
    if 'test' in lower or 'midterm' in lower: return 'test'
    if 'tutorial' in lower or 'attendance' in lower: return 'attendance'
    if 'lab' in lower: return 'lab'
    if 'assign' in lower: return 'assignment'
    if 'quiz' in lower: return 'quiz'
    if 'project' in lower: return 'project'
    return 'assessment'


def _grading_section_candidates(text_value):
    """Return likely grading/evaluation sections, ordered from most focused to full text.

    Outlines use many headings: Assessment Breakdown, Assessment Distribution,
    Grade Distribution, Evaluation and Marking Scheme, Basis of Grade, etc.  We isolate
    those regions first so unrelated percentages (dates, attendance deductions, bonuses,
    textbook prices) cannot become fake grade components.
    """
    text = _strip_bonus_sections(_sanitize_extracted_text(text_value))
    headings = re.compile(
        r'(?im)^\s*(?:\d+[.)]\s*)?(?:evaluation(?:\s+in\s+this\s+course)?|evaluation\s+and\s+marking\s+scheme|'
        r'assessment\s+(?:breakdown|distribution|scheme)|grade\s+(?:distribution|breakdown)|grading\s+(?:scheme|breakdown)|'
        r'marking\s+(?:scheme|breakdown)|basis\s+of\s+(?:the\s+)?(?:final\s+)?grade|method\s+of\s+evaluation|'
        r'course\s+evaluation|final\s+grade\s+(?:calculation|breakdown)|how\s+your\s+grade\s+is\s+calculated)\s*:?[ \t]*$'
    )
    starts=[m.start() for m in headings.finditer(text)]
    sections=[]
    stop_heading=re.compile(
        r'(?im)^\s*(?:\d+[.)]\s*)?(?:academic\s+integrity|academic\s+dates|appeals?|copyright|accommodations?|'
        r'course\s+schedule|schedule\s+of\s+lectures|learning\s+outcomes|textbooks?|communications?|policies)\s*:?[ \t]*$'
    )
    for pos in starts:
        tail=text[pos:pos+14000]
        stop=stop_heading.search(tail, 250)
        section=tail[:stop.start()] if stop else tail
        if len(section.strip())>=40:
            sections.append(section)
    # A compact fallback around any line containing three or more percentages often catches
    # tables whose heading was lost during PDF extraction.
    lines=text.splitlines()
    for i,line in enumerate(lines):
        if len(re.findall(r'\b\d{1,3}(?:\.\d+)?\s*%', line)) >= 2:
            sections.append('\n'.join(lines[max(0,i-8):min(len(lines),i+18)]))
    sections.append(text)
    # Deduplicate while preserving order.
    out=[]; seen=set()
    for section in sections:
        key=hashlib.sha256(section[:12000].encode('utf-8','ignore')).hexdigest()
        if key not in seen:
            seen.add(key); out.append(section)
    return out



def _component_keys_match(key, other):
    """True when two normalised component keys denote the same assessment.

    Loose containment is deliberate: a rule often names a component more
    briefly than the outline did ("Labs" vs "Labs (all 5 count)"), and those
    must resolve to one card instead of two.

    Numbered siblings are the exception. Plain containment made "Lab 1" match
    "Lab 10", so in a numbered group every member past 9 was silently dropped
    -- a "best 10 of 13" rule produced only 9 enterable labs, making the rule
    impossible to satisfy. When both keys end in a number they are the same
    component only if stem and number both match.
    """
    if not key or not other:
        return False
    if key == other:
        return True
    a = re.match(r'^(.*?)\s*(\d+)$', key)
    b = re.match(r'^(.*?)\s*(\d+)$', other)
    if a and b:
        return a.group(1) == b.group(1) and a.group(2) == b.group(2)
    return key in other or other in key



_GROUP_NOTE_RE = re.compile(r'^Counts toward\s+(.+?)\s*(?:—|--|\.|$)\s*(.*)$', re.I)
_REQUIREMENT_NOTE = 'required minimum applies'


def _parse_group_note(notes):
    """Pull the parent name and rule summary out of a group-member note.

    Members are tagged at registration time with notes like
    "Counts toward Labs — best 10 of 13 counts." Returns
    (parent_name, rule_text) or (None, '').
    """
    m = _GROUP_NOTE_RE.match(str(notes or '').strip())
    if not m:
        return None, ''
    return (m.group(1) or '').strip(' .'), (m.group(2) or '').strip(' .')


def _group_grade_entries(entries):
    """Fold group members underneath the component they count toward.

    The calculator used to render every registered component as an equal
    full-size card, so an outline with 13 labs and 6 quizzes produced a wall
    of 21 boxes with no indication that most of them rolled up into two.

    Returns a list of dicts with:
      kind      'group' | 'single' | 'requirement'
      parent    the GradeEntry the card is built from
      children  member entries, empty for non-groups
      rule      human-readable selection rule, e.g. "best 10 of 13 counts"
    """
    entries = list(entries or [])
    members = {}          # parent key -> [child entries]
    rules = {}            # parent key -> rule text
    child_ids = set()

    for e in entries:
        parent_name, rule_text = _parse_group_note(getattr(e, 'notes', ''))
        if not parent_name or float(getattr(e, 'weight', 0) or 0) >= 0.05:
            continue
        for candidate in entries:
            if candidate is e:
                continue
            if _component_keys_match(
                re.sub(r'[^a-z0-9]+', ' ', parent_name.lower()).strip(),
                re.sub(r'[^a-z0-9]+', ' ', str(candidate.name or '').lower()).strip(),
            ):
                members.setdefault(candidate.id, []).append(e)
                rules.setdefault(candidate.id, rule_text)
                child_ids.add(e.id)
                break

    groups = []
    for e in entries:
        if e.id in child_ids:
            continue
        kids = members.get(e.id) or []
        if kids:
            groups.append({'kind': 'group', 'parent': e, 'children': kids,
                           'rule': rules.get(e.id, '')})
            continue
        notes = str(getattr(e, 'notes', '') or '').lower()
        if _REQUIREMENT_NOTE in notes and float(getattr(e, 'weight', 0) or 0) < 0.05:
            groups.append({'kind': 'requirement', 'parent': e, 'children': [], 'rule': ''})
            continue
        groups.append({'kind': 'single', 'parent': e, 'children': [], 'rule': ''})
    return groups


def _canonical_component_name(raw):
    raw=' '.join(str(raw or '').replace('|',' ').split()).strip(' :-–—.,;')
    raw=re.sub(r'^(?:item|component|assessment|description|weight|percentage)\s+','',raw,flags=re.I)
    # Prefer a known academic component phrase and discard trailing prose/dates.
    patterns=[
        (r'\bfinal\s+(?:exam(?:ination)?|assessment)\b','Final Exam'),
        (r'\bmid[- ]?term\s+(?:exam\s*)?(?P<n>(?:#?\d+|[ivx]+))\b','Midterm {n}'),
        (r'\bmid[- ]?term\s+(?:exam(?:ination)?)?\b','Midterm'),
        (r'\bterm\s+test\s*(?P<n>(?:#?\d+|[ivx]+))?\b','Term Test {n}'),
        (r'\btest\s*(?P<n>(?:#?\d+|[ivx]+))\b','Test {n}'),
        (r'\b(?:laboratory|lab)\s*(?P<n>\d+)?\b','Lab {n}'),
        (r'\bassignments?\b','Assignments'),
        (r'\bquizzes?\b','Quizzes'),
        (r'\bprojects?\b','Project'),
        (r'\b(?:tutorial\s+)?attendance\b','Tutorial Attendance'),
        (r'\bparticipation\b','Participation'),
        (r'\bproblem\s+analysis(?:\s+sessions?)?\b','Problem Analysis'),
        (r'\b(?:weekly\s+)?homework\b','Homework'),
        (r'\b(?:coursework|term\s+work)\b','Coursework'),
        (r'\bpresentations?\b','Presentation'),
        (r'\bportfolios?\b','Portfolio'),
        (r'\bessays?\b','Essay'),
        (r'\b(?:reflection|discussion)\s+(?:posts?|boards?)\b','Discussion'),
    ]
    lower=raw.lower()
    # "best N out of M" / "top N of M"-style selection qualifiers carry real
    # grading information (which marks get dropped) and must survive even when
    # the base name below gets collapsed to a canonical label.
    qualifier=re.search(r'\(\s*(?:best|top|highest)\s+\d+\s+(?:out\s+of|of)\s+\d+\s*\)',raw,re.I)
    for pat,label in patterns:
        m=re.search(pat,lower,re.I)
        if m:
            n=(m.groupdict().get('n') or '').replace('#','').upper()
            canonical=label.format(n=n).strip()
            if qualifier:
                canonical=f"{canonical} {qualifier.group(0)}"
            return canonical
    # Generic table label fallback, but reject sentence fragments.
    raw=re.split(r'\b(?:closed\s+book|open\s+book|tentatively|scheduled|due|weekend|description)\b',raw,maxsplit=1,flags=re.I)[0].strip(' :-–—.,;')
    return raw[:80] if _looks_like_grading_label(raw) else ''


def _extract_components_from_section(section):
    components=[]; seen=set()
    lines=[' '.join(x.replace('|',' ').split()) for x in section.splitlines()]
    heading_counts={}

    def add(name, weight):
        if not name or not (0 < weight <= 100): return
        key=re.sub(r'\W+','',name.lower())
        if key in seen: return
        seen.add(key)
        components.append({'name':name,'weight':round(weight,2),'category':_component_category(name),'default_max':100,'notes':''})

    # 1) Same-line rows, e.g. "Midterm 1 ... 20%".
    for line in lines:
        if not line or len(line)>500: continue
        if re.search(r'\b(?:minimum|at least|required to pass|must obtain|must achieve|deduction|price|tax)\b',line,re.I):
            continue
        percents=list(re.finditer(r'(?<![\d/])(\d{1,3}(?:\.\d+)?)\s*%',line))
        for pm in percents:
            weight=float(pm.group(1))
            previous=max([x.end() for x in percents if x.end() < pm.start()] or [max(0,pm.start()-180)])
            name=_canonical_component_name(line[previous:pm.start()].strip())
            add(name,weight)

    # 2) PDF tables often extract each cell on a separate line:
    #    Midterm Exam I / description / 20%.  Track a component label and look ahead.
    for i,line in enumerate(lines):
        if not line or len(line)>180: continue
        name=_canonical_component_name(line)
        if not name: continue
        start=i+1
        # A standalone generic heading ("Assessment", "Item", ...) is not a
        # usable component name on its own, but the very next line is often
        # its real qualifier split onto its own PDF-table cell/row --
        # "Assessment" / "(out of 12)" / "15%". Merge the two into one real
        # label instead of either discarding the heading entirely or (see the
        # unbalanced-parens/qualifier-only guards in _looks_like_grading_label)
        # accidentally adopting the orphaned qualifier fragment alone as a
        # fake component name.
        if name.lower() in {'assessment','item','description','weight','coursework'}:
            nxt=lines[i+1] if i+1<len(lines) else ''
            merged=_canonical_component_name(f'{line} {nxt}') if nxt else ''
            if merged and merged.lower()!=name.lower():
                name=merged; start=i+2
            elif nxt and re.fullmatch(r'\([^()]{1,60}\)',nxt.strip()):
                # The heading has no distinguishing text of its own (e.g. a
                # bare "Assessment" cell followed only by a qualifier cell
                # like "(out of 12)"), and _canonical_component_name always
                # strips that exact heading word as generic noise -- so the
                # merge above can never produce anything useful here. Number
                # the heading instead of silently dropping the component or
                # keeping only the orphaned qualifier as a fake name.
                heading_counts[name]=heading_counts.get(name,0)+1
                numbered=f"{name} {heading_counts[name]} {nxt.strip()}"
                if _looks_like_grading_label(numbered):
                    name=numbered; start=i+2
                else:
                    continue
            else:
                continue
        for j in range(start,min(len(lines),start+7)):
            nxt=lines[j]
            if not nxt: continue
            # Stop if another clear component starts before a percentage appears.
            other=_canonical_component_name(nxt)
            if other and other.lower()!=name.lower() and not re.search(r'\d{1,3}(?:\.\d+)?\s*%',nxt):
                break
            m=re.fullmatch(r'\s*(\d{1,3}(?:\.\d+)?)\s*%\s*',nxt)
            if m:
                add(name,float(m.group(1))); break
    return components


def _extract_generic_options(text_value):
    """Extract alternative grading schemes without combining their totals."""
    text=_strip_bonus_sections(_sanitize_extracted_text(text_value))
    matches=list(re.finditer(r'(?im)^\s*Option\s+(\d+)\s*:\s*(.*)$',text))
    if len(matches)<2: return []
    options=[]
    for i,m in enumerate(matches):
        block=text[m.start():matches[i+1].start() if i+1<len(matches) else len(text)]
        comps=_extract_components_from_section(block)
        total=sum(c['weight'] for c in comps)
        if comps and 98 <= total <= 102:
            options.append({'option_name':f'Option {m.group(1)}','components':[{'source':c['name'],'method':'direct','weight':c['weight']} for c in comps],'eligibility':{}})
    return options


def _local_outline_analysis(text_value, course=''):
    """Section-aware deterministic parser for ordinary and multi-option outlines."""
    text=_strip_bonus_sections(_sanitize_extracted_text(text_value))
    options=_extract_generic_options(text)
    best=[]; best_score=-1
    for section in _grading_section_candidates(text):
        comps=_extract_components_from_section(section)
        total=sum(c['weight'] for c in comps)
        # Prefer complete 100% schemes, then schemes close to 100, then component count.
        score=(1000 if 99<=total<=101 else 600 if 95<=total<=105 else 250 if 80<=total<=120 else 0) + len(comps)*10 - abs(100-total)
        if score>best_score:
            best_score=score; best=comps
    components=best
    names={c.get('name','').lower() for c in components}
    if 'midterm' in names and any(n in names for n in {'midterm ii','midterm 2'}):
        for c in components:
            if c.get('name','').lower()=='midterm': c['name']='Midterm I'
    total=round(sum(c['weight'] for c in components),2)

    pass_mark=50.0
    for pat in [
        r'(?:pass(?:ing)?\s+(?:mark|grade)|minimum\s+overall(?:\s+grade)?|total\s+course\s+grade\s+must\s+be\s+at\s+least)\D{0,30}(\d{1,3}(?:\.\d+)?)\s*%',
        r'(\d{1,3}(?:\.\d+)?)\s*%\s+(?:is\s+)?required\s+to\s+pass\s+the\s+course',
    ]:
        m=re.search(pat,text,re.I|re.S)
        if m:
            try: pass_mark=float(m.group(1)); break
            except Exception: pass
    structured_rules=[]; minimums=[]; final_minimum=None
    # A stretch of a sentence that contains NO percentage. The gap between a
    # threshold and the word "final" must not be allowed to cross another
    # threshold: "at least 50% overall AND at least 40% on the final
    # examination" was read as a 50% final minimum, because the plain gap
    # matched from the FIRST "at least" and skipped straight over the second.
    # A student at 45% on the final would have been told they failed.
    NO_PCT=r'(?:(?!\d{1,3}(?:\.\d+)?\s*%)[^.\n])'
    # Final/component minimum rules in both word orders.
    rule_specs=[
        ('Final Exam',[
            r'(?:must|required\s+to)\s+(?:pass|obtain|earn|achieve)'+NO_PCT+r'{0,80}?final(?:\s+exam|\s+examination)?'+NO_PCT+r'{0,50}?(\d{1,3}(?:\.\d+)?)\s*%',
            r'(?:at\s+least|minimum(?:\s+of)?)\s*(\d{1,3}(?:\.\d+)?)\s*%'+NO_PCT+r'{0,90}?final(?:\s+exam|\s+examination)',
            r'final(?:\s+exam|\s+examination)'+NO_PCT+r'{0,60}?(?:at\s+least|minimum(?:\s+of)?)\s*(\d{1,3}(?:\.\d+)?)\s*%',
        ]),
        ('Labs',[
            r'(?:must|required\s+to).{0,80}?lab(?:s|oratory)?.{0,50}?(\d{1,3}(?:\.\d+)?)\s*%',
            r'lab(?:s|oratory)?.{0,60}?(?:at\s+least|minimum(?:\s+of)?)\s*(\d{1,3}(?:\.\d+)?)\s*%',
        ]),
    ]
    def _is_aggregate_mention(span_text,keyword_pattern):
        """True if the keyword sits inside an unclosed, comma-separated parenthetical
        (e.g. "theory component (quizzes, tutorials and final exam)") naming it as one
        of several components in a group, rather than as its own standalone minimum."""
        km=re.search(keyword_pattern,span_text,re.I)
        if not km: return False
        before=span_text[:km.start()]
        return before.count('(')>before.count(')') and ',' in before
    for name,pats in rule_specs:
        value=None
        for pat in pats:
            m=re.search(pat,text,re.I|re.S)
            if m:
                if name=='Final Exam' and _is_aggregate_mention(m.group(0),r'final(?:\s+exam|\s+examination)'):
                    continue
                try: value=float(m.group(1)); break
                except Exception: pass
        if value is not None:
            minimums.append({'name':name,'minimum':value,'consequence':f'Must meet the {name} minimum to pass the course'})
            structured_rules.append({'type':'component_minimum','component':name,'minimum_percent':value,'message':f'{name} must be at least {value:g}% to pass.'})
            if name=='Final Exam': final_minimum=value
    # Group rules such as "at least 50% in the labs and 50% in the non-lab portion".
    group_patterns=[
        (r'(?:must|required to)\s+(?:obtain|achieve|earn|score)?\s*(\d{1,3}(?:\.\d+)?)\s*%[^.\n]{0,80}?\b(?:in|on)\s+(?:the\s+)?labs?\b', 'lab', False, 'Lab average'),
        (r'(?:labs?|laboratory component)[^.\n]{0,80}?(?:must|required to)[^.\n]{0,30}?(\d{1,3}(?:\.\d+)?)\s*%', 'lab', False, 'Lab average'),
        (r'(?:must|required to)[^.\n]{0,45}?(?:obtain|achieve|earn|score)?\s*(?:at\s+least\s*)?(\d{1,3}(?:\.\d+)?)\s*%[^.\n]{0,100}?\b(?:in|on)\s+(?:the\s+)?(?:non[- ]lab|other|non[- ]laboratory)\s+(?:component|work|portion)?', 'lab', True, 'Non-lab average'),
        (r'(?:and|,)?\s*(?:at\s+least\s*)?(\d{1,3}(?:\.\d+)?)\s*%[^.\n]{0,60}?\b(?:in|on)\s+(?:the\s+)?(?:non[- ]lab|other|non[- ]laboratory)\s+(?:component|work|portion)?', 'lab', True, 'Non-lab average'),
        (r'(?:non[- ]lab|other|non[- ]laboratory)\s+(?:component|work|portion)?[^.\n]{0,80}?(?:must|required to)[^.\n]{0,30}?(\d{1,3}(?:\.\d+)?)\s*%', 'lab', True, 'Non-lab average'),
    ]
    for pat,category,invert,label in group_patterns:
        m=re.search(pat,text,re.I|re.S)
        if not m: continue
        value=float(m.group(1))
        typ='non_category_minimum' if invert else 'category_minimum'
        if not any(r.get('type')==typ and r.get('category')==category for r in structured_rules):
            structured_rules.append({'type':typ,'category':category,'minimum_percent':value,'message':f'{label} must be at least {value:g}% to pass.'})
    # Named aggregate groups, e.g. "at least 50% on the theory component (weekly
    # quizzes, tutorials and final exam)". Extract the group label, its listed
    # members, and the threshold as one functional aggregate_minimum rule instead
    # of letting the per-component regexes above misfire on a member mentioned
    # inside the parenthetical list.
    for m in re.finditer(
        r'(?:at\s+least|minimum(?:\s+of)?)\s*(\d{1,3}(?:\.\d+)?)\s*%[^.\n]{0,40}?\b(?:on|in)\s+(?:the\s+)?([a-z][a-z \-]{2,40}?component)\s*\(([^)]{3,150})\)',
        text, re.I,
    ):
        value=float(m.group(1))
        group_label=m.group(2).strip().title()
        members=[re.sub(r'\s+',' ',x).strip() for x in re.split(r'\s*,\s*|\s+and\s+', m.group(3))]
        members=[x for x in members if x]
        if len(members)<2:
            continue
        if not any(r.get('type')=='aggregate_minimum' and r.get('components')==members for r in structured_rules):
            structured_rules.append({'type':'aggregate_minimum','components':members,'minimum_percent':value,'message':f'{group_label} ({", ".join(members)}) must be at least {value:g}% to pass.'})
    structured_rules.append({'type':'overall_minimum','minimum_percent':pass_mark,'message':f'Total course grade must be at least {pass_mark:g}%.'})
    if options:
        # Build a union of source inputs. This avoids flattening four options into 105%.
        union=[]; seen=set()
        for opt in options:
            for c in opt.get('components') or []:
                name=str(c.get('source') or c.get('name') or '').strip()
                key=re.sub(r'\W+','',name.lower())
                if name and key not in seen:
                    seen.add(key); union.append({'name':name,'weight':0,'category':_component_category(name),'default_max':100,'notes':'Used by one or more grading options.'})
        if union: components=union
        total=100.0
    confidence='high' if (options or (components and 99<=sum(float(c.get('weight') or 0) for c in components)<=101)) else 'medium' if components else 'low'
    return {
        'course_title':course,'pass_mark':pass_mark,'final_minimum':final_minimum,
        'components':components,'input_components':components,'component_minimums':minimums,
        'pass_rules':structured_rules,'rules':[r['message'] for r in structured_rules],
        'grading_options':options,'important_dates':[],'confidence':confidence,
        'total_weight':total,'multiple_options':bool(options),
    }


def _outline_rule_minimums(parsed):
    minimums={}
    if not isinstance(parsed,dict): return minimums
    raw=parsed.get('component_minimums') or parsed.get('minimums') or []
    if isinstance(raw,dict):
        raw=[{'name':k,'minimum':v} for k,v in raw.items()]
    if isinstance(raw,list):
        for item in raw:
            if not isinstance(item,dict): continue
            name=str(item.get('name') or item.get('component') or '').strip()
            try: minimum=float(item.get('minimum'))
            except Exception: continue
            if name: minimums[name.lower()]=minimum
    return minimums

# What a course outline is CALLED, in two tiers -- the `_looks_non_academic`
# split, and for the same reason: the two failure modes are not symmetric.
# Missing the outline leaves the student where they are today, with a dead end
# saying nothing was detected. Picking the WRONG document and analysing it
# writes a grading scheme they may confirm, so a phrase that can only be
# naming the outline is trusted on its own and everything else has to be
# corroborated by what is actually in the file.
_OUTLINE_TITLE_STRONG = re.compile(r"""(
      course\s*(?:outline|syllabus|information|info|description|policies|policy)
    | \bsyllabus\b
    | green\s*sheet
    | (?:grading|marking|evaluation|assessment)\s*(?:scheme|breakdown|policy|policies|distribution)
    | course\s*(?:guide|handbook)
)""", re.I | re.VERBOSE)

# Each of these names the outline more often than not, and none of them can be
# trusted alone. "Outline" is the sharpest example: "Essay outline template"
# and "Lab report outline" are real course files and neither is the thing that
# decides a grade.
_OUTLINE_TITLE_WEAK = re.compile(r"""(
      \boutline\b | \bsyllabi\b
    | first\s*(?:day|class)\s*(?:handout|package|notes)
    | about\s+(?:this\s+)?(?:the\s+)?course
    | course\s*overview | general\s+information
    | \bcourse\s*pack\b
)""", re.I | re.VERBOSE)

# An addendum is an addition TO the outline, so it is a candidate -- the
# amendment route exists for exactly this text -- but it must never outrank
# the outline itself, or the scheme is built from the correction alone.
_OUTLINE_TITLE_PARTIAL = re.compile(
    r"addend|amendment|supplement|errata|revision|update[sd]?\b|correction", re.I)

# Phrases that a course outline carries and almost nothing else does. Deliberately
# not about grades -- a lab manual states the lab's own breakdown, so the weights
# are checked separately, by parsing them.
_OUTLINE_BODY_HINTS = re.compile(
    r"office\s*hours|academic\s+integrity|academic\s+misconduct|plagiaris"
    r"|prerequisite|late\s+(?:penalt|submission|assignment)|deferred\s+(?:exam|term)"
    r"|learning\s+outcomes|course\s+objectives|required\s+text|instructor\b"
    r"|undergraduate\s+calendar|academic\s+accommodation", re.I)

# How much of a body to read when deciding. This runs on a page render over
# every content row a course has, and an outline body is capped at 120,000
# characters, so the whole thing times forty rows is not something to do while
# someone waits.
_OUTLINE_BODY_SCAN = 20000

# And a ceiling on DENSITY, which is what actually costs -- measured, after
# length turned out to be the wrong suspect. `_local_outline_analysis` is
# superlinear in the number of grading-label-like lines it finds, not in how
# much text it is handed: 40,000 characters of ordinary outline prose parses
# in 146 ms, while 15,400 characters carrying 600 percentages takes **5.4
# seconds**. Slicing cannot help, because the density is the same all the way
# down.
#
# A real grading scheme is a dozen weighted rows, or three dozen across
# alternative schemes. A document with hundreds is a course page listing every
# assessment, or a marks export -- not a scheme, and not worth parsing to find
# out. The analyze route still reads the whole document when a student asks it
# to; this ceiling only ever affects RANKING.
_OUTLINE_MAX_WEIGHTS = 80
# And a hard ceiling on how many bodies are worth PARSING, since
# `_local_outline_analysis` is the expensive half. Rows are parsed best-title
# first, so the ceiling only ever drops rows that had nothing else going for
# them.
_OUTLINE_BODY_PARSE_MAX = 10
# Below this a body is a stub -- a title row, a link, "see the attached PDF" --
# and cannot corroborate anything. The same threshold the fetch paths use.
_OUTLINE_BODY_MIN = 200

# A row that is ABOUT one assessment is not the course outline, whatever else
# its title says. "Outline quiz" and "Assignment 1: outline of your essay" both
# match the weak title list.
_OUTLINE_NOT_THE_DOC = re.compile(
    r"\bquiz\b|\bassignment\b|\bdropbox\b|\bmidterm\b|\brubric\b"
    r"|\bsubmission\b|\btemplate\b|\bworksheet\b|lab\s*\d", re.I)

# Content types that are never the outline DOCUMENT, whatever they say. This
# is the one place the LMS's own answer is better than anything read off a
# title, because a notice is named after its news rather than after itself.
_OUTLINE_NEVER_KINDS = ("announcement", "news")


def _outline_body_might_grade(text):
    """The cheap half of the gradable test: could this text POSSIBLY carry a
    grading scheme? Substring work only, so it is safe to run on every row.

    It exists as its own function because the expensive half must never be
    reached by a lecture, and because `_outline_candidates` spends its parse
    budget on rows that pass this -- a budget consumed by rows that were going
    to be rejected in a microsecond is not a budget.
    """
    body = str(text or "")[:_OUTLINE_BODY_SCAN]
    if len(body.strip()) < _OUTLINE_BODY_MIN:
        return False
    if "%" not in body and not re.search(r"\d+\s*(?:marks|points|pts)\b", body, re.I):
        return False
    if body.count("%") > _OUTLINE_MAX_WEIGHTS:
        return False
    return bool(re.search(r"grad|evaluat|assess|weight|worth", body, re.I))


def _outline_body_looks_gradable(text):
    """Does this text carry a grading scheme the free parser can read?

    This is the strongest signal there is, and it is a MEASUREMENT rather than
    a guess: `_fallback_is_usable` is the same gate the analyze route uses to
    decide whether a deterministic parse is fit to show a student. If the
    weights in this document add up, it is a grading scheme; if they do not,
    nothing here understood it as one.
    """
    if not _outline_body_might_grade(text):
        return False
    try:
        return bool(_fallback_is_usable(_local_outline_analysis(
            str(text or "")[:_OUTLINE_BODY_SCAN])))
    except Exception:
        # A body this parser cannot read is not evidence of anything, and it
        # must never be able to take down the page that lists the candidates.
        return False


def _outline_candidate_score(row, parse_body=True):
    """(score, confident, why) for one content row, or (0, False, '') if it is
    not a candidate at all.

    `confident` is what separates OFFERING a document from READING one. The
    workspace analyses a candidate on its own, without being asked, and that
    call writes a grading policy -- so it may only ever fire on a document
    whose own title says what it is, or whose contents prove it. Everything
    else is listed for the student to pick, which is the `_term_verdicts`
    split: the preview offers, the write refuses.
    """
    title = str(getattr(row, "title", "") or "")
    kind = str(getattr(row, "content_type", "") or "").lower()
    body = str(getattr(row, "content_text", "") or "")
    # An announcement is never the outline, however much of the scheme it
    # restates. Found by probing this function: "Test 3 cancelled", whose body
    # listed four weights adding to 100 and mentioned office hours and the
    # integrity policy, scored 56 and came back CONFIDENT -- so the workspace
    # would have read it unasked and written a grading policy out of a notice.
    #
    # Keyed on the LMS's own content type rather than on words in the title,
    # because the title is exactly what cannot be relied on here: a notice is
    # named after its news ("Test 4 is this week"), never after what it is.
    #
    # It is not a loss. An announcement that changes the scheme is what
    # `/outline/amend` is for, and that route applies it ON TOP of the outline
    # -- which is the correct reading, since a notice states what CHANGED and
    # the outline states the rest. Treating one as the whole scheme silently
    # drops every component it did not happen to mention.
    if kind in _OUTLINE_NEVER_KINDS:
        return 0.0, False, ""
    strong = bool(_OUTLINE_TITLE_STRONG.search(title))
    weak = bool(_OUTLINE_TITLE_WEAK.search(title))
    # An assessment's own page is never the outline. Checked after `strong`
    # so that a file genuinely called "Course Outline and Assignment Schedule"
    # is not thrown away by the word "assignment".
    if not strong and _OUTLINE_NOT_THE_DOC.search(title):
        return 0.0, False, ""

    # ORDER IS THE WHOLE COST HERE. Measured before this was reordered: 1.8
    # seconds on a 41-row course and 6.6 on a 206-row one, on the render of a
    # page a student opens constantly -- the twelve-second dashboard one
    # screen over. The body work ran on every row, including forty lectures
    # that could never qualify, so nothing below may touch the body until the
    # title has had its say.
    named = bool(kind == "outline" or strong or weak)
    gradable = bool(parse_body and (named or _outline_body_might_grade(body))
                    and _outline_body_looks_gradable(body))
    # The hints are a tie-breaker, never a qualification. Left to admit a row
    # on their own they admit the academic-integrity page, the office-hours
    # page and the deferred-exam policy -- every one of which quotes the
    # outline and none of which IS it. Something has to name the document or
    # carry its grading scheme first -- so they are also not worth COUNTING
    # until the row has qualified.
    if not (named or gradable):
        return 0.0, False, ""
    hints = len(set(m.group(0).lower() for m in _OUTLINE_BODY_HINTS.finditer(
        body[:_OUTLINE_BODY_SCAN])))

    score, why = 0.0, []
    if kind == "outline":
        # The extension said so during the scrape. Still the best single piece
        # of evidence, just no longer the only one.
        score += 100.0
        why.append("Brightspace filed it as the course outline")
    if strong:
        score += 60.0
        why.append("its title names the course outline")
    elif weak:
        score += 25.0
        why.append("its title suggests the outline")
    if gradable:
        score += 40.0
        why.append("it contains a grading scheme that adds up")
    score += min(hints, 4) * 4.0
    if hints:
        why.append("it reads like an outline")
    if _OUTLINE_TITLE_PARTIAL.search(title):
        # A real candidate, never the leading one.
        score -= 30.0
        why.append("it looks like an addition to the outline rather than the outline")
    if len(body.strip()) < _OUTLINE_BODY_MIN:
        # Not a penalty on the document, a statement about what is on file for
        # it: the text still has to be fetched before anything can read it.
        score -= 5.0

    if score <= 0:
        return 0.0, False, ""
    confident = bool(kind == "outline" or strong or (weak and gradable) or (gradable and hints >= 2))
    return score, confident, "; ".join(why[:3])


def _outline_candidates(user_id, course, rows=None):
    """Every row that could be this course's outline, best first.

    One definition, used by the workspace's outline tab and by the analyze
    route's fallback, so the list a student is shown and the document Nexora
    reads can never disagree.
    """
    if rows is None:
        rows = (CourseContent.query.filter_by(user_id=user_id, course_full=course)
                .order_by(CourseContent.updated_at.desc()).all())
    # Title first, so the body-parsing ceiling only ever drops rows that had
    # nothing but their contents going for them.
    ordered = sorted(rows, key=lambda r: (
        0 if str(getattr(r, "content_type", "") or "").lower() == "outline" else
        1 if _OUTLINE_TITLE_STRONG.search(str(getattr(r, "title", "") or "")) else
        2 if _OUTLINE_TITLE_WEAK.search(str(getattr(r, "title", "") or "")) else 3))
    out, parsed = [], 0
    for row in ordered:
        allow = parsed < _OUTLINE_BODY_PARSE_MAX
        score, confident, why = _outline_candidate_score(row, parse_body=allow)
        # Only a row that could actually reach the parser spends the budget.
        # Counting every row spent it on lectures the cheap gate rejects in a
        # microsecond, so a course with forty of them listed first had no
        # budget left for the outline sitting underneath.
        if allow and _outline_body_might_grade(getattr(row, "content_text", "")):
            parsed += 1
        if score > 0:
            out.append({"row": row, "score": score, "confident": confident, "why": why})
    out.sort(key=lambda c: (-c["score"], str(getattr(c["row"], "title", "") or "")))
    return out


def _best_outline_row(user_id, course, rows=None):
    """(row, confident) -- the row to analyse when the student named none.

    `confident` is passed back rather than acted on here: the caller decides,
    because reading a document and offering it are different acts.
    """
    for candidate in _outline_candidates(user_id, course, rows=rows):
        row = candidate["row"]
        if len(str(getattr(row, "content_text", "") or "").strip()) >= _OUTLINE_BODY_MIN:
            return row, candidate["confident"]
    candidates = _outline_candidates(user_id, course, rows=rows)
    if candidates:
        # Nothing has text yet. Hand back the best one anyway: the analyze
        # route answers `needs_content` for it and the extension fetches it.
        return candidates[0]["row"], candidates[0]["confident"]
    return None, False


def _outline_row_for(user_id, course, profile=None):
    """The content row holding this course's outline, or None.

    `profile.source_uid` first: it records a DECISION -- the document the
    student picked in the workspace, or the one whose analysis they confirmed
    -- and a decision outranks a guess. Only with nothing recorded does the
    finder choose.

    Five call sites asked this question five different ways, and two of them
    (`ask_course_ai` and `_build_course_brief`) matched on `content_type`
    alone, which is the EXTENSION's answer from scrape time. So a student who
    picked their outline by hand could get it analysed and then not be able to
    ask it a question: Ask found no text, and an answer with no document behind
    it is exactly the thing `_verify_quote_in_source` exists to prevent.
    """
    if profile is None:
        profile = CourseOutlineProfile.query.filter_by(
            user_id=user_id, course_full=course).first()
    uid = str(getattr(profile, "source_uid", "") or "")
    if uid:
        row = CourseContent.query.filter_by(
            user_id=user_id, course_full=course, source_uid=uid).first()
        if row is not None:
            return row
    row, _confident = _best_outline_row(user_id, course)
    return row


_EMAIL_IN_TEXT = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

# An address that belongs to a desk rather than a person. A student told to
# email "the instructor" at advising@ gets no answer and does not know why.
_EMAIL_NOT_A_PERSON = re.compile(
    r"^(?:info|help|support|admin|office|registrar|advising|advisor|enquir|inquir"
    r"|accommodation|accessibility|webmaster|noreply|no-reply|it|service|support"
    r"|undergrad|graduate|dean|chair|department|dept|general)\b", re.I)

# Who is teaching, as outlines label it. "Instructor of Record" is the formal
# one; "Taught by" and "Lecturer" are the common informal ones.
# "Taught by Dr. Adeyemi" carries no colon, so requiring a separator missed
# it entirely -- found by running this against that shape. The separator is
# optional only after "taught by", which is already a complete phrase; after a
# bare "Instructor" it stays required, or the word in a sentence ("the
# instructor will announce") swallows the rest of the line as a name.
_INSTRUCTOR_LABEL = re.compile(
    r"(?:^|\n)\s*(?:(?:course\s+)?(?:instructor(?:\s+of\s+record)?|professor|lecturer"
    r"|course\s+coordinator)\s*(?:\(s\))?\s*[:\u2013\u2014-]"
    r"|taught\s+by\s*[:\u2013\u2014-]?)\s*([^\n]{2,120})",
    re.I)

# A teaching assistant is not the instructor, and an outline lists both under
# labels that are one word apart.
_TA_LINE = re.compile(r"\b(?:ta|t\.a\.|teaching\s+assistant|marker|tutor)\b", re.I)

_OFFICE_HOURS_LABEL = re.compile(
    r"office\s*hours?\s*(?:are|:|\u2013|\u2014|-)?\s*([^\n]{0,160})", re.I)

# Not anchored to the start of a line: outlines put the whole contact block on
# one line -- "Instructor: Dr. Mbeki  Office: NI 340  Email: ..." -- and
# anchoring missed the office on every one of them. The colon has to sit
# directly after the word, so "office hours:" cannot match this, and
# `_clean_contact_value` cuts the value at whatever label follows it.
_OFFICE_LOCATION_LABEL = re.compile(
    r"\b(?:office\s*location|office|room)\s*[:\u2013\u2014-]\s*([^\n]{2,80})", re.I)

# A person's name, as it survives being pulled off a label line: letters,
# spaces, hyphens, apostrophes and the usual titles. Anything with a digit or
# an @ in it is a room number or an address that ran into the name.
_NAME_SHAPE = re.compile(r"^(?:dr|prof|professor|mr|mrs|ms|mx)?\.?\s*"
                         r"[A-Z][A-Za-z'\u2019.-]*(?:\s+[A-Z][A-Za-z'\u2019.-]*){0,3}$")


def _clean_contact_value(value, limit=160):
    """Trim a value pulled off a label line, or return ''."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = text.strip(" \u2013\u2014-;,:|")
    # A label line often carries the next field after it. Cut at the point
    # another label starts rather than storing "Patel Office: ME 4158 Email:".
    text = re.split(r"\s(?:e-?mail|office|phone|tel|room|website)\s*:", text, 1, re.I)[0]
    return text.strip(" \u2013\u2014-;,:|")[:limit]


def _outline_contacts(text):
    """{instructor, instructor_email, office_hours, office_location} read out of
    an outline deterministically. Any field it cannot answer is ''.

    This is the floor, not the ceiling: it runs with no Gemini key, on the free
    key's 429s, and on a self-hosted install. The model's answer is preferred
    where it survives verification.
    """
    out = {"instructor": "", "instructor_email": "", "office_hours": "",
           "office_location": ""}
    body = str(text or "")
    if not body.strip():
        return out
    # Normalise the line structure only. The VALUES have to stay verbatim or
    # the verification below is checking against something the outline never
    # said.
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in body.splitlines()]
    flat = "\n".join(lines)

    match = _INSTRUCTOR_LABEL.search(flat)
    if match:
        candidate = _clean_contact_value(match.group(1), 120)
        # Strip an address or a phone number that shared the line.
        candidate = _EMAIL_IN_TEXT.sub("", candidate).strip(" ,;|")
        if _NAME_SHAPE.match(candidate):
            out["instructor"] = candidate

    # The address, decided by what is NEAR it rather than by its position: an
    # outline puts the instructor's address on the instructor's line.
    best, best_rank = "", -1
    for found in _EMAIL_IN_TEXT.finditer(flat):
        address = found.group(0)
        local = address.split("@", 1)[0]
        if _EMAIL_NOT_A_PERSON.match(local):
            continue
        line_start = flat.rfind("\n", 0, found.start()) + 1
        line_end = flat.find("\n", found.end())
        line = flat[line_start:line_end if line_end != -1 else len(flat)]
        # Look a little above the address too: "Instructor:" is often its own
        # line with the details indented under it.
        above = flat[max(0, line_start - 160):line_start]
        if _TA_LINE.search(line):
            rank = 0
        elif _INSTRUCTOR_LABEL.search("\n" + line) or re.search(
                r"instructor|professor|lecturer|coordinator", line, re.I):
            rank = 3
        elif re.search(r"instructor|professor|lecturer|coordinator", above, re.I) \
                and not _TA_LINE.search(above):
            rank = 2
        else:
            rank = 1
        if out["instructor"] and out["instructor"].split()[-1].lower() in address.lower():
            # The surname is in the address. That is the strongest tie there is.
            rank += 4
        if rank > best_rank:
            best, best_rank = address, rank
    if best_rank >= 1:
        out["instructor_email"] = best

    match = _OFFICE_HOURS_LABEL.search(flat)
    if match:
        hours = _clean_contact_value(match.group(1))
        if not hours:
            # The label was alone on its line; the hours are the next one.
            tail = flat[match.end():].lstrip("\n")
            hours = _clean_contact_value(tail.split("\n", 1)[0] if tail else "")
        # It has to say something about WHEN, or it is prose about the concept
        # of office hours ("office hours are posted on Brightspace").
        if hours and re.search(r"\d|mon|tue|wed|thu|fri|sat|sun|appointment|by\s+arrangement",
                               hours, re.I):
            out["office_hours"] = hours

    match = _OFFICE_LOCATION_LABEL.search(flat)
    if match:
        where = _clean_contact_value(match.group(1), 80)
        where = _EMAIL_IN_TEXT.sub("", where).strip(" ,;|")
        # "Office: hours are 10-11" is the hours label matching the office one.
        if where and not re.match(r"hours?\b", where, re.I):
            out["office_location"] = where
    return out


def _verify_contacts(parsed, source_text):
    """Keep only contact details the outline actually states.

    A hallucinated email address is the worst thing this extraction can
    produce: a wrong grade is visibly a grade and gets questioned, while a
    plausible address looks exactly like a real one until a student emails it
    about a deferred exam and never hears back. So every value has to appear
    VERBATIM in the source -- `_verify_quote_in_source` applied to a field
    instead of a sentence.

    Anything the model got wrong falls back to the deterministic read rather
    than to nothing, and anything it left blank is filled the same way.
    """
    if not isinstance(parsed, dict):
        return parsed
    body = str(source_text or "")
    squashed = re.sub(r"\s+", " ", body).lower()
    # An address is a TOKEN, and it has to be checked as one. A substring test
    # passes "a.patel@carleton.ca" against an outline that says
    # "anita.patel@carleton.ca", because it is literally a substring of it --
    # so the first version of this check accepted an invented address that
    # differs from the real one by four characters and goes nowhere. Found by
    # running it. Same family as `\bfinal\b` matching "Final Lab Exam".
    stated = {m.group(0).lower() for m in _EMAIL_IN_TEXT.finditer(body)}
    local = _outline_contacts(body)
    for field in ("instructor", "instructor_email", "office_hours", "office_location"):
        value = _clean_contact_value(parsed.get(field), 160)
        keep = ""
        if value:
            if field == "instructor_email":
                keep = value if value.lower() in stated else ""
            elif re.sub(r"\s+", " ", value).lower() in squashed:
                keep = value
        if not keep:
            keep = local.get(field, "")
        parsed[field] = keep
    return parsed


def _outline_request(row):
    return {
        "source_uid": row.source_uid,
        "source_url": row.source_url,
        "download_url": row.source_url,
        "title": row.title,
        "file_name": row.title,
        "course": row.course_full,
    }

@app.route("/api/copilot/status", methods=["GET"])
@login_required
def copilot_status():
    """Report Gemini configuration without exposing any secret value."""
    connected = bool(
        os.environ.get("GEMINI_API_KEY", "").strip()
        or os.environ.get("GOOGLE_API_KEY", "").strip()
    )
    return jsonify({
        "connected": connected,
        "provider": "Gemini",
        "model": os.environ.get("GEMINI_MODEL", "gemini-3.6-flash"),
    })



def _tokenize_query(value):
    return {w for w in re.findall(r"[a-z0-9]+", (value or "").lower()) if len(w) > 2}


def _select_course_content(user_id, prompt, limit=8):
    """Rank imported content against a natural-language request without inventing a match."""
    rows = CourseContent.query.filter_by(user_id=user_id).order_by(CourseContent.updated_at.desc()).limit(500).all()
    terms = _tokenize_query(prompt)
    explicit_course = None
    course_match = re.search(r"\b([A-Za-z]{2,5})\s*[- ]?\s*(\d{3,4}[A-Za-z]?)\b", prompt or "")
    if course_match:
        explicit_course = _normalize_course_code(f"{course_match.group(1)} {course_match.group(2)}")
    lecture_numbers = set(re.findall(r"(?:lecture|lesson|week|module|chapter|slides?)\s*#?\s*(\d{1,3})", (prompt or "").lower()))

    def _clean(value):
        # Brightspace-sourced titles sometimes carry non-breaking spaces or other invisible
        # unicode whitespace that don't behave like a normal space under \b / \s in regex.
        return re.sub(r"[\s\u00a0\u200b\u2007\u202f]+", " ", (value or ""))

    ranked = []
    for row in rows:
        if explicit_course and _normalize_course_code(row.course_full) != explicit_course:
            continue
        hay = _clean(f"{row.course_full} {row.title} {row.module_name} {row.content_type}").lower()
        score = 0
        for term in terms:
            if term in hay:
                score += 4 if term in _clean(row.title).lower() else 2
        if row.content_type == 'lecture' and re.search(r"\b(explain|teach|summari[sz]e|lecture|slides?|week|module)\b", (prompt or '').lower()):
            score += 5
        if lecture_numbers and any(re.search(rf"\b{re.escape(n)}\b", hay) for n in lecture_numbers):
            score += 12
        if score:
            ranked.append((score, row.updated_at or datetime.min, row))
    ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)
    results = [r for _, _, r in ranked[:limit]]
    # If the student named a specific lecture number, prefer results that literally contain
    # it in the title/module — but never fall back to an empty list just because that stricter
    # check missed on formatting; the scored ranking above already required the number to be
    # present in the title/module to get here, so `results` is a safe fallback rather than
    # silently telling the student nothing was found.
    if lecture_numbers:
        exact = []
        for row in results:
            hay = _clean(f"{row.title} {row.module_name}").lower()
            if any(re.search(rf"(?:lecture|lesson|week|module|chapter|slides?)?\s*#?\s*{re.escape(n)}\b", hay) for n in lecture_numbers):
                exact.append(row)
        return exact or results
    return results



def _gemini_image_to_outline_text(raw, mime_type, prompt=None, models=None):
    """Read a grading screenshot with Gemini Vision.

    This uses the REST API's canonical camelCase fields (inlineData / mimeType).  The
    previous implementation used snake_case protobuf names, which caused PNG/JPG
    uploads to fail on the live Gemini endpoint even though text-only calls worked.
    """
    api_key=(os.environ.get('GEMINI_API_KEY','').strip() or os.environ.get('GOOGLE_API_KEY','').strip())
    if not api_key:
        raise RuntimeError('Gemini is not configured for screenshot reading.')

    # The default chain is ordered for reading a course OUTLINE -- dense prose
    # with grading rules, where flash-lite is documented as the model that drops
    # things. A caller reading something simpler may hand in its own order.
    models=models or _gemini_model_candidates(vision=True)

    # The default asks for an outline; an exam timetable is a different document
    # with the same need -- transcribe, do not summarise. The model chain, the
    # retries and the timeout ceiling are the valuable part and are shared.
    prompt=prompt or (
        "Read this university course-outline screenshot exactly. Transcribe all visible text and preserve the "
        "logical table rows. Pay special attention to assessment names, weights, alternative grading options, "
        "minimum final/test/lab requirements, attendance rules, bonus rules, prerequisite letter-grade rules, "
        "and words such as Assessment Distribution, Grade Distribution, Evaluation, or Marking Scheme. "
        "Do not summarize, omit, or infer missing text. Return plain text only."
    )
    encoded=base64.b64encode(raw).decode('ascii')
    body={
        'contents':[{'role':'user','parts':[{'text':prompt},{'inlineData':{'mimeType':mime_type,'data':encoded}}]}],
        'generationConfig':{'temperature':0.0,'maxOutputTokens':8192},
    }
    last_error=None
    for model in models:
        endpoint=("https://generativelanguage.googleapis.com/v1beta/models/"+
                  urllib.parse.quote(model,safe='')+":generateContent?key="+urllib.parse.quote(api_key,safe=''))
        # Same reasoning as the text pipeline: a 120s timeout x 3 attempts x 5
        # model candidates gave a worst-case of ~30 minutes for reading a
        # single screenshot, before the 3-call facts/compile/audit pipeline
        # even starts. Image OCR genuinely can take a little longer than a
        # pure-text call, so this keeps a more generous timeout than the text
        # pipeline, but still caps the failure-path ceiling hard. A normal
        # successful read still completes in a few seconds either way.
        for attempt in range(2):
            try:
                req=urllib.request.Request(endpoint,data=json.dumps(body).encode('utf-8'),headers={'Content-Type':'application/json'},method='POST')
                with urllib.request.urlopen(req,timeout=45) as response:
                    result=json.loads(response.read().decode('utf-8'))
                parts=((((result.get('candidates') or [{}])[0].get('content') or {}).get('parts')) or [])
                text_value='\n'.join(x.get('text','') for x in parts if isinstance(x,dict)).strip()
                if len(text_value)<40:
                    raise ValueError('Gemini returned too little readable text.')
                return text_value
            except urllib.error.HTTPError as exc:
                detail=_gemini_http_detail(exc)
                last_error=RuntimeError(f'{model}: HTTP {exc.code}: {detail}')
                if exc.code in (429,500,502,503,504) and attempt<1:
                    time.sleep(1.5*(attempt+1)); continue
                break
            except (urllib.error.URLError,TimeoutError,ValueError) as exc:
                last_error=exc
                if attempt<1:
                    time.sleep(1.5*(attempt+1)); continue
                break
    raise RuntimeError(f'Gemini Vision could not read the screenshot: {last_error or "unknown error"}')

def _extract_uploaded_course_file(upload):
    filename = secure_filename(upload.filename or 'lecture-file')
    raw = upload.read()
    if not raw:
        raise ValueError('The Brightspace file was empty.')
    if len(raw) > 30 * 1024 * 1024:
        raise ValueError('This lecture is larger than the 30 MB processing limit.')
    suffix = Path(filename).suffix.lower()
    # Brightspace download endpoints sometimes return extensionless names. Detect common formats by file signature.
    if suffix in {'', '.bin'}:
        if raw.startswith(b'%PDF'):
            suffix = '.pdf'
            filename = f"{Path(filename).stem or 'lecture'}.pdf"
        elif raw.startswith(b'PK\x03\x04'):
            # PPTX and DOCX are both ZIP containers. Inspect package markers.
            try:
                with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                    names = set(archive.namelist())
                if any(name.startswith('ppt/') for name in names):
                    suffix = '.pptx'
                    filename = f"{Path(filename).stem or 'lecture'}.pptx"
                elif any(name.startswith('word/') for name in names):
                    suffix = '.docx'
                    filename = f"{Path(filename).stem or 'lecture'}.docx"
            except Exception:
                pass
    text_parts = []
    if suffix == '.pdf':
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(raw))
        for index, page in enumerate(reader.pages[:250], 1):
            extracted = (page.extract_text() or '').strip()
            if extracted:
                text_parts.append(f"[Page {index}]\n{extracted}")
    elif suffix in {'.pptx', '.ppt'}:
        if suffix == '.ppt':
            raise ValueError('Legacy .ppt files must be converted to .pptx by Brightspace or the instructor.')
        from pptx import Presentation
        deck = Presentation(io.BytesIO(raw))
        for index, slide in enumerate(deck.slides[:300], 1):
            chunks = []
            for shape in slide.shapes:
                if hasattr(shape, 'text') and shape.text and shape.text.strip():
                    chunks.append(shape.text.strip())
                if getattr(shape, 'has_table', False):
                    for table_row in shape.table.rows:
                        chunks.append(' | '.join(cell.text.strip() for cell in table_row.cells))
            notes = ''
            try:
                notes = slide.notes_slide.notes_text_frame.text.strip()
            except Exception:
                pass
            if notes:
                chunks.append(f"Speaker notes: {notes}")
            if chunks:
                text_parts.append(f"[Slide {index}]\n" + '\n'.join(chunks))
    elif suffix == '.docx':
        from docx import Document
        doc = Document(io.BytesIO(raw))
        text_parts.extend(p.text.strip() for p in doc.paragraphs if p.text.strip())
        for table in doc.tables:
            for row in table.rows:
                text_parts.append(' | '.join(cell.text.strip() for cell in row.cells))
    elif suffix in {'.png', '.jpg', '.jpeg', '.webp'}:
        ocr=''
        local_error=None
        vision_bytes, vision_mime = raw, {'.png':'image/png','.jpg':'image/jpeg',
                                          '.jpeg':'image/jpeg','.webp':'image/webp'}[suffix]

        # Prepare the image once, whatever reads it afterwards. This used to sit
        # behind "pytesseract is importable", so a deployment without the
        # Tesseract binary did the work and threw it away, and one without the
        # package skipped scaling altogether.
        if Image is not None:
            try:
                image=Image.open(io.BytesIO(raw))
                image=ImageOps.exif_transpose(image)
                if image.mode not in ('RGB', 'L'):   # palette and RGBA resample badly
                    image=image.convert('RGB')
                longest=max(image.size)
                if longest > OCR_MAX_EDGE:
                    scale=OCR_MAX_EDGE/longest
                    image=image.resize((max(1,int(image.width*scale)),
                                        max(1,int(image.height*scale))), Image.LANCZOS)
                elif longest < OCR_MIN_EDGE:
                    scale=OCR_MIN_EDGE/longest
                    image=image.resize((int(image.width*scale),int(image.height*scale)))

                # Vision gets this, not the original. The raw file can be many
                # megabytes, and base64 adds a third on top of that for one POST.
                shrunk=io.BytesIO()
                image.convert('RGB').save(shrunk,'JPEG',quality=82,optimize=True)
                if shrunk.tell() < len(raw):
                    vision_bytes, vision_mime = shrunk.getvalue(), 'image/jpeg'

                gray=ImageOps.grayscale(image)
                image=None
                gray=ImageEnhance.Contrast(gray).enhance(1.7)
                gray=gray.filter(ImageFilter.SHARPEN)
            except Exception as exc:
                gray=None
                local_error=exc
        else:
            gray=None

        if gray is not None and pytesseract is not None:
            try:
                ocr=pytesseract.image_to_string(gray, config='--oem 3 --psm 3')
                if len(ocr.strip()) < 80 or len(re.findall(r'\d{1,3}(?:\.\d+)?\s*%',ocr)) < 2:
                    alternate=pytesseract.image_to_string(gray, config='--oem 3 --psm 11')
                    if len(re.findall(r'\d{1,3}(?:\.\d+)?\s*%',alternate)) > len(re.findall(r'\d{1,3}(?:\.\d+)?\s*%',ocr)):
                        ocr=alternate
            except Exception as exc:
                local_error=exc
        gray=None
        # Render deployments may not include the Tesseract system binary. Gemini Vision is
        # therefore a real fallback, not a fake success path.
        if len(ocr.strip()) < 80 or len(re.findall(r'\d{1,3}(?:\.\d+)?\s*%',ocr)) < 2:
            mime=vision_mime
            try:
                ocr=_gemini_image_to_outline_text(vision_bytes,mime)
            except Exception as gemini_exc:
                detail=f' Local OCR: {local_error}.' if local_error else ''
                raise ValueError('Nexora could not read this screenshot. Use a clearer image or upload the PDF/DOCX.'+detail+f' Gemini Vision: {gemini_exc}')
        text_parts.append('[Outline screenshot OCR]\n'+ocr)
    elif suffix in {'.txt', '.md', '.csv', '.py', '.java', '.c', '.cpp', '.js', '.html'}:
        text_parts.append(raw.decode('utf-8', errors='replace'))
    else:
        raise ValueError(f'Automatic file reading does not yet support {suffix or "this file type"}.')
    text = '\n\n'.join(x for x in text_parts if x).strip()
    if not text:
        raise ValueError('No readable text was found. Upload a clearer PDF, DOCX, or high-resolution PNG/JPG screenshot.')
    return filename, text[:500000], hashlib.sha256(raw).hexdigest(), len(raw)


@app.route('/api/sync/process-content', methods=['POST'])
# Bearer token in a header, no session cookie: there is no cookie for a
# cross-site page to make the browser attach, and the extension has no page of
# ours to read a CSRF token from.
@csrf_exempt
# Gemini Vision reads any image whose local OCR comes back thin, and Render
# ships no Tesseract binary, so in production every image that arrives here is
# a Gemini call. This was the only Gemini-backed route with neither a limit nor
# an entitlement check, bounded only by the global 600/hour.
#
# It is safe to put the ordinary AI budget on it because this is NOT a bulk
# sync path: `fetchAndProcessLecture` runs one file at a time, driven by
# NEXORA_FETCH_AND_PROCESS_LECTURE when a `needs_content` branch asks the
# extension for one specific document the student is trying to use. The limiter
# keys on the bearer token here, not the address -- see `_rate_limit_identity`.
@ai_limit
def process_course_content_file():
    """Receive one temporary Brightspace file from Nexora Sync, extract text, then discard the bytes."""
    user = _extension_user_from_request()
    if not user:
        return jsonify({'error': 'Invalid or missing extension token.'}), 401
    # The other six token-authenticated sync routes all do this and this one
    # did not, so an expired account could still spend Gemini quota through the
    # one route that reaches Vision. Latent while BILLING_ENABLED is off, live
    # the day it is turned on.
    access = _entitlement(user)
    if not access['active']:
        return jsonify({'error': access['message'], 'code': 'subscription_required'}), 402
    source_uid = str(request.form.get('source_uid') or '')[:255]
    if not source_uid:
        return jsonify({'error': 'Missing source_uid.'}), 400
    row = CourseContent.query.filter_by(user_id=user.id, source_uid=source_uid).first()
    if not row:
        return jsonify({'error': 'This imported lecture could not be found in Nexora.'}), 404
    upload = request.files.get('file')
    if not upload:
        return jsonify({'error': 'No lecture file was received.'}), 400
    try:
        filename, extracted, file_hash, size = _extract_uploaded_course_file(upload)
    except ValueError as exc:
        return jsonify({'error': str(exc), 'stage': 'extract'}), 422
    except Exception as exc:
        app.logger.exception('Unexpected lecture extraction failure for %s', source_uid)
        return jsonify({
            'error': 'Nexora received the lecture but could not read its file format. Try syncing again or ask the professor to provide PDF/PPTX.',
            'stage': 'extract',
            'detail': type(exc).__name__,
        }), 422
    try:
        extracted = _sanitize_extracted_text(extracted)
        row.content_text = extracted
        row.content_hash = _content_payload_hash({
            'title': row.title, 'content_type': row.content_type, 'source_url': row.source_url,
            'content_text': extracted, 'module_name': row.module_name, 'published_at': row.published_at,
        })
        row.updated_at = datetime.utcnow()
        existing = SyncedFile.query.filter_by(user_id=user.id, source_uid=source_uid).first()
        if not existing:
            existing = SyncedFile(id=uuid4().hex, user_id=user.id, source_uid=source_uid, course_full=row.course_full)
            db.session.add(existing)
        existing.original_source_url = row.source_url
        existing.file_name = filename
        existing.mime_type = upload.mimetype or ''
        existing.file_size = size
        existing.content_hash = file_hash
        existing.stored_url = ''
        existing.updated_at = datetime.utcnow()
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        app.logger.exception('Lecture text persistence failed for %s', source_uid)
        return jsonify({
            'error': 'The lecture was read successfully, but Nexora could not save its extracted text.',
            'stage': 'database',
            'detail': type(exc).__name__,
        }), 500
    return jsonify({
        'ok': True,
        'source_uid': source_uid,
        'title': row.title,
        'characters': len(extracted),
        'file_name': filename,
        'temporary_file_deleted': True,
        'cached_as_text_only': True,
    })


def _copilot_course(prompt, history, user_id):
    """Which course the student means: the workspace prefix, a code in the
    message, then a code anywhere in the recent conversation."""
    known = _known_course_codes(user_id)
    def _find(text):
        for m in re.finditer(r"\b([A-Za-z]{2,5})\s*[- ]?\s*(\d{3,4}[A-Za-z]?)\b", text or ""):
            code = _normalize_course_code(f"{m.group(1)} {m.group(2)}")
            if code in known:
                return code
        return ""
    m = re.match(r"\s*Course:\s*([A-Za-z0-9 -]{4,20})\.", prompt or "")
    if m and _normalize_course_code(m.group(1)) in known:
        return _normalize_course_code(m.group(1))
    found = _find(prompt)
    if found:
        return found
    for item in reversed(history or []):
        if isinstance(item, dict):
            found = _find(str(item.get("content") or ""))
            if found:
                return found
    return ""


def _copilot_amend_outline(user_id, prompt, history, images):
    """The tutor's side of "add this to the outline": find the text, find the
    course, amend, and say what changed."""
    course = _copilot_course(prompt, history, user_id)
    question = re.sub(r"^\s*Course:\s*[A-Za-z0-9 -]{4,20}\.\s*(?:Student question:\s*)?", "", prompt or "", flags=re.I)
    # The text to add: what came with the message, a screenshot attached to
    # it, or -- "add it" -- what the student pasted a turn earlier.
    without_command = _AMEND_INTENT.sub("", question).strip(" .:\n")
    text, label = "", "Added by the student"
    if len(without_command) >= 40:
        text = without_command
    elif images:
        parts = []
        for image in images[:4]:
            try:
                parts.append(_gemini_image_to_outline_text(base64.b64decode(image["data"]), image["mime_type"]))
            except Exception as exc:
                app.logger.warning("Amendment screenshot read failed: %s", exc)
        text, label = "\n".join(p for p in parts if p).strip(), "Added by the student from a screenshot"
    else:
        turns = [t for t in (history or []) if isinstance(t, dict) and str(t.get("content") or "").strip()]
        for turn in reversed(turns):
            content = str(turn.get("content") or "").strip()
            if turn.get("role") == "user" and len(content) >= 40 and not _wants_outline_amendment(content) \
                    and not content.lower().startswith("explain the attached image"):
                text = content
                break
            if turn.get("role") == "assistant" and len(content) >= 40:
                # The student showed a screenshot and the tutor read it back;
                # that reading is the only copy of the text we have.
                text, label = content, "Added by the student, as the tutor read it from a screenshot"
                break
    if not course:
        return {"answer": "Which course is this for? Say the course code with it -- for example \"add this to the BIOL 1103 outline\".",
                "grounded": True, "sources": []}
    if not text:
        return {"answer": f"Paste the text you want added to the {course} outline (or attach the screenshot) and say \"add this to the outline\".",
                "grounded": True, "sources": []}
    try:
        result = _amend_course_outline(user_id, course, text, label)
    except ValueError as exc:
        return {"answer": str(exc), "grounded": True, "sources": []}
    link = url_for("grade_calculator", course=course)
    if result["changed"]:
        lines = "\n".join(f"- {c}" for c in result["changed"])
        answer = (f"Done — added to the **{course}** grading policy on file:\n\n{lines}\n\n"
                  f"{result['summary']}\n\n"
                  f"Check it in the [grade calculator]({link}); a bonus is additive, so it only ever adds to your mark.")
    else:
        answer = (f"I have kept that with the **{course}** outline, but nothing in it changes the grading scheme "
                  f"({result['summary'] or 'no weights, bonuses or minimums are stated'}). "
                  f"If it should have, tell me what the text says in one sentence -- for example \"a 1% bonus on the lab grade for completing 6 of 8 quizzes\".")
    return {"answer": answer, "grounded": True, "sources": [], "outline_changed": result["changed"], "course": course}


@app.route("/api/copilot", methods=["POST"])
@ai_limit
@login_required
def copilot():
    """Conversational, semester-aware Nexora AI powered by Gemini."""
    payload = request.get_json(silent=True) or {}
    prompt = (payload.get("message") or "").strip()
    images = payload.get('images') or []
    if not isinstance(images, list):
        images = []
    images = images[:4]
    if not prompt and not images:
        return jsonify({"error": "Ask me something or attach an image first."}), 400

    validated_images = []
    total_image_bytes = 0
    for image in images:
        if not isinstance(image, dict):
            continue
        mime = str(image.get('mime_type') or '').lower().strip()
        data = str(image.get('data') or '').strip()
        if mime not in {'image/jpeg','image/png','image/webp','image/gif'} or not data:
            continue
        try:
            raw_size = (len(data) * 3) // 4
        except Exception:
            continue
        total_image_bytes += raw_size
        if total_image_bytes > 8 * 1024 * 1024:
            return jsonify({'error': 'Attached images are too large. Keep the total under 8 MB.'}), 413
        validated_images.append({'mime_type': mime, 'data': data})

    tasks = sort_cards(build_grouped_cards(load_tasks()))
    upcoming = []
    overdue = []
    for task in tasks:
        left = days_until(task.get("main_due_raw", ""))
        if left is not None and left < 0:
            overdue.append(task)
        elif left is not None and left <= 14:
            upcoming.append(task)

    history = payload.get("history") or []
    if not isinstance(history, list):
        history = []
    history = history[-10:]
    first_name = (current_user.name or "Student").split()[0]

    # "Add this to the course outline" is an instruction, not a question. It
    # used to reach the model, which answered that it had no access to edit
    # the outline. It does now: the text is read, the scheme on file is
    # amended, and the reply says exactly what changed. No chat call is made.
    if _wants_outline_amendment(prompt):
        return jsonify(_copilot_amend_outline(current_user.id, prompt, history, validated_images))

    api_key = (
        os.environ.get("GEMINI_API_KEY", "").strip()
        or os.environ.get("GOOGLE_API_KEY", "").strip()
    )
    if not api_key:
        return jsonify({
            "error": "Gemini is not connected to this service. Add GEMINI_API_KEY to the Render web service, then redeploy."
        }), 503

    matched_content = _select_course_content(current_user.id, prompt)
    lecture_intent = bool(re.search(r"\b(explain|teach|summari[sz]e|break down|quiz me|flashcards?).{0,80}\b(lecture|slides?|week|module|chapter)\b|\b(lecture|slides?|week|module|chapter).{0,80}\b(explain|teach|summari[sz]e|break down|quiz|flashcards?)\b", prompt.lower()))
    primary = matched_content[0] if matched_content else None
    explicit_lecture_number = re.search(r'(?:lecture|lesson|week|module|chapter|slides?)\s*#?\s*(\d{1,3})', prompt.lower())
    if lecture_intent and explicit_lecture_number and not primary:
        return jsonify({
            'answer': f"I couldn't find Lecture {explicit_lecture_number.group(1)} in this course yet. I won't guess using a different file. Run Nexora Sync or choose a lecture that appears in the workspace.",
            'grounded': False,
            'sources': [],
        }), 200
    if lecture_intent and primary and len((primary.content_text or '').strip()) < 120:
        return jsonify({
            "answer": f"I found {primary.title} in {primary.course_full}. I’m securely fetching and reading it from Brightspace now…",
            "needs_content": True,
            "content_request": {
                "source_uid": primary.source_uid,
                "source_url": primary.source_url,
                "download_url": primary.source_url,
                "title": primary.title,
                "file_name": primary.title,
                "course": primary.course_full,
            },
        }), 409

    semester_context = {
        "student_first_name": first_name,
        "today": date.today().isoformat(),
        "tasks": [{
            "title": task.get("title", "Task"),
            "course": task.get("course_full", "OTHER"),
            "due": task.get("main_due_raw", ""),
        } for task in tasks[:40]],
        "matched_course_content": [{
            "course": row.course_full,
            "title": row.title,
            "type": row.content_type,
            "module": row.module_name,
            "text": (row.content_text or '')[:45000],
        } for row in matched_content[:3] if (row.content_text or '').strip()],
    }

    contents = []
    for item in history:
        role = item.get("role") if isinstance(item, dict) else None
        content = item.get("content") if isinstance(item, dict) else None
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            contents.append({
                "role": "model" if role == "assistant" else "user",
                "parts": [{"text": content[:4000]}],
            })
    user_parts = [{"text": (prompt or 'Please explain the attached image in the context of this course.')[:6000]}]
    for image in validated_images:
        user_parts.append({"inline_data": {"mime_type": image['mime_type'], "data": image['data']}})
    contents.append({"role": "user", "parts": user_parts})

    # The chain, not one model. This called gemini-3.6-flash alone, with full
    # thinking, and on a 429 slept and retried the SAME model three times --
    # 4.5s of sleeping and then an error, on a key where 3.6 answers 429 two
    # calls in three. A tutor that fails or takes forty seconds is one nobody
    # asks twice. GEMINI_MODEL, if set, still goes first.
    preferred = os.environ.get("GEMINI_MODEL", "").strip()
    models = _usable_gemini_models(([preferred] if preferred else []) + [m for m in _QUICK_MODELS if m != preferred])
    system_instruction = (
        "You are Nexora AI, a high-quality conversational academic tutor for university students. "
        "Answer naturally, directly, and intelligently. Explain academic topics, brainstorm, write, reason, "
        "and help plan the student's semester. Use the supplied semester context only when relevant. Never "
        "invent course dates, deadlines, grades, or facts that are absent from the context. For ordinary questions, be direct. "
        "When the student asks to explain, teach, summarize, quiz, or create flashcards from a lecture, give a complete university-tutor response: follow the source order, cover every major concept, equation, example, diagram description and common mistake, and finish with takeaways and practice questions. Never reduce a full lecture explanation to one paragraph. Do not repeat a canned introduction. The current version "
        "does not have live web search, so clearly say when a question requires current information rather "
        "than pretending it is up to date.\n\n"
        "FORMATTING: Respond in Markdown. Use `##`/`###` headers to break up multi-part explanations, "
        "bullet or numbered lists for steps/enumerations, and **bold** for key terms. Keep prose paragraphs "
        "short. When generating a quiz, format each question as a numbered list item with lettered options "
        "on their own lines, and put the answer key in a final '### Answer key' section rather than inline. "
        "When generating flashcards, format each one as '**Q:** ... / **A:** ...' on separate lines.\n\n"
        "SLIDE / PAGE CITATIONS: The matched_course_content text below is pre-tagged with markers like "
        "'[Slide 4]' or '[Page 12]' showing exactly where each chunk of material came from. Whenever your "
        "explanation, quiz question, or flashcard draws on a specific tagged chunk, cite it inline in the "
        "exact form '(Slide 4)' or '(Page 12)' right after the relevant sentence, using the number from the "
        "nearest preceding marker in the source text. Cite every distinct claim you pull from the material — "
        "do not bundle multiple slides into one citation. Never invent a slide or page number that isn't "
        "present in the source text, and never cite a slide/page if you're answering from general knowledge "
        "instead of the supplied material.\n\n"
        f"CURRENT STUDENT CONTEXT:\n{json.dumps(semester_context, ensure_ascii=False)}"
    )

    def request_for(model):
        config = {
            "temperature": 0.7,
            "maxOutputTokens": 8192 if lecture_intent else 2200,
        }
        # Low thinking: measured at half the latency of the default on an
        # explanation task with the same coverage. Full thinking is for the
        # outline pipeline, where the reasoning is the product.
        if _THINKING_LEVEL_MODELS.match(model):
            config["thinkingConfig"] = {"thinkingLevel": "low"}
        body = json.dumps({
            "system_instruction": {"parts": [{"text": system_instruction}]},
            "contents": contents,
            "generationConfig": config,
        }).encode("utf-8")
        endpoint = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{urllib.parse.quote(model, safe='')}:generateContent?key="
            f"{urllib.parse.quote(api_key, safe='')}"
        )
        return urllib.request.Request(endpoint, data=body, headers={"Content-Type": "application/json"}, method="POST")

    try:
        result = None
        last_http_error = None
        for model in models:
            try:
                with urllib.request.urlopen(request_for(model), timeout=90) as response:
                    result = json.loads(response.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as retry_exc:
                last_http_error = retry_exc
                if retry_exc.code in (429, 500, 502, 503, 504):
                    # Park it the way _gemini_json does and move straight on;
                    # the next model answers in the time a sleep would have cost.
                    _mark_gemini_model_unavailable(
                        model, _QUOTA_COOLDOWN_SECONDS if retry_exc.code == 429 else _OVERLOADED_COOLDOWN_SECONDS)
                    continue
                raise
            except (urllib.error.URLError, TimeoutError):
                _mark_gemini_model_unavailable(model, _OVERLOADED_COOLDOWN_SECONDS)
                continue
        if result is None and last_http_error:
            raise last_http_error
        if result is None:
            raise urllib.error.URLError("every model timed out")

        candidates = result.get("candidates") or []
        if not candidates:
            block_reason = ((result.get("promptFeedback") or {}).get("blockReason") or "").strip()
            if block_reason:
                return jsonify({"error": f"Gemini could not answer this request ({block_reason})."}), 400
            raise ValueError("Gemini returned no candidates")

        parts = (((candidates[0].get("content") or {}).get("parts")) or [])
        answer = "\n".join(
            part.get("text", "").strip()
            for part in parts
            if isinstance(part, dict) and part.get("text", "").strip()
        ).strip()
        if not answer:
            raise ValueError("Gemini returned no text")

        raw_citations = re.findall(r"\((Slide|Page)\s+(\d{1,4})\)", answer, flags=re.IGNORECASE)
        seen_citations = set()
        citations = []
        for kind, number in raw_citations:
            label = f"{kind.capitalize()} {number}"
            if label in seen_citations:
                continue
            seen_citations.add(label)
            citations.append({"label": label, "kind": kind.lower(), "number": int(number)})
        citations.sort(key=lambda c: (c["kind"], c["number"]))

        return jsonify({
            "answer": answer,
            "mode": "gemini",
            "grounded": bool(semester_context.get("matched_course_content")),
            "sources": [{"course": x["course"], "title": x["title"], "module": x["module"]} for x in semester_context.get("matched_course_content", [])],
            "citations": citations,
            "meta": {"upcoming": len(upcoming), "overdue": len(overdue), "tasks": len(tasks)},
        })
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        app.logger.error("Gemini API HTTP %s: %s", exc.code, detail[:1600])
        if exc.code == 429:
            message = "Gemini's rate limit is temporarily exhausted. Wait a moment and try again."
            status = 429
        elif exc.code in (401, 403):
            message = "Gemini rejected the API key. Check GEMINI_API_KEY in Render."
            status = 502
        elif exc.code == 400:
            message = "Gemini rejected this request or model. Check GEMINI_MODEL in Render."
            status = 502
        else:
            message = f"Gemini returned an API error ({exc.code}). Please try again."
            status = 502
        return jsonify({"error": message}), status
    except urllib.error.URLError as exc:
        app.logger.error("Gemini connection error: %s", str(exc)[:1200])
        return jsonify({"error": "Nexora could not reach Gemini right now. Please try again."}), 502
    except Exception as exc:
        app.logger.exception("Gemini Copilot error: %s", exc)
        return jsonify({"error": "Gemini could not respond right now. Please try again."}), 502


# Deliberately permissive: it rejects addresses that cannot be real rather than
# trying to decide which exotic-but-valid ones are. The only address that truly
# validates an email is one that receives mail.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+(\.[^@\s.]+)+$")

MIN_PASSWORD_LENGTH = 8


def _password_problem(password):
    """Return a message explaining why a password is unusable, or '' if it is fine.

    Signup previously accepted any non-empty string, so "a" was a valid password
    protecting a student's entire academic record. Length is the property that
    actually resists guessing; composition rules mostly push people toward
    predictable substitutions, so this checks length and nothing else.
    """
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Choose a password of at least {MIN_PASSWORD_LENGTH} characters."
    if len(password) > 200:
        return "That password is too long. Use 200 characters or fewer."
    if not password.strip():
        return "Your password cannot be only spaces."
    return ""


def _hash_reset_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@app.route("/forgot-password", methods=["GET", "POST"])
@limiter.limit("5 per hour; 20 per day")
def forgot_password():
    if current_user.is_authenticated:
        return redirect(url_for("home"))
    if request.method == "GET":
        return render_template("forgot_password.html", configured=email_is_configured(),
                               support_email=SUPPORT_EMAIL)

    email = (request.form.get("email") or "").strip().lower()
    # The same answer regardless of whether the account exists: anything else
    # turns this form into a way to discover who has an account here.
    sent_message = ("If an account exists for that address, a reset link is on its way. "
                    "The link expires in one hour.")
    if not email_is_configured():
        return render_template("forgot_password.html", configured=False,
                               support_email=SUPPORT_EMAIL)

    user = User.query.filter_by(email=email).first()
    if not user:
        # The REPLY stays identical -- saying "no such account" turns this form
        # into a way to check who has one. But the operator needs to be able to
        # tell "no account" from "the mail failed", and from the outside those
        # look the same: a 200 and nothing in the inbox. This took a round trip
        # through the logs to work out the first time it happened.
        app.logger.info("Password reset asked for an address with no account; nothing sent.")
    if user:
        PasswordResetToken.query.filter_by(user_id=user.id, used_at=None).delete()
        token = secrets.token_urlsafe(32)
        db.session.add(PasswordResetToken(
            id=uuid4().hex, user_id=user.id, token_hash=_hash_reset_token(token),
            expires_at=datetime.utcnow() + PASSWORD_RESET_TTL))
        db.session.commit()
        link = url_for("reset_password", token=token, _external=True)
        send_email(
            user.email,
            "Reset your Nexora password",
            f"Hi {user.name},\n\n"
            f"Use this link to choose a new password:\n{link}\n\n"
            "The link works once and expires in one hour.\n\n"
            "If you did not ask for this, you can ignore this email -- your password has not changed.\n",
        )
    return render_template("forgot_password.html", configured=True, sent=sent_message)


@app.route("/api/password", methods=["POST"])
@limiter.limit("10 per hour; 30 per day")
@login_required
def change_password():
    """Change your own password while signed in.

    The profile page said this was "not built yet" and offered /forgot-password
    instead -- which redirects a signed-in user straight to the dashboard, so
    the one link on the one page that mentioned passwords could never work for
    the only people who could see it. A student who simply wanted to change
    their password had no way to, and the fallback was to log out and claim to
    be locked out.

    The current password is required. Without it, anyone who finds an unlocked
    laptop owns the account permanently rather than until it is locked again.
    """
    data = request.get_json(silent=True) or {}
    current = str(data.get("current") or "")
    new_password = str(data.get("new") or "")

    if not check_password_hash(current_user.password_hash, current):
        return jsonify({"error": "That is not your current password."}), 400
    problem = _password_problem(new_password)
    if problem:
        return jsonify({"error": problem}), 400
    if check_password_hash(current_user.password_hash, new_password):
        return jsonify({"error": "That is the password you already have."}), 400

    current_user.password_hash = generate_password_hash(new_password)
    # Any outstanding reset link is stale the moment the password changes --
    # otherwise an old email in an inbox still opens the account.
    PasswordResetToken.query.filter_by(user_id=current_user.id, used_at=None).delete()
    db.session.commit()
    return jsonify({"ok": True, "message": "Password changed."})


@app.route("/api/password/email-link", methods=["POST"])
@limiter.limit("5 per hour; 15 per day")
@login_required
def email_my_reset_link():
    """Send a reset link to your own address while signed in.

    /forgot-password exists for someone who cannot get in, and it redirects an
    authenticated user to the dashboard -- which is right for that route and
    meant a signed-in student had no way to ask for the email at all. They can
    change it on the profile directly, but some people would rather do it from
    a link, and taking that away was a loss.

    It goes to the address on the account and nowhere else: a field here would
    be a way to send Nexora-branded mail to anyone.
    """
    if not email_is_configured():
        return jsonify({"error": "Email is not set up yet, so Nexora cannot send "
                                 "the link. Change your password here instead."}), 503

    PasswordResetToken.query.filter_by(user_id=current_user.id, used_at=None).delete()
    token = secrets.token_urlsafe(32)
    db.session.add(PasswordResetToken(
        id=uuid4().hex, user_id=current_user.id, token_hash=_hash_reset_token(token),
        expires_at=datetime.utcnow() + PASSWORD_RESET_TTL))
    db.session.commit()
    link = url_for("reset_password", token=token, _external=True)
    sent = send_email(
        current_user.email,
        "Reset your Nexora password",
        f"Hi {current_user.name},\n\n"
        f"Use this link to choose a new password:\n{link}\n\n"
        "The link works once and expires in one hour.\n\n"
        "If you did not ask for this, you can ignore this email -- your password "
        "has not changed.\n",
    )
    if not sent:
        # Signed in, so there is no account to hide: say what happened instead
        # of the deliberately vague answer /forgot-password has to give.
        return jsonify({"error": "Nexora could not send that email. Check the mail "
                                 "settings, or change your password here instead."}), 502
    return jsonify({"ok": True,
                    "message": f"Sent to {current_user.email}. The link expires in an hour."})


@app.route("/reset-password/<token>", methods=["GET", "POST"])
@limiter.limit("10 per hour; 40 per day")
def reset_password(token):
    row = PasswordResetToken.query.filter_by(token_hash=_hash_reset_token(token), used_at=None).first()
    if not row or row.expires_at < datetime.utcnow():
        return render_template("reset_password.html", token=token, invalid=True), 400

    if request.method == "GET":
        return render_template("reset_password.html", token=token, invalid=False)

    password = request.form.get("password") or ""
    problem = _password_problem(password)
    if problem:
        return render_template("reset_password.html", token=token, invalid=False, error=problem)

    user = db.session.get(User, row.user_id)
    if not user:
        return render_template("reset_password.html", token=token, invalid=True), 400

    if check_password_hash(user.password_hash, password):
        # The reason that matters here is the student who reset because they
        # think someone else got in. Letting them re-set the same password ends
        # that flow looking successful while changing nothing. For the ordinary
        # case -- forgot it, remembered halfway through -- knowing they guessed
        # right is more useful than a silent no-op, so say that instead.
        return render_template(
            "reset_password.html", token=token, invalid=False,
            error="That is already your password. Choose a different one, or go back and log in with it.")

    user.password_hash = generate_password_hash(password)
    row.used_at = datetime.utcnow()
    # Any other outstanding link for this account is now stale.
    PasswordResetToken.query.filter_by(user_id=user.id, used_at=None).delete()
    db.session.commit()
    session.permanent = True
    # Never carry an anonymous session's CSRF token into a signed-in account.
    _rotate_csrf_token()
    login_user(user, remember=True)
    return redirect(url_for("home"))


@app.route("/signup", methods=["GET", "POST"])
@limiter.limit("5 per hour; 20 per day")
def signup():
    if current_user.is_authenticated:
        return redirect(url_for("home"))

    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""

        if not name or not email or not password:
            return render_template("signup.html", error="Please fill in all fields.")

        problem = _password_problem(password)
        if problem:
            return render_template("signup.html", error=problem)

        if not _EMAIL_RE.match(email):
            return render_template("signup.html", error="That email address does not look right. Check it and try again.")

        existing_user = User.query.filter_by(email=email).first()

        if existing_user:
            return render_template("signup.html", error="An account with this email already exists.")

        user = User(
            name=name,
            email=email,
            password_hash=generate_password_hash(password),
        )
        # A referral code arrives in the URL, so it is checked against a real
        # account before it is kept -- and self-referral is refused here rather
        # than being caught later when the credit is paid.
        referred = (request.form.get("ref") or request.args.get("ref") or "").strip().upper()[:12]
        if referred:
            referrer = User.query.filter_by(referral_code=referred).first()
            if referrer and referrer.email != email:
                user.referred_by = referred
        _start_trial(user)

        db.session.add(user)
        db.session.commit()

        session.permanent = True
        _rotate_csrf_token()
        login_user(user, remember=True)
        # Straight to the one question that makes Nexora work. A new account
        # landing on an empty dashboard has to go and find "Brightspace" in
        # the rail on its own, which was being covered by telling people in
        # person. /start sends an already-connected account on to the
        # dashboard, so this can never strand anyone.
        return redirect(url_for("start_here"))

    return render_template("signup.html", ref=(request.args.get("ref") or "").strip().upper()[:12])


@app.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute; 60 per hour")
def login():
    if current_user.is_authenticated:
        return redirect(url_for("home"))

    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""

        user = User.query.filter_by(email=email).first()

        if not user or not check_password_hash(user.password_hash, password):
            return render_template("login.html", error="Invalid email or password.")

        session.permanent = True
        _rotate_csrf_token()
        login_user(user, remember=True)
        return redirect(url_for("home"))

    return render_template("login.html")

@app.route("/profile")
@login_required
def profile():
    return render_template("profile.html", user=current_user)

DEFAULT_GRADING_SCALE = [
    {"letter":"A+","minimum":90.0},{"letter":"A","minimum":85.0},{"letter":"A-","minimum":80.0},
    {"letter":"B+","minimum":77.0},{"letter":"B","minimum":73.0},{"letter":"B-","minimum":70.0},
    {"letter":"C+","minimum":67.0},{"letter":"C","minimum":63.0},{"letter":"C-","minimum":60.0},
    {"letter":"D+","minimum":57.0},{"letter":"D","minimum":53.0},{"letter":"D-","minimum":50.0},
    {"letter":"F","minimum":0.0},
]

# A scale a student can fill in with one click instead of hunting down their
# university's PDF. Carleton first because that is who the beta is.
#
# Carleton's published table is A+ 90-100, A 85-89, A- 80-84, B+ 77-79,
# B 73-76, B- 70-72, C+ 67-69, C 63-66, C- 60-62, D+ 57-59, D 53-56, D- 50-52,
# F 0-49 -- which is `DEFAULT_GRADING_SCALE` to the point. So the preset reuses
# it rather than restating it: two copies of one table is how a letter comes to
# differ between two screens, and this one decides what a transcript says.
#
# What the preset buys is therefore not the numbers. It is `configured`. An
# unconfigured scale is Nexora guessing, the student cannot tell that from a
# saved answer, and `grading_scale_configured` is surfaced for exactly that
# reason. One click turns the guess into their answer.
GRADING_SCALE_PRESETS = [
    {"id": "carleton", "name": "Carleton University",
     "note": "A+ 90, A 85, B+ 77, C+ 67, D- 50. Nexora's built-in default is "
             "already this scale -- saving it records that you checked.",
     "scale": DEFAULT_GRADING_SCALE},
]


def _normalize_grading_scale(raw):
    cleaned=[]
    for item in raw or []:
        if not isinstance(item,dict):
            continue
        letter=str(item.get("letter") or "").strip().upper()
        try: minimum=float(item.get("minimum"))
        except (TypeError,ValueError): continue
        if not letter or not (0 <= minimum <= 100): continue
        cleaned.append({"letter":letter[:12],"minimum":round(minimum,2)})
    # Keep one threshold per letter and sort high-to-low.
    dedup={x["letter"]:x for x in cleaned}
    result=sorted(dedup.values(),key=lambda x:x["minimum"],reverse=True)
    if not result or result[-1]["minimum"]>0:
        result.append({"letter":"F","minimum":0.0})
    return result

def _get_user_grading_scale(user_id):
    row=UserGradingScale.query.filter_by(user_id=user_id).first()
    if not row:
        return {"university_name":"","scale":DEFAULT_GRADING_SCALE,"configured":False}
    try: scale=_normalize_grading_scale(json.loads(row.scale_json or "[]"))
    except Exception: scale=[]
    if not scale: scale=DEFAULT_GRADING_SCALE
    return {"university_name":row.university_name or "","scale":scale,"configured":True}

def _numeric_to_letter(user_id, grade):
    if grade is None: return None
    profile=_get_user_grading_scale(user_id)
    for band in profile["scale"]:
        if float(grade) >= float(band["minimum"]):
            return band["letter"]
    return profile["scale"][-1]["letter"] if profile["scale"] else None

def _letter_requirement_result(user_id, grade, requirement):
    profile=_get_user_grading_scale(user_id)
    required=str(requirement.get("minimum_letter") or "").strip().upper()
    threshold=next((float(x["minimum"]) for x in profile["scale"] if x["letter"].upper()==required),None)
    actual_letter=_numeric_to_letter(user_id,grade)
    if threshold is None:
        return {"message":requirement.get("message") or f"Minimum {required}","scope":requirement.get("scope") or "course","passed":None,"actual_letter":actual_letter,"required_letter":required,"required_numeric":None,"needs_scale":True}
    return {"message":requirement.get("message") or f"Minimum {required}","scope":requirement.get("scope") or "course","passed":grade is not None and float(grade)>=threshold,"actual_letter":actual_letter,"required_letter":required,"required_numeric":threshold,"needs_scale":False}

@app.route("/settings")
@login_required
def settings():
    grading_scale=_get_user_grading_scale(current_user.id)
    # Shown only if one has already been issued: the page should not mint a
    # secret URL for a student who never asked for one.
    token=(current_user.calendar_token or "").strip()
    return render_template("settings.html", user=current_user, grading_scale=grading_scale,
                           grading_scale_presets=GRADING_SCALE_PRESETS,
                           timezones=COMMON_TIMEZONES,
                           current_timezone=(current_user.timezone or "").strip(),
                           calendar_feed_url=url_for("calendar_feed", token=token, _external=True) if token else "")

@app.route("/api/grading-scale", methods=["GET","POST"])
@login_required
def grading_scale_api():
    if request.method=="GET":
        return jsonify(_get_user_grading_scale(current_user.id))
    data=request.get_json(silent=True) or {}
    scale=_normalize_grading_scale(data.get("scale") or [])
    if len(scale)<2:
        return jsonify({"error":"Add at least two valid letter-grade bands."}),400
    row=UserGradingScale.query.filter_by(user_id=current_user.id).first()
    if not row:
        row=UserGradingScale(id=uuid4().hex,user_id=current_user.id)
        db.session.add(row)
    row.university_name=str(data.get("university_name") or "")[:255]
    row.scale_json=json.dumps(scale,ensure_ascii=False)
    row.updated_at=datetime.utcnow()
    db.session.commit()
    return jsonify({"ok":True,"university_name":row.university_name,"scale":scale})


@app.route("/api/grading-scale/analyze", methods=["POST"])
@ai_limit
@login_required
@requires_active
def analyze_grading_scale_upload():
    uploads=request.files.getlist("files") or request.files.getlist("file")
    uploads=[u for u in uploads if u and u.filename]
    if not uploads:
        return jsonify({"error":"Upload at least one official grading-scale screenshot, PDF, or document."}),400
    if len(uploads)>6:
        return jsonify({"error":"Upload at most 6 grading-scale pages."}),400
    try:
        chunks=[]
        for upload in uploads:
            filename,text_value,_,_=_extract_uploaded_course_file(upload)
            chunks.append(f"===== {filename} =====\n{text_value}")
        combined="\n\n".join(chunks)
        schema={"university_name":"","scale":[{"letter":"A+","minimum":90},{"letter":"C-","minimum":60},{"letter":"F","minimum":0}],"confidence":"high|medium|low","ambiguities":[]}
        prompt=("Extract the official university letter-grade scale. Return only JSON matching this schema:\n"+json.dumps(schema,indent=2)+"\nCapture every letter band and its minimum numeric percentage. Never invent a missing threshold. Put uncertainty in ambiguities.\n\nCONTENT:\n"+combined[:80000])
        try:
            parsed=_gemini_json("You precisely extract official university grading scales. Output only valid JSON.",prompt,2200,0.0)
        except Exception as gemini_exc:
            app.logger.warning('Grading-scale Gemini extraction failed, falling back to regex: %s', gemini_exc)
            parsed={}
        scale=_normalize_grading_scale((parsed or {}).get("scale") or [])
        if len(scale)<2:
            found=[]
            for m in re.finditer(r"(?im)^\s*([A-F][+-]?)\s*(?:[:|\-–—]|\s)\s*(\d{1,3}(?:\.\d+)?)\s*(?:%|[-–—])?",combined):
                found.append({"letter":m.group(1).upper(),"minimum":float(m.group(2))})
            scale=_normalize_grading_scale(found)
        if len(scale)<2:
            return jsonify({"error":"Nexora could not confidently read a complete letter-grade scale. Upload a clearer page or enter the scale manually."}),422
        return jsonify({"ok":True,"university_name":str((parsed or {}).get("university_name") or ""),"scale":scale,"confidence":(parsed or {}).get("confidence") or "medium","ambiguities":(parsed or {}).get("ambiguities") or [],"accuracy_notice":"AI extraction may not be 100% accurate. Confirm every threshold before saving."})
    except Exception as exc:
        app.logger.exception("University grading-scale analysis failed")
        return jsonify({"error":str(exc)}),500


@app.route("/feedback", methods=["GET", "POST"])
@login_required
def feedback():
    if request.method == "POST":
        message = (request.form.get("message") or "").strip()

        if not message:
            return render_template("feedback.html", user=current_user, error="Please write feedback before sending.")

        fb = Feedback(
            user_id=current_user.id,
            message=message,
            created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )

        db.session.add(fb)
        db.session.commit()

        return render_template("feedback.html", user=current_user, success="Thanks. Your feedback was sent.")

    return render_template("feedback.html", user=current_user)
@app.route("/admin/feedback")
@login_required
def admin_feedback():
    if (current_user.email or "").lower() != ADMIN_EMAIL:
        return redirect(url_for("home"))

    feedback_messages = Feedback.query.order_by(Feedback.id.desc()).all()

    return render_template(
        "admin_feedback.html",
        user=current_user,
        feedback_messages=feedback_messages
    )

# ============================
# Taking your data out, and taking your account down
# ============================
# The privacy policy already promised deletion -- by emailing a human, with no
# SMTP configured behind it. That is not a promise a paid product can keep, and
# "email us and we will get to it" is not something to ask money for. Both are
# self-service now.

_USER_TABLES = [
    ("Task", "user_id"), ("CourseContent", "user_id"), ("GradeEntry", "user_id"),
    ("CourseOutlineProfile", "user_id"), ("StudyArtifact", "user_id"),
    ("SyncedFile", "user_id"), ("SyncedCourse", "user_id"), ("HiddenCourse", "user_id"),
    ("CanvasAccount", "user_id"), ("PasswordResetToken", "user_id"),
    ("UserGradingScale", "user_id"), ("AcademicUpdate", "user_id"),
    ("ClassBlock", "user_id"), ("StudyPreference", "user_id"),
    ("StudySession", "user_id"), ("Feedback", "user_id"),
]


@app.route("/api/account/export")
@login_required
def account_export():
    """Everything Nexora holds about this student, as one JSON file.

    Built by walking the models rather than hand-listing columns, so a table
    added later is included instead of being quietly left out of an export
    somebody is relying on.
    """
    user_id = current_user.id
    payload = {
        "exported_at": datetime.utcnow().isoformat() + "Z",
        "account": {"name": current_user.name, "email": current_user.email,
                    "joined": None},
        "data": {},
    }
    for model_name, column in _USER_TABLES:
        model = globals().get(model_name)
        if model is None:
            continue
        rows = model.query.filter_by(**{column: user_id}).all()
        out = []
        for row in rows:
            item = {}
            for field in model.__table__.columns.keys():
                value = getattr(row, field, None)
                if isinstance(value, (datetime, date)):
                    value = value.isoformat()
                item[field] = value
            out.append(item)
        payload["data"][model_name] = out

    body = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    stamp = date.today().isoformat()
    return Response(body, content_type="application/json; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="nexora-export-{stamp}.json"',
    })


@app.route("/api/account", methods=["DELETE"])
@limiter.limit("6 per hour")
@login_required
def account_delete():
    """Delete the account and everything attached to it.

    The password is required: this is irreversible, and a session left open on
    a shared machine must not be enough to wipe someone's term.
    """
    data = request.get_json(silent=True) or {}
    password = str(data.get("password") or "")
    if not password or not check_password_hash(current_user.password_hash, password):
        return jsonify({"error": "That password is not right, so nothing was deleted."}), 403
    if str(data.get("confirm") or "").strip().upper() != "DELETE":
        return jsonify({"error": "Type DELETE to confirm."}), 400

    user_id = current_user.id
    email = current_user.email
    for model_name, column in _USER_TABLES:
        model = globals().get(model_name)
        if model is None:
            continue
        model.query.filter_by(**{column: user_id}).delete(synchronize_session=False)
    db.session.flush()
    user = User.query.get(user_id)
    if user:
        db.session.delete(user)
    db.session.commit()
    logout_user()
    app.logger.info("Account deleted on request: user %s", user_id)
    return jsonify({"ok": True, "deleted": email})


@app.route("/logout", methods=["POST"])
def logout():
    """POST only.

    As a GET this was a one-tag attack: any page anywhere could sign a student
    out with <img src="https://nexora/logout">, and SameSite=Lax does not stop
    it -- Lax deliberately allows a cross-site top-level GET, which is the
    whole reason a GET must never change anything. Harmless in itself and
    exactly the kind of thing that should not be true of a paid product.

    The GET branch used to survive "to keep an old bookmark working", which is
    the trade this fix refuses: a bookmark is worth a page with a button on it,
    not a hole. `logout_prompt` below is that page.
    """
    logout_user()
    _rotate_csrf_token()
    return redirect(url_for("landing"))


@app.get("/logout")
def logout_prompt():
    """What an old /logout bookmark now lands on: a button, and no state change.

    Signing someone out on a GET is the defect; answering 405 and telling them
    nothing is a worse page than the one they expected. This asks, which is
    also the honest shape -- the POST carries the CSRF token, so the sign-out
    is something this student did on purpose.
    """
    if not current_user.is_authenticated:
        return redirect(url_for("landing"))
    return render_template("logout.html")


# Content that is news when it is published, not when it is imported. An
# assignment's published_at is its DUE date in the extension, so those are
# left to the deadline lists; here it is what a student would read.
_UPDATE_CONTENT_TYPES = ("announcement", "lecture", "page", "resource", "practice")


def _recent_updates(user, limit=4, within_days=None):
    """The newest things Brightspace published in this student's courses,
    dated on the student's own day and each carrying the link Brightspace
    gave, checked by _lms_link. Ordered by the item's own date; a row with
    no date is not "recent" and is left out rather than dated by the sync."""
    zone = _user_zone(user)
    today = _student_today(user)
    rows = (CourseContent.query.filter_by(user_id=user.id)
            .filter(CourseContent.content_type.in_(_UPDATE_CONTENT_TYPES))
            .filter(CourseContent.published_at != "")
            .order_by(CourseContent.updated_at.desc()).limit(1500).all())
    out = []
    for row in rows:
        day = parse_iso_date(local_date_iso(row.published_at, zone))
        if not day or day > today:
            continue
        if within_days is not None and (today - day).days > within_days:
            continue
        out.append({
            "title": row.title or "Untitled", "course_full": row.course_full or "",
            # "Sep 12" on a notice from two years ago reads as this September.
            "kind": row.content_type, "day": day,
            "pretty": day.strftime("%b %d") if day.year == today.year else day.strftime("%b %d, %Y"),
            "link": _lms_link(row.source_url),
        })
    out.sort(key=lambda u: (u["day"], u["title"]), reverse=True)
    return out[:limit]


@app.route("/dashboard", methods=["GET", "POST"])
@login_required
def home():
    view = request.args.get("view", "today")
    course_filter = request.args.get("course", "all")
    deadlines_only = request.args.get("deadlines", "yes")

    # The feed sync is deliberately NOT run here. It fetched the .ics from the
    # university, parsed it and imported every event before a single byte of
    # this page was sent: measured at 11.6s and 12.1s against 0.4s for the rest
    # of the render, so one dashboard load in every AUTO_SYNC_MINUTES cost
    # twelve seconds and the other 29 minutes of loads were fast. Reported as
    # "when i click open dashboard it takes SO LONG to load and open", which is
    # exactly what an intermittent twelve seconds looks like from the outside.
    # The page asks for it after it has painted. The back-off still lives in
    # `auto_sync_if_needed`, which also re-checks `should_auto_sync`, so a feed
    # answering 403 cannot retry per load and three open tabs run one sync.
    sync_due = bool(load_feed_url()) and should_auto_sync()
    raw_tasks = load_tasks()

    if request.method == "POST":
        title = (request.form.get("title") or "").strip()
        course_input = (request.form.get("course") or "").strip()
        due_raw = (request.form.get("due") or "").strip()

        if title and due_raw:
            detected = extract_course_from_text(course_input) or extract_course_from_text(title)
            course_full = detected or (course_input.upper().strip() if course_input else "OTHER")
            course_full = course_full.strip().upper() or "OTHER"
            cprefix = "OTHER" if course_full == "OTHER" else course_prefix(course_full)

            base = base_title(title)
            gid = make_group_id(course_full, base)

            add_task({
                "id": uuid4().hex,
                "group_id": gid,
                "title": title,
                "base_title": base,
                "course_full": course_full,
                "course_prefix": cprefix,
                "due_raw": due_raw,
                "kind": "due",
                "is_deadline": True,
                "source": "manual",
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            })

        return redirect(url_for("home", view=view, course=course_filter, deadlines=deadlines_only))

    cards = build_grouped_cards(raw_tasks)
    cards = apply_filters(cards, course_filter, deadlines_only)
    cards = view_filter(cards, view)
    cards = sort_cards(cards)

    reminders = []

    for c in cards:
        dleft = days_until(c.get("main_due_raw", ""))
        title = c.get("title", "Task")
        course = c.get("course_full", "")
        name = f"{course}: {title}" if course else title

        if dleft is not None:
            if dleft < 0:
                reminders.append(f"{name} is overdue.")
            elif dleft == 0:
                reminders.append(f"{name} is due today.")
            elif dleft == 1:
                reminders.append(f"{name} is due tomorrow.")
            elif dleft <= 3:
                reminders.append(f"{name} is due in {dleft} days.")

    reminders = reminders[:5]

    # Dashboard V2 helper data
    dashboard_cards = [decorate_card(c) for c in sort_cards(view_filter(build_grouped_cards(raw_tasks), "all"))]

    # The stat row counts THIS list -- the one the queue beneath it renders.
    #
    # It used to count `cards`, which `view_filter` has already cut down to the
    # current view, and the default view is "today", which keeps only
    # `dleft <= 0`. So everything due tomorrow or later was removed BEFORE the
    # week was counted: `soon` and `panic` were always empty, `week` could only
    # ever equal `urgent`, and the page said **"0 due this week" above five
    # items due in one and three days**. Reported exactly that way.
    #
    # Same class as "37 courses in the extension, 11 on the dashboard": two
    # numbers taken from two different lists on one screen.
    #
    # The buckets come from `status_for` via `decorate_card`, which measures
    # from `_today_for_request()` -- the student's own day, not the server's.
    # Reusing them rather than re-deriving a window here is deliberate: a
    # second opinion about what "this week" means is how two screens come to
    # disagree.
    stat_counts = {}
    for c in dashboard_cards:
        stat_counts[c["status"]] = stat_counts.get(c["status"], 0) + 1

    stat_overdue = stat_counts.get("overdue", 0)
    stat_today = stat_counts.get("today", 0)
    # 0-7 days: due today, `panic` (1-3) and `soon` (4-7). Overdue is NOT in
    # here. It has its own cell, work that was due last week is not due this
    # one, and counting it in both would make the number disagree with the
    # label printed beside it.
    stat_week = stat_today + stat_counts.get("panic", 0) + stat_counts.get("soon", 0)

    course_map = {}
    # Every dated piece of work, per course. Which term a course belongs to is
    # answerable from these when Brightspace never said -- see _term_from_dates.
    course_dates = {}

    for c in dashboard_cards:
        course = c.get("course_full") or "OTHER"

        if course not in course_map:
            course_map[course] = {
                "course": course,
                "total": 0,
                "next_title": "",
                "next_due": "",
                "progress": 0,
            }

        course_map[course]["total"] += 1
        if c.get("main_due_raw"):
            course_dates.setdefault(course, []).append(c["main_due_raw"])

        if not course_map[course]["next_title"]:
            course_map[course]["next_title"] = c.get("title", "Task")
            course_map[course]["next_due"] = c.get("main_due_pretty", "")

    all_synced_courses = SyncedCourse.query.filter_by(user_id=current_user.id).order_by(SyncedCourse.updated_at.desc()).all()
    hidden_course_codes = {c.course_code for c in all_synced_courses if bool(getattr(c, "is_hidden", False))}
    hidden_course_codes.update({h.course_code for h in HiddenCourse.query.filter_by(user_id=current_user.id).all()})
    synced_courses = [c for c in all_synced_courses if not bool(getattr(c, "is_hidden", False)) and c.course_code not in hidden_course_codes]
    for hidden_code in hidden_course_codes:
        course_map.pop(hidden_code, None)
    # One card per course code, but there can now be several ROWS behind it --
    # the same course taken in two terms is two offerings. `_newest_offering_per_code`
    # is the one place that decides which of them the card speaks for.
    for synced in _newest_offering_per_code(synced_courses).values():
        code = synced.course_code or "OTHER"
        if code not in course_map:
            course_map[code] = {
                "course": code, "total": synced.content_count or 0,
                "next_title": "", "next_due": "", "progress": 0,
            }
        card = course_map[code]
        card["title"] = synced.course_name or code
        card["display_code"] = _display_code(code)
        card["image_url"] = synced.image_url or ""
        card["brightspace_url"] = synced.brightspace_url or ""
        card["term"] = synced.term or ""
        card["content_count"] = synced.content_count or 0

    # Sorted by code so a course keeps its place. Ordering by updated_at meant
    # the page rearranged itself after every sync, and combined with the old
    # cap of eight it looked exactly like courses being dropped at random.
    all_course_cards = sorted(course_map.values(), key=lambda c: str(c.get("course") or ""))
    show_all_courses = request.args.get("view") == "all"
    # The page groups by term already, so there is nothing to spare a student by
    # hiding their courses. The cap that remains is a guard against a
    # pathological account, not a page-size.
    course_cards = all_course_cards[:DASHBOARD_COURSE_LIMIT]

    # The grade a student would see if they opened the calculator, on the card
    # -- from `_compute_official_result`, the one place that maths lives.
    _grades = _dashboard_course_grades(current_user.id,
                                       [c.get("course") for c in course_cards])
    for card in course_cards:
        found = _grades.get(card.get("course"))
        if found:
            card.update(grade=found["grade"], grade_letter=found["letter"],
                        grade_status=found["status"], grade_failed_rule=found["failed_rule"])

    course_titles = {
        "SYSC2004": "Object-Oriented Programming",
        "SYSC 2004": "Object-Oriented Programming",
        "ELEC2507": "Circuits & Electronics",
        "ELEC 2507": "Circuits & Electronics",
        "ECOR1034": "Engineering Economy",
        "ECOR 1034": "Engineering Economy",
        "MATH2004": "Linear Algebra",
        "MATH 2004": "Linear Algebra",
        "MATH2005": "Differential Equations",
        "MATH 2005": "Differential Equations",
        "BIOL1103": "Cell Biology",
        "BIOL 1103": "Cell Biology",
        "CCDP2100": "Communication Skills",
        "CCDP 2100": "Communication Skills",
        "OTHER": "General Coursework",
    }

    course_art = ["code", "circuit", "economy", "math"]
    for index, course_card in enumerate(course_cards):
        # Every card, synced or built from deadlines alone, gets one.
        course_card["display_code"] = _display_code(course_card.get("course"))
        total = course_card["total"]
        compact_code = course_card["course"].replace(" ", "").upper()
        course_card["title"] = course_card.get("title") or course_titles.get(course_card["course"], course_titles.get(compact_code, "Course Workspace"))
        course_card["progress"] = min(95, max(25, 100 - (total * 8)))
        course_card["art"] = course_art[index % len(course_art)]
        course_card["due_status"] = course_card.get("next_due") or "No date"

    # Five are shown and the next is revealed as one is ticked off, but the
    # whole list is RENDERED so it can be opened without ticking anything.
    #
    # It used to render twelve. Reported with a screenshot: four items due
    # tomorrow and one in three days, with no way to see whether there were
    # seven more behind them -- "maybe theres 7 due in 1 day but they wouldnt
    # see it until they mark a few as done". A queue you can only read by
    # destroying it is not a queue.
    #
    # TASK_PREVIEW_MAX is high rather than absent, because this is rendered
    # into the DOM on every dashboard load. `truncated` is reported when it
    # bites, for the reason COURSE_IMPORT_MAX reports it: a limit a student
    # cannot see is indistinguishable from a bug.
    task_total = len(dashboard_cards)
    task_preview = dashboard_cards[:TASK_PREVIEW_MAX]
    task_truncated = task_total > len(task_preview)
    # What has been ticked off, newest deadline first, so a wrong click can be
    # put back after the undo toast has gone.
    done_cards = sorted(
        [decorate_card(c) for c in build_grouped_cards(raw_tasks, completed=True)],
        key=lambda c: c.get("main_due_raw") or "", reverse=True)[:12]

    upcoming_cards = []

    for c in dashboard_cards:
        dleft = days_until(c.get("main_due_raw", ""))

        if dleft is not None:
            upcoming_cards.append({
                "title": c.get("title", "Task"),
                "course_full": c.get("course_full", "OTHER"),
                "due_label": c.get("status_label", ""),
                "due_pretty": c.get("main_due_pretty", ""),
                "status": c.get("status", ""),
                # Through the gate, like every other rendered link. These JSON
                # link fields took the stored string straight -- the same
                # "single gate that wasn't" that cost eight hrefs on the course
                # workspace, and it is why a row stored with a bad URL would
                # stay bad here after the dashboard was repaired.
                "link": content_href(c.get("source_link", "")),
            })

    upcoming_cards = upcoming_cards[:4]

    today = date.today()
    month_title = today.strftime("%B %Y")
    month_days = []

    last_day_num = calendar_module.monthrange(today.year, today.month)[1]

    deadline_days = set()

    for c in dashboard_cards:
        d = parse_iso_date(c.get("main_due_raw", ""))

        if d and d.year == today.year and d.month == today.month:
            deadline_days.add(d.day)

    for day_num in range(1, last_day_num + 1):
        month_days.append({
            "day": day_num,
            "is_today": day_num == today.day,
            "has_deadline": day_num in deadline_days,
        })


    summary = {
        "overdue": stat_overdue,
        "today": stat_today,
        # What the sentence above the row actually says: things to deal with
        # today. Overdue plus due-today, which is what it has always rendered
        # -- `panic` was in the arithmetic but the view filter had already
        # emptied it, so adding it now would quietly change the number.
        "urgent": stat_overdue + stat_today,
        "week": stat_week,
        "reminders": reminders,
    }

    prefixes, fulls = get_course_options(raw_tasks)
    feed_url = load_feed_url()
    last_sync = load_last_sync()
    # "Recent" by the item's own date, never by when it was imported. The
    # AcademicUpdate rows are stamped at sync time, and "import every term"
    # brought first-year announcements in on the same afternoon as this
    # week's -- so a CHEM 1101 notice from two years ago led the panel,
    # dated today, above anything from the term in progress.
    academic_updates = _recent_updates(current_user, limit=4)
    updates_this_week = _recent_updates(current_user, limit=50, within_days=7)

    # The student's clock, not the server's. See local_stamp.
    last_sync_text = local_stamp(last_sync, "%b %d, %Y at %I:%M %p") or "Never"

    # Group courses by academic term. Brightspace terms may be human-readable
    # ("Winter 2026") or D2L-style codes ("2026.10", "2026.20", "2026.30").
    term_rank=_TERM_RANK
    # A course whose term Brightspace never stated is still plainly in one: its
    # own deadlines say which. Without this a student's CURRENT courses -- the
    # ones that actually have work in them -- fell into "Other courses", and
    # since the page opens on the current term they were hidden behind the
    # picker while finished enrolments filled the screen.
    for card in course_cards:
        if _term_meta(card.get("term") or card.get("title") or "")[1]:
            continue
        guessed = _term_from_dates(course_dates.get(card.get("course"), []))
        if guessed:
            card["term"] = guessed
    grouped_courses={}
    for card in course_cards:
        season,year=_term_meta(card.get("term") or card.get("title") or "")
        label=f"{season} {year}" if year else "Other courses"
        group=grouped_courses.setdefault(label,{"label":label,"season":season,"year":year,"courses":[]})
        group["courses"].append(card)
    course_groups=sorted(grouped_courses.values(),key=lambda g:(g["year"],term_rank.get(g["season"].lower(),4)),reverse=True)
    # Which term the page opens on. A student who imports every term they have
    # ever taken should still land on this one; the rest are a click away in
    # the picker. September is Fall, January is Winter -- the date decides, not
    # whichever group happens to sort first, because a future term (an early
    # Winter enrolment made in November) would otherwise take the page over.
    current_term_label=_current_term_label(today)
    if not any(g["label"]==current_term_label for g in course_groups):
        current_term_label=course_groups[0]["label"] if course_groups else ""
    # The courses in the term the page opens on. The "Active courses" stat
    # counted every card instead, so a third-year student read 33 above a list
    # showing five -- a number that disagrees with what is under it.
    current_term_courses=next((g["courses"] for g in course_groups
                               if g["label"]==current_term_label), [])
    # What `_looks_non_academic` filed away, named, so the guess is auditable
    # and reversible. Only rows Nexora hid itself: a course the student removed
    # has had its content, grades and tasks deleted, so there is nothing to put
    # back and listing it would promise one.
    #
    # One entry per code, newest offering, the same rule every other list on
    # this page follows -- two screens disagreeing about which offering a code
    # means is the same class of bug as two disagreeing about a grade.
    non_academic = sorted(
        ({"course": row.course_code,
          "display_code": _display_code(row.course_code),
          "title": row.course_name or row.course_code,
          "term": row.term or ""}
         for row in _newest_offering_per_code(
             [c for c in all_synced_courses
              if bool(getattr(c, "is_hidden", False))]).values()),
        key=lambda c: c["title"].lower())

    return render_template(
        "index.html",
        view=view,
        summary=summary,
        prefixes=prefixes,
        fulls=fulls,
        course_filter=course_filter,
        deadlines_only=deadlines_only,
        feed_url=feed_url,
        last_sync_text=last_sync_text,
        user=current_user,
        course_cards=course_cards,
        course_groups=course_groups,
        current_term_label=current_term_label,
        current_term_courses=current_term_courses,
        non_academic=non_academic,
        show_tour=not bool(getattr(current_user, "tour_done", False)),
        # Accounts that existed before /start, and anyone who skipped it. Two
        # indexed counts per dashboard load, and it disappears the moment
        # anything is connected -- a setup prompt that outlives setup reads
        # as the app being broken.
        setup=_setup_state(current_user.id),
        day_notes=_day_notes_for(current_user.id, _student_today(current_user)),
        task_preview=task_preview,
        task_total=task_total,
        task_truncated=task_truncated,
        # "All tasks" promised every task and delivered the same five, because
        # view=all widens the SERVER filter and the five-card cap is in the
        # page. Arriving from that link opens the list.
        tasks_expanded=(view == "all"),
        done_cards=done_cards,
        upcoming_cards=upcoming_cards,
        month_title=month_title,
        month_days=month_days,
        academic_updates=academic_updates,
        updates_this_week=len(updates_this_week),
        show_all_courses=show_all_courses,
        sync_due=sync_due,
    )



def _room_stats(user, today):
    """What this student has actually done, from the sessions the room's own
    clock recorded. `actual_minutes` was written by Done and read by nothing
    outside the estimator; this is the other thing it is good for -- telling
    a student what their week really looked like, which no other screen does.

    Only finished sessions with a real duration count. A session marked done
    with no minutes recorded is not evidence of anything, the same rule
    `_learned_effort` follows.
    """
    since = today - timedelta(days=27)
    rows = (StudySession.query.filter_by(user_id=user.id, state="done")
            .filter(StudySession.on_date >= since.isoformat(),
                    StudySession.on_date <= today.isoformat()).all())
    by_day, by_course = {}, {}
    for row in rows:
        minutes = int(row.actual_minutes or 0)
        if minutes <= 0:
            continue
        by_day[row.on_date] = by_day.get(row.on_date, 0) + minutes
        code = row.course_full or "OTHER"
        by_course[code] = by_course.get(code, 0) + minutes
    week = [(today - timedelta(days=i)).isoformat() for i in range(6, -1, -1)]
    # A streak counts back from today, and today not being done yet does not
    # break it -- otherwise every morning reads as a lost streak.
    streak = 0
    day = today
    if not by_day.get(day.isoformat()):
        day -= timedelta(days=1)
    while by_day.get(day.isoformat()):
        streak += 1
        day -= timedelta(days=1)
    return {
        "week": [{"date": d, "label": datetime.strptime(d, "%Y-%m-%d").strftime("%a")[:1],
                  "minutes": by_day.get(d, 0), "today": d == today.isoformat()} for d in week],
        "week_minutes": sum(by_day.get(d, 0) for d in week),
        "month_minutes": sum(by_day.values()),
        "sessions": sum(1 for r in rows if int(r.actual_minutes or 0) > 0),
        "streak": streak,
        "courses": sorted(({"course": c, "minutes": m} for c, m in by_course.items()),
                          key=lambda x: x["minutes"], reverse=True)[:5],
        "best": max(by_day.values()) if by_day else 0,
    }


@app.route("/study-room")
@login_required
def study_room():
    """The room is the place a plan block gets done. Everything on the desk
    is the student's real work, with the identity the drawer needs to act on
    it: a task's group to tick it, a deadline's link to open it, tonight's
    plan blocks to run the clock against."""
    raw_tasks = load_tasks()
    cards = [decorate_card(c) for c in sort_cards(view_filter(build_grouped_cards(raw_tasks), "all"))]
    active = [c for c in cards if not c.get("completed")][:12]
    deadlines = []
    for c in active:
        if c.get("main_due_raw"):
            deadlines.append({
                "title": c.get("title", "Task"),
                "course": c.get("course_full", "OTHER"),
                "due": c.get("main_due_pretty") or c.get("status_label") or "Upcoming",
                "status": c.get("status", ""),
                "status_label": c.get("status_label", ""),
                "link": content_href(c.get("source_link") or ""),
            })
    tasks = [{
        "group_id": c.get("group_id", ""),
        "title": c.get("title", "Task"),
        "course": c.get("course_full", "OTHER"),
        "due": c.get("main_due_pretty") or "No date",
        "status": c.get("status_label") or "Active",
        "link": content_href(c.get("source_link") or ""),
    } for c in active]
    # One entry per course, named by the newest offering -- the same rule the
    # dashboard and the grade calculator use.
    synced = list(_newest_offering_per_code(
        SyncedCourse.query.filter_by(user_id=current_user.id).all()).values())
    synced.sort(key=lambda x: (_term_sort_key(x.term or ""), x.course_code or ""), reverse=True)
    courses = [{"code": x.course_code or "OTHER", "name": x.course_name or x.course_code or "Course"} for x in synced[:12]]
    if not courses:
        seen = []
        for c in cards:
            code = c.get("course_full") or "OTHER"
            if code not in seen:
                seen.append(code)
                courses.append({"code": code, "name": "Course workspace"})
    # Tonight's plan, on the student's clock. The desk clock runs a block and
    # records what actually happened, which is the fact the planner learns
    # from (see _learned_effort).
    today = _student_today(current_user)
    # A week of blocks: the screen shows today (or, at 23:50 with nothing
    # left, tomorrow), and the whiteboard on the wall shows the week.
    horizon = (today + timedelta(days=6)).isoformat()
    blocks = _sessions_json(StudySession.query.filter_by(user_id=current_user.id)
                            .filter(StudySession.on_date >= today.isoformat(), StudySession.on_date <= horizon)
                            .order_by(StudySession.on_date.asc(), StudySession.start_min.asc()).all())
    now = _student_now(current_user)
    room_data = {
        "tasks": tasks, "deadlines": deadlines[:8], "courses": courses, "blocks": blocks,
        "today": today.isoformat(), "now_min": now.hour * 60 + now.minute,
        "first_name": (current_user.name or "Student").split()[0],
        "stats": _room_stats(current_user, today),
    }
    return render_template(
        "study_room.html", user=current_user, tasks=tasks, deadlines=deadlines[:8], courses=courses,
        blocks=blocks, room_data=room_data,
    )


@app.route("/api/tasks/<group_id>/complete", methods=["POST"])
@login_required
def complete_task_group(group_id):
    tasks = Task.query.filter_by(user_id=current_user.id, group_id=group_id).all()
    if not tasks:
        return jsonify({"error": "Task not found."}), 404
    completed = bool((request.get_json(silent=True) or {}).get("completed", True))
    for task in tasks:
        task.completed = completed
    db.session.commit()
    return jsonify({"ok": True, "completed": completed, "group_id": group_id})


# ============================
# Calendar events the student owns
# ============================
# An event is a Task. It deliberately is not its own table: the dashboard, the
# calendar, the completion toggle and the .ics feed already understand Tasks,
# and a parallel model would have to be taught to every one of them.

EVENT_KINDS = {"due", "exam", "event", "reminder"}
# A reminder is not a deadline and must not be counted as one. It is a
# nudge the student wrote themselves; `is_deadline` says which.
REMINDER_KIND = "reminder"
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _event_fields(data, partial=False):
    """Validate one event payload. Returns (fields, error)."""
    fields = {}

    if not partial or "title" in data:
        title = str(data.get("title") or "").strip()
        if not title:
            return None, "Give the event a name."
        fields["title"] = title[:500]

    if not partial or "date" in data:
        raw = str(data.get("date") or "").strip()
        if not raw:
            return None, "Choose a date."
        if not parse_iso_date(raw):
            return None, "That date could not be read. Use the date picker."
        fields["due_raw"] = raw

    if "time" in data:
        raw = str(data.get("time") or "").strip()
        if raw and not _TIME_RE.match(raw):
            return None, "Use a 24-hour time such as 14:30, or leave it blank."
        fields["due_time"] = raw

    if "course" in data:
        course = _normalize_course_code(str(data.get("course") or "")) or "OTHER"
        fields["course_full"] = course
        fields["course_prefix"] = "OTHER" if course == "OTHER" else course_prefix(course)

    if "kind" in data:
        kind = str(data.get("kind") or "event").strip().lower()
        fields["kind"] = kind if kind in EVENT_KINDS else "event"

    if "location" in data:
        fields["location"] = str(data.get("location") or "").strip()[:255]

    if "notes" in data:
        fields["notes"] = str(data.get("notes") or "").strip()[:2000]

    return fields, None


def _event_json(task):
    return {
        "id": task.id, "group_id": task.group_id, "title": task.title,
        "course": task.course_full or "OTHER", "date": task.due_raw or "",
        "time": task.due_time or "", "kind": task.kind or "event",
        "location": task.location or "", "notes": task.notes or "",
        "completed": bool(task.completed),
        # An imported deadline can be deleted, but the delete has to be
        # remembered differently, and the student is told which kind it is.
        "imported": (task.source or "manual") != "manual",
    }


@app.route("/api/events", methods=["POST"])
@login_required
def create_event():
    data = request.get_json(silent=True) or {}
    fields, error = _event_fields(data)
    if error:
        return jsonify({"error": error}), 400
    fields.setdefault("course_full", "OTHER")
    fields.setdefault("course_prefix", "OTHER")
    fields.setdefault("kind", "event")
    # base_title() exists to merge an LMS feed's "Assignment 1 (opens)" with its
    # "(due)" twin. A student's own event has no twin, and collapsing it would
    # show them a title they did not type.
    base = fields["title"]
    task = Task(
        id=uuid4().hex, user_id=current_user.id,
        group_id=make_group_id(fields["course_full"], base), base_title=base,
        # A reminder is a nudge the student wrote themselves, not something to
        # hand in. The assistant's add path says the same thing; two sibling
        # paths reading one payload differently is how every deadline once
        # landed under OTHER.
        is_deadline=fields.get("kind") != REMINDER_KIND,
        source="manual", sync_state="active",
        created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        **fields,
    )
    db.session.add(task)
    db.session.commit()
    return jsonify({"ok": True, "event": _event_json(task)}), 201


@app.route("/api/events/<event_id>", methods=["POST", "PATCH"])
@login_required
def update_event(event_id):
    task = Task.query.filter_by(user_id=current_user.id, id=event_id).first()
    if not task:
        return jsonify({"error": "That event no longer exists."}), 404
    data = request.get_json(silent=True) or {}
    fields, error = _event_fields(data, partial=True)
    if error:
        return jsonify({"error": error}), 400
    for key, value in fields.items():
        setattr(task, key, value)
    if "title" in fields:
        task.base_title = task.title if (task.source or "manual") == "manual" else base_title(task.title)
    if "title" in fields or "course_full" in fields:
        task.group_id = make_group_id(task.course_full or "OTHER", task.base_title or "")
    db.session.commit()
    return jsonify({"ok": True, "event": _event_json(task)})


@app.route("/api/events/<event_id>", methods=["DELETE"])
@login_required
def delete_event(event_id):
    """Delete the whole calendar entry, not one row of it.

    An imported assignment can be three Tasks -- opens, due, closes -- sharing
    a group, and the calendar shows the group once. Deleting only the row the
    student clicked let the group fall back to its next date, so the entry
    reappeared a few days later and the delete looked broken.
    """
    task = Task.query.filter_by(user_id=current_user.id, id=event_id).first()
    if not task:
        return jsonify({"error": "That event no longer exists."}), 404
    siblings = Task.query.filter_by(user_id=current_user.id, group_id=task.group_id).all()
    restore = _event_json(task)
    restore["group_id"] = task.group_id
    restorable = False
    for row in siblings:
        if (row.source or "manual") == "manual":
            db.session.delete(row)
        else:
            # Imported: keep the row so the next sync recognises it and leaves
            # it alone, rather than importing it again and undoing the delete.
            row.sync_state = "dismissed"
            restorable = True
    db.session.commit()
    restore["restorable"] = restorable
    return jsonify({"ok": True, "deleted": restore})


@app.route("/api/events/<event_id>/restore", methods=["POST"])
@login_required
def restore_event(event_id):
    """Undo for a deleted import. A manual event's rows are gone, so the client
    sends its fields back to /api/events instead."""
    task = Task.query.filter_by(user_id=current_user.id, id=event_id).first()
    if not task:
        return jsonify({"error": "That event cannot be restored."}), 404
    for row in Task.query.filter_by(user_id=current_user.id, group_id=task.group_id).all():
        row.sync_state = "active"
    db.session.commit()
    return jsonify({"ok": True, "event": _event_json(task)})


# ============================
# "Biweekly tests, skipping reading week" -> the dates it means
# ============================
# Same split as /api/study-plan/ask: the model reads the REQUEST, the server
# does the arithmetic. A model emitting the dates directly would be a different
# calendar every time you asked, would cost quota to redraw, and could not be
# checked -- and these are dates, which is the one thing this app must never be
# creative about. So a sentence becomes a recurrence, and this expands it.
#
# Nothing here writes. The route previews, the student confirms, and only then
# are events created: a misread "biweekly" as "daily" is the difference between
# six entries and ninety, and that has to be visible BEFORE it happens.

RECURRENCE_CAP = 60              # loud, reported as `truncated` -- never silent
RECURRENCE_HORIZON_DAYS = 550    # ~18 months; a degree is not a recurrence
_RECURRENCE_STEPS = {"weekly": 7, "biweekly": 14, "fortnightly": 14}


def _add_months(day, n):
    """Same day-of-month n months on, clamped to the end of a short month."""
    month = day.month - 1 + n
    year = day.year + month // 12
    month = month % 12 + 1
    last = [31, 29 if (year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)) else 28,
            31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]
    return date(year, month, min(day.day, last))


def _recurrence_excluded(day, skip_dates, skip_ranges):
    if day.isoformat() in skip_dates:
        return True
    return any(a <= day <= b for a, b in skip_ranges)


def _expand_recurrence(spec, today=None):
    """The exact dates a recurrence means. Pure arithmetic, no model, no writes.

    Returns (dates, notes). `notes` is every reason the answer is not simply
    "what you asked for" -- a cap hit, a horizon reached, holidays dropped --
    because a limit a student cannot see is indistinguishable from a bug.

    An excluded date does NOT consume `count`: "six tests, skipping reading
    week" means six tests. The preview shows the real dates, so if that reading
    is wrong it is wrong visibly.
    """
    today = today or date.today()
    notes = []

    start = parse_iso_date(str(spec.get("start") or "").strip())
    if not start:
        return [], ["No start date could be read, so nothing was worked out."]

    repeat = str(spec.get("repeat") or "once").strip().lower()
    until = parse_iso_date(str(spec.get("until") or "").strip())

    try:
        count = int(spec.get("count") or 0)
    except (TypeError, ValueError):
        count = 0
    if count <= 0 and not until and repeat != "once":
        count = 12
        notes.append("You did not say how many or until when, so this stops after 12.")
    if count > RECURRENCE_CAP:
        notes.append(f"You asked for {count}; capped at {RECURRENCE_CAP} entries.")
        count = RECURRENCE_CAP
    count = max(count, 0)

    skip_dates = {str(d).strip() for d in (spec.get("skip_dates") or []) if str(d).strip()}
    skip_ranges = []
    for pair in (spec.get("skip_ranges") or []):
        try:
            a, b = parse_iso_date(str(pair[0])), parse_iso_date(str(pair[1]))
        except (TypeError, IndexError, KeyError):
            continue
        if a and b:
            skip_ranges.append((a, b) if a <= b else (b, a))

    # What an excluded date MEANS. "There is no class that week" almost always
    # postpones the schedule -- the test happens the week term resumes and the
    # rhythm carries on from there -- it does not delete a test. Dropping was the
    # only behaviour at first, and on a real request (biweekly from Oct 13, no
    # uni Oct 23-28) it silently produced a 28-day hole and carried on as though
    # nothing had moved. "shift" is the default for that reason; "drop" is for
    # work that is genuinely cancelled rather than moved.
    mode = str(spec.get("on_excluded") or "shift").strip().lower()
    if mode not in {"shift", "drop"}:
        mode = "shift"

    horizon = today + timedelta(days=RECURRENCE_HORIZON_DAYS)
    step = _RECURRENCE_STEPS.get(repeat)
    # Shift a WEEK at a time for a weekly or biweekly series: moving day by day
    # would land a Tuesday test on a Thursday, and the weekday is the half of a
    # class schedule nobody restates.
    hop = 7 if repeat in _RECURRENCE_STEPS else 1
    kept, dropped, moved_notes, guard, nth = [], 0, [], 0, 0
    anchor = start                      # the cadence is measured from here
    cur = start

    def _next(n):
        return (_add_months(anchor, n) if repeat == "monthly"
                else anchor + timedelta(days=(step or 7) * n))

    while guard < 400:
        guard += 1
        if cur > horizon:
            notes.append("Stopped about 18 months out; add the rest nearer the time.")
            break
        if until and cur > until:
            break

        if _recurrence_excluded(cur, skip_dates, skip_ranges):
            placed = None
            if mode == "shift":
                probe = cur
                for _ in range(12):
                    probe = probe + timedelta(days=hop)
                    if probe > horizon or (until and probe > until):
                        break
                    if not _recurrence_excluded(probe, skip_dates, skip_ranges):
                        placed = probe
                        break
            if placed is None:
                dropped += 1
            else:
                moved_notes.append((cur, placed))
                kept.append(placed)
                # Re-anchor: everything after a postponement follows from the new
                # date, which is what "then we continue" means. Keeping the old
                # grid would put the next one 7 days after the moved test.
                anchor, nth = placed, 0
                if count and len(kept) >= count:
                    break
                if len(kept) >= RECURRENCE_CAP:
                    notes.append(f"Capped at {RECURRENCE_CAP} entries.")
                    break
                if repeat == "once":
                    break
                nth += 1
                cur = _next(nth)
                continue
        else:
            kept.append(cur)
            if count and len(kept) >= count:
                break
            if len(kept) >= RECURRENCE_CAP:
                notes.append(f"Capped at {RECURRENCE_CAP} entries.")
                break

        if repeat == "once":
            break
        # Always step from the ANCHOR, never from the last date produced.
        # Stepping from the result makes clamping cumulative: monthly from the
        # 31st gave Jan 31, Feb 28, then Mar 28 -- the 31st silently became the
        # 28th for the rest of the year. It also stops any drift accumulating.
        nth += 1
        cur = _next(nth)

    for was, now in moved_notes[:3]:
        notes.append(f"{was.isoformat()} fell in the dates you excluded, so it moved "
                     f"to {now.isoformat()} and the rest follow from there.")
    if len(moved_notes) > 3:
        notes.append(f"{len(moved_notes) - 3} more were moved the same way.")
    if dropped:
        notes.append(f"{dropped} date{'' if dropped == 1 else 's'} could not be placed "
                     f"outside the dates you excluded, so {'it was' if dropped == 1 else 'they were'} dropped.")
    return kept, notes


def _recurrence_events(spec, dates):
    """One event payload per date, in the shape /api/events already validates."""
    title = str(spec.get("title") or "").strip()[:500]
    course = _normalize_course_code(str(spec.get("course") or "")) or "OTHER"
    kind = str(spec.get("kind") or "event").strip().lower()
    if kind in {"test", "midterm", "final", "quiz"}:
        kind = "exam"          # a test is an exam
    if kind in {"remind", "reminders", "notification", "todo"}:
        kind = REMINDER_KIND
    if kind not in EVENT_KINDS:
        kind = "event"
    time_raw = str(spec.get("time") or "").strip()
    if time_raw and not _TIME_RE.match(time_raw):
        time_raw = ""
    out = []
    for i, day in enumerate(dates, start=1):
        label = title or "Event"
        if len(dates) > 1:
            label = f"{label} {i}"
        out.append({"title": label, "date": day.isoformat(), "time": time_raw,
                    "course": course, "kind": kind,
                    "location": str(spec.get("location") or "").strip()[:200]})
    return out


CALENDAR_SAMPLE_DAYS = 240       # how far the sample shown to the model reaches
CALENDAR_SAMPLE_BACK = 30
CALENDAR_SAMPLE_MAX = 90
CALENDAR_MATCH_CAP = 200         # how many rows one operation may select
CALENDAR_CHANGE_CAP = 120        # loud, never silent


def _calendar_summary(user_id, today):
    """What the student HAS, as counts rather than rows.

    The first version handed the model a flat list of entries and made every
    operation name ids out of it. That fails twice over: the list is capped, so
    on an account with thirty-five courses it never reached December and the
    entries a student asked about were simply not in it; and "the exams of
    ELEC2501" is a FILTER, not a list of ids -- the model refused the request
    outright, saying renaming "requires specific entry IDs".

    So the model gets the shape of the calendar (which courses, which kinds, how
    many, over what dates) and writes a filter. The server resolves it against
    every row the student has, which is complete by construction and needs no
    enumeration.
    """
    rows = (Task.query.filter_by(user_id=user_id)
            .filter(Task.sync_state != "dismissed")
            .filter(Task.due_raw != "", Task.due_raw.isnot(None)).all())
    by_course = {}
    for t in rows:
        key = (t.course_full or "OTHER", t.kind or "event")
        slot = by_course.setdefault(key, {"n": 0, "lo": "", "hi": "", "titles": []})
        slot["n"] += 1
        d = t.due_raw or ""
        if d and (not slot["lo"] or d < slot["lo"]):
            slot["lo"] = d
        if d and (not slot["hi"] or d > slot["hi"]):
            slot["hi"] = d
        if len(slot["titles"]) < 4:
            slot["titles"].append((t.title or "")[:46])
    lines = []
    for (course, kind), slot in sorted(by_course.items(), key=lambda kv: (-kv[1]["n"], kv[0])):
        lines.append(f'{course} | {kind} | {slot["n"]} entries | {slot["lo"]}..{slot["hi"]} '
                     f'| e.g. {"; ".join(slot["titles"])}')
    return "\n".join(lines[:60])


def _calendar_sample(user_id, today):
    """A window of real entries WITH ids, for "move the midterm" -- the cases
    where the student means one specific thing and naming it is the point."""
    lo = (today - timedelta(days=CALENDAR_SAMPLE_BACK)).isoformat()
    hi = (today + timedelta(days=CALENDAR_SAMPLE_DAYS)).isoformat()
    rows = (Task.query.filter_by(user_id=user_id)
            .filter(Task.sync_state != "dismissed")
            .filter(Task.due_raw >= lo, Task.due_raw <= hi)
            .order_by(Task.due_raw.asc(), Task.id.asc())
            .limit(CALENDAR_SAMPLE_MAX).all())
    return "\n".join(
        f'{t.id}|{t.due_raw or "?"}|{(t.due_time or "--")}|{t.course_full or "OTHER"}|'
        f'{(t.kind or "event")}|{(t.title or "")[:60]}' for t in rows)


_MATCH_VERB = {"delete": "delete", "move": "move", "retime": "retime",
               "rename": "rename", "recourse": "change the course of"}


def _match_description(op):
    """What an operation said it was looking for, in the student's own terms.

    Only used to explain a filter that found nothing, which is the one case
    where the student needs to know what Nexora went looking for.
    """
    m = op.get("match") if isinstance(op.get("match"), dict) else {}
    bits = []
    title = str(m.get("title_contains") or "").strip()
    course = str(m.get("course") or "").strip()
    kind = str(m.get("kind") or "").strip().lower()
    if title:
        bits.append(f"named like “{title}”")
    if kind in EVENT_KINDS:
        bits.append({"exam": "exams", "due": "deadlines",
                     "reminder": "reminders"}.get(kind, "events"))
    if course:
        bits.append(f"on {course}")
    frm, to = str(m.get("from") or "").strip(), str(m.get("to") or "").strip()
    if frm and to:
        bits.append(f"between {frm} and {to}")
    elif frm:
        bits.append(f"from {frm}")
    elif to:
        bits.append(f"up to {to}")
    return " ".join(bits)


def _resolve_known_course(value, user_id):
    """The student's OWN code for what they just typed, where there is one.

    Someone looking at entries filed under OTHER asks for "ELEC2501", and their
    course is ELEC2501B. Storing the string as typed moves the entries off OTHER
    and onto a code that still matches no course they have -- so the outline, the
    grades and the study planner go on ignoring them, and the only visible change
    is the label. That reads as fixed and is not.

    A code that uniquely extends, or is uniquely extended by, one of theirs wins.
    Two offerings that both match (ELEC2501A and ELEC2501B) are ambiguous, so the
    literal stands rather than Nexora picking a section for them.
    """
    code = _normalize_course_code(value or "")
    if not code or code == "OTHER":
        return ""
    known = {c for c in _known_course_codes(user_id) if c and c != "OTHER"}
    if code in known:
        return code
    near = [k for k in known if k.startswith(code) or code.startswith(k)]
    return near[0] if len(near) == 1 else code


def _calendar_match(op, user_id, pending=None):
    """The rows an operation applies to: explicit ids, or a filter resolved here.

    A filter that names nothing matches NOTHING, deliberately. "Delete my
    events" with an empty filter would otherwise clear the calendar, and a
    vague sentence must never be able to do that.
    """
    q = (Task.query.filter_by(user_id=user_id)
         .filter(Task.sync_state != "dismissed"))
    ids = [str(i).strip() for i in (op.get("ids") or []) if str(i).strip()]
    if ids:
        rows = q.filter(Task.id.in_(ids[:CALENDAR_MATCH_CAP])).all()
        return rows, len(ids) - len(rows)

    m = op.get("match") or {}
    if not isinstance(m, dict):
        return [], 0
    used = False
    # "not given" and "literally OTHER" are different filters, and they used to
    # be the same one: _normalize_course_code("") returns "OTHER", so the guard
    # against an unset field also threw away a deliberate OTHER -- which is the
    # one course a student ever asks about by name, because it is where every
    # entry lands that nothing named a course for.
    raw_course = str(m.get("course") or "").strip()
    if raw_course:
        course = _normalize_course_code(raw_course)
        if course:
            q, used = q.filter(Task.course_full == course), True
    kind = str(m.get("kind") or "").strip().lower()
    if kind in EVENT_KINDS:
        q, used = q.filter(Task.kind == kind), True
    contains = str(m.get("title_contains") or "").strip()
    if contains:
        # The model chains operations: asked to rename an entry and then move
        # it, it matched the second one on the name the FIRST one will create.
        # Resolving every filter against the stored titles found nothing and
        # half the request was silently dropped. Rows already being renamed in
        # this plan are matched on their new name.
        renamed = [rid for rid, title in (pending or {}).items()
                   if contains.lower() in (title or "").lower()]
        cond = Task.title.ilike("%" + contains + "%")
        if renamed:
            cond = or_(cond, Task.id.in_(renamed))
        q, used = q.filter(cond), True
    frm = parse_iso_date(str(m.get("from") or "").strip())
    to = parse_iso_date(str(m.get("to") or "").strip())
    if frm:
        q, used = q.filter(Task.due_raw >= frm.isoformat()), True
    if to:
        q, used = q.filter(Task.due_raw <= to.isoformat()), True
    if not used:
        return [], 0
    return q.order_by(Task.due_raw.asc()).limit(CALENDAR_MATCH_CAP).all(), 0


def _calendar_plan(operations, user_id, today):
    """Turn the model's operations into concrete, checked changes.

    Nothing is written here. Every row comes out of a query scoped to this
    student, so an id the model invented and a filter it guessed can both only
    ever reach rows they actually own. Dates are expanded by
    `_expand_recurrence`, never by the model.
    """
    changes, notes = [], []
    pending = {}            # row id -> the title a rename earlier in this plan gives it
    unknown_ops = []        # kinds the model asked for that this server cannot do
    if not isinstance(operations, list):
        return [], ["Nexora could not read that as calendar changes."]

    for op in operations[:40]:
        if not isinstance(op, dict):
            continue
        kind = str(op.get("op") or "").strip().lower()

        if kind == "add":
            dates, sub = _expand_recurrence(op, today)
            notes.extend(sub)
            for payload in _recurrence_events(op, dates):
                changes.append({"op": "add", **payload,
                                # The course is part of what is being agreed to.
                                # Without it on the label a student confirmed a
                                # series of tests and only found out afterwards
                                # that every one had been filed under OTHER.
                                "label": f"Add “{payload['title']}” on {payload['date']}"
                                         + (f" at {payload['time']}" if payload["time"] else "")
                                         + f" · {payload.get('course_full') or 'OTHER'}"})
            continue

        # An operation this server cannot carry out must SAY so. Dropping it
        # silently is how "change the course for Test 2,3,4,5 from OTHER to
        # ELEC2501" produced the sentence "I will update the course for Test 2,
        # Test 3, Test 4 and Test 5" directly above "Nexora found nothing to
        # change" -- a confident promise and a flat contradiction, on one screen.
        if kind not in {"delete", "move", "retime", "rename", "recourse"}:
            unknown_ops.append(kind or "(unnamed)")
            continue

        rows, missing = _calendar_match(op, user_id, pending)
        if missing:
            notes.append(f"{missing} entr{'y' if missing == 1 else 'ies'} named in that "
                         "request no longer exist, so they were left out.")
        if not rows:
            # A filter that finds nothing is the OTHER way a promise goes
            # unkept in silence. Asked to recourse the labs and also "push every
            # ELEC2501B test back by 7 days" when no test is on that course yet,
            # the reply said it was doing both, did one, and explained nothing.
            # Correct behaviour, invisible -- which is the half that reads as
            # the AI not thinking.
            desc = _match_description(op)
            verb = _MATCH_VERB.get(kind, kind)
            notes.append(f"Nothing matched the entries to {verb}"
                         + (f" ({desc})" if desc else "")
                         + ", so that part was not done.")
            continue

        # Dispatch on what the operation DESCRIBES, not only on what it is
        # labelled. Asked to "rename Elec Lab 3 and move it to December 20" the
        # model returned one operation named "rename" carrying a "to" as well,
        # and the move was silently dropped -- half a request, done confidently.
        to_date = parse_iso_date(str(op.get("to") or "").strip())
        by_days = op.get("by_days")
        has_move = bool(to_date) or by_days not in (None, "", 0)
        time_given = str(op.get("time") or "").strip()
        has_retime = kind == "retime" or bool(time_given)
        repl = op.get("replace") if isinstance(op.get("replace"), dict) else {}
        # "title" counts only on an op actually labelled rename -- an ADD is
        # handled above and returns, so this can never read an ADD's own title.
        has_rename = bool(str(repl.get("from") or "").strip()
                          or str(op.get("title_new") or "").strip()
                          or (kind == "rename" and str(op.get("title") or "").strip()))

        if kind == "delete":
            for row in rows:
                shown = pending.get(row.id, row.title)
                changes.append({"op": "delete", "id": row.id, "title": shown,
                                "date": row.due_raw or "",
                                "label": f"Delete “{shown}” on {row.due_raw or 'no date'}"})

        if has_move:
            to, by = to_date, by_days
            for row in rows:
                if to and len(rows) == 1:
                    target = to
                elif by not in (None, "", 0):
                    base = parse_iso_date(row.due_raw or "")
                    if not base:
                        continue
                    try:
                        target = base + timedelta(days=int(by))
                    except (TypeError, ValueError):
                        continue
                elif to:
                    # Moving many entries ONTO one date is almost never meant and
                    # cannot be undone in one go; say so rather than stack them.
                    notes.append(f"{len(rows)} entries matched, so they were not all moved "
                                 "onto one date. Say how many days to move them by instead.")
                    break
                else:
                    continue
                changes.append({"op": "move", "id": row.id,
                                "title": pending.get(row.id, row.title),
                                "from": row.due_raw or "", "date": target.isoformat(),
                                "label": f"Move “{pending.get(row.id, row.title)}” from "
                                         f"{row.due_raw or 'no date'} to {target.isoformat()}"})

        if has_retime:
            time_raw = time_given
            if time_raw and not _TIME_RE.match(time_raw):
                notes.append(f"Ignored the time “{time_raw}”; it is not a 24-hour time.")
                time_raw = None
            for row in (rows if time_raw is not None else []):
                shown = pending.get(row.id, row.title)
                changes.append({"op": "retime", "id": row.id, "title": shown,
                                "time": time_raw,
                                "label": (f"Set “{shown}” to {time_raw}"
                                          if time_raw else f"Clear the time on “{shown}”")})

        if has_rename:
            find = str(repl.get("from") or "").strip()
            into = str(repl.get("to") or "").strip()
            fixed = str(op.get("title_new") or op.get("title") or "").strip()[:500]
            for row in rows:
                current = pending.get(row.id, row.title) or ""
                if find:
                    # A substitution, so "Elec Lab 4" becomes "Elec Test 4" and
                    # the numbering survives. Setting one title across many rows
                    # would collapse a series into five identical entries.
                    new = re.sub(re.escape(find), into, current, flags=re.IGNORECASE).strip()
                elif fixed and len(rows) == 1:
                    new = fixed
                elif fixed:
                    notes.append(f"{len(rows)} entries matched one new name, which would make "
                                 "them identical. Say what to replace instead, such as "
                                 "“Elec Lab” to “Elec Test”.")
                    break
                else:
                    continue
                new = new[:500]
                if not new or new == current:
                    continue
                pending[row.id] = new
                changes.append({"op": "rename", "id": row.id, "title": new,
                                "from_title": current,
                                "label": f"Rename “{current}” to “{new}”"})

        # Which course an entry belongs to. Everything downstream joins on the
        # code -- the outline's weights, _course_standing, which block the study
        # plan says is for what -- so an entry stranded on OTHER is not a label
        # problem, it is invisible to every feature that matters.
        if kind == "recourse":
            wanted = _resolve_known_course(
                str(op.get("course_new") or op.get("course") or ""), user_id)
            if not wanted:
                notes.append("That did not name a course to move them to.")
            else:
                for row in rows:
                    was = row.course_full or "OTHER"
                    if was == wanted:
                        continue
                    shown = pending.get(row.id, row.title)
                    changes.append({"op": "recourse", "id": row.id, "title": shown,
                                    "course": wanted, "from_course": was,
                                    "label": f"Move “{shown}” from {was} to {wanted}"})

    if unknown_ops:
        names = ", ".join(sorted(set(unknown_ops)))
        notes.append(f"Nexora cannot do this to a calendar entry: {names}. "
                     "It can add, move, retime, rename, change the course, and delete.")

    if len(changes) > CALENDAR_CHANGE_CAP:
        notes.append(f"That came to {len(changes)} changes; showing the first "
                     f"{CALENDAR_CHANGE_CAP}. Ask for the rest separately.")
        changes = changes[:CALENDAR_CHANGE_CAP]
    return changes, notes


def _calendar_apply(changes, user_id):
    """Apply a plan the student has confirmed. Ownership is re-checked here --
    the plan makes a round trip through the browser, so it is not trusted."""
    owned = {t.id: t for t in Task.query.filter_by(user_id=user_id).all()}
    done = {"added": 0, "deleted": 0, "moved": 0, "retimed": 0, "renamed": 0,
            "recoursed": 0}

    for change in (changes or [])[:CALENDAR_CHANGE_CAP]:
        if not isinstance(change, dict):
            continue
        op = str(change.get("op") or "").strip().lower()

        if op == "add":
            fields, error = _event_fields(change)
            if error:
                continue
            fields.setdefault("course_full", "OTHER")
            fields.setdefault("course_prefix", "OTHER")
            base = fields["title"]
            db.session.add(Task(
                id=uuid4().hex, user_id=user_id,
                group_id=make_group_id(fields["course_full"], base), base_title=base,
                # A reminder is a nudge, not something to hand in.
                is_deadline=fields.get("kind") != REMINDER_KIND,
                source="manual", sync_state="active",
                created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"), **fields))
            done["added"] += 1
            continue

        row = owned.get(str(change.get("id") or "").strip())
        if row is None:
            continue

        if op == "delete":
            # The whole entry, not one row of it, and an import is dismissed
            # rather than deleted -- the same rules as /api/events DELETE, or a
            # three-row assignment reappears on its next date and the next sync
            # undoes the student's decision.
            for sib in Task.query.filter_by(user_id=user_id, group_id=row.group_id).all():
                if (sib.source or "manual") == "manual":
                    db.session.delete(sib)
                else:
                    sib.sync_state = "dismissed"
            done["deleted"] += 1
        elif op == "move":
            target = parse_iso_date(str(change.get("date") or "").strip())
            if target:
                row.due_raw = target.isoformat()
                done["moved"] += 1
        elif op == "retime":
            time_raw = str(change.get("time") or "").strip()
            if not time_raw or _TIME_RE.match(time_raw):
                row.due_time = time_raw
                done["retimed"] += 1
        elif op == "rename":
            title = str(change.get("title") or "").strip()[:500]
            if title:
                row.title = title
                if (row.source or "manual") == "manual":
                    row.base_title = title
                row.group_id = make_group_id(row.course_full or "OTHER", row.base_title or title)
                done["renamed"] += 1
        elif op == "recourse":
            # Re-resolved here rather than trusted: the plan went through the
            # browser, and this writes the key every other feature joins on.
            course = _resolve_known_course(str(change.get("course") or ""), user_id)
            if course:
                # group_id is derived from the course, so the whole group moves
                # together or an imported assignment's three rows split across
                # two courses and the calendar shows it twice.
                for sib in Task.query.filter_by(user_id=user_id,
                                                group_id=row.group_id).all():
                    sib.course_full = course
                    sib.course_prefix = course
                    sib.group_id = make_group_id(course, sib.base_title or sib.title or "")
                done["recoursed"] += 1

    db.session.commit()
    return done


ANNOUNCE_RESCAN_HOURS = 6        # how often the calendar may spend a call unasked
ANNOUNCEMENT_SCAN_DAYS = 75      # how far back an announcement can be and still be about work to come
ANNOUNCEMENT_SCAN_MAX = 14       # how many candidates reach the model
ANNOUNCEMENT_HORIZON_DAYS = 300  # how far ahead a stated date may be
# How many dates may be written unasked in one go. A term's outlines state a
# handful; a number far above that means something has been misread, and an
# undo that has to remove forty entries is not an undo.
OUTLINE_DATE_ADD_MAX = 12


def _announcement_candidates(user_id, today, zone):
    """Announcements recent enough, and date-bearing enough, to be worth reading.

    This feature existed once and was removed. It read dates out of announcements
    with a regular expression, and once the extension imported every term it read
    every old announcement too -- the dates carry no year, so a first-year test
    was offered as "Tue, Sep 29" this September, ten of them above the calendar.
    The note left behind said that if it came back it had to be current-term only,
    future-dated only and year-aware.

    So the deterministic helpers are the FILTER, not the answer: they decide
    which announcements are even worth a model's attention, and the publish date
    is the reference that gives a year-less "Nov 7" its year. The model then
    reads what the announcement actually means, and the server throws out
    anything in the past.
    """
    cutoff = (today - timedelta(days=ANNOUNCEMENT_SCAN_DAYS)).isoformat()
    rows = (CourseContent.query
            .filter_by(user_id=user_id, content_type="announcement")
            .filter(CourseContent.published_at >= cutoff)
            .order_by(CourseContent.published_at.desc()).limit(120).all())
    out = []
    for row in rows:
        blob = ((row.title or "") + "\n" + (row.content_text or "")).strip()
        # _EXAM_WORDS, not _looks_like_an_exam. That helper is
        # `_EXAM_WORDS and not _NOT_AN_EXAM`, and _NOT_AN_EXAM exists to stop
        # the OLD panel offering "exam review session" as an exam. Used as a
        # gate on what the model may even see, it threw away the announcement
        # this feature was built for: "the midterm exam Module has become
        # available for you to review the information" was vetoed on the word
        # "review". The regex decides what is worth a model's attention; the
        # model decides what it means. That is the whole point of it thinking.
        if not blob or not _EXAM_WORDS.search(blob):
            continue
        ref = parse_iso_date(local_date_iso(row.published_at, zone)) or today
        if _find_date(blob, ref) is None:
            continue                      # no date stated: nothing to offer
        out.append((row, ref, blob))
        if len(out) >= ANNOUNCEMENT_SCAN_MAX:
            break
    return out


def _outline_date_title(text, course):
    """What to call a date the outline states.

    `_exam_title` answers well when the row names an exam and answers "Exam"
    when it does not -- which is a confidently wrong label on a calendar, and
    it collapses two different rows onto one title and one stem. The outline's
    own words are the better answer: they are what the student will recognise,
    and they came from their own document.
    """
    raw = re.sub(r"\s+", " ", str(text or "")).strip()
    if _EXAM_WORDS.search(raw):
        return _exam_title(raw, course)
    # The course code is already the entry's course; repeating it in the title
    # is the "SYSC2004 - " every workspace row used to carry.
    cleaned = COURSE_REGEX.sub("", raw).strip(" -\u2013\u2014:,.")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return (cleaned or raw or "Course date")[:120]


def _outline_date_kind(text):
    """"exam" only when the outline says so.

    A project demo badged EXAM wears the loudest mark this calendar has and
    earns the study planner's revision ladder. `kind` was hardcoded "exam" on
    both paths, which is the `is_deadline=True` mistake: one value assumed for
    every row because it was true of the rows in front of us.
    """
    return "exam" if _EXAM_WORDS.search(str(text or "")) else "due"


def _term_verdicts(user_id, today):
    """{course_code: True | False} -- is this course in the CURRENT term?

    A code that is absent from the result could not be placed at all, which is
    a third answer and not the same as False. The `_evaluate_pass_rules` rule:
    "no" and "cannot say" are different facts, and collapsing them is how a
    student who pasted this term's outline into the grade calculator -- a
    profile with no `SyncedCourse` row behind it -- had the dates in it
    silently discarded.

    One definition, the dashboard's: a stated term outranks everything, and a
    course Brightspace never dated is read from its own deadlines
    (`_term_from_dates`) exactly as the course groups do.
    """
    label = _current_term_label(today)
    verdicts, undated = {}, set()
    for row in SyncedCourse.query.filter_by(user_id=user_id).all():
        code = row.course_code or ""
        if not code or bool(getattr(row, "is_hidden", False)):
            continue
        if _term_meta(row.term or "")[1]:
            # A stated term is an answer either way, and the newest offering
            # wins: a course taken twice is current if its current row is.
            verdicts[code] = verdicts.get(code, False) or (_term_label(row.term or "") == label)
        else:
            undated.add(code)
    undated -= set(verdicts)
    if undated:
        dates = {}
        for row in (Task.query.filter_by(user_id=user_id)
                    .filter(Task.course_full.in_(list(undated))).all()):
            if row.due_raw:
                dates.setdefault(row.course_full, []).append(row.due_raw)
        for code in undated:
            guess = _term_from_dates(dates.get(code, []))
            if guess:                       # no dates, no answer -- stay absent
                verdicts[code] = guess == label
    return verdicts


def _outline_date_uid(course, day, title):
    """The stable id for one outline-stated date.

    It is what stops a date the student deleted from coming straight back on
    the next page load: `delete_event` dismisses an imported row rather than
    removing it, so the uid survives and this never offers it again. The same
    rule `_import_deadlines` follows -- deleting something the LMS gave you is
    not undone by the next sync.
    """
    return f"outline:{course}:{day.isoformat()}:{_frozen_stem(title or '')}"[:255]


def _pending_outline_dates(user_id, today, zone):
    """Outline dates that belong on the calendar and are not on it.

    Only from a CONFIRMED analysis. An unconfirmed one is a reading of an
    outline that nobody has checked, and `_compute_official_result` already
    refuses to report a grade from one -- writing dates out of it while
    declining to report its grades would be the app trusting it in one place
    and not the other.
    """
    confirmed = set()
    for row in CourseOutlineProfile.query.filter_by(user_id=user_id).all():
        try:
            analysis = json.loads(row.grading_json or "{}")
        except (ValueError, TypeError):
            continue
        if analysis and analysis.get("confirmed") is not False:
            confirmed.add(row.course_full)
    if not confirmed:
        return []

    # `term_is_current` must be a YES. None means the course could not be
    # placed in a term at all, and this writes to a calendar without asking --
    # the preview may offer an unplaceable course with a tick beside it, but
    # nothing unasked-for is written on a guess about which year it is.
    found = [f for f in _outline_dated_assessments(user_id, today, zone)
             if f["course"] in confirmed
             and f.get("term_is_current") is True
             and today <= f["date"] <= today + timedelta(days=ANNOUNCEMENT_HORIZON_DAYS)]
    if not found:
        return []

    # Every state, dismissed included -- that is the whole point of the uid.
    known = {row[0] for row in db.session.query(Task.source_uid)
             .filter(Task.user_id == user_id,
                     Task.source_uid.in_([_outline_date_uid(f["course"], f["date"], f["title"])
                                          for f in found])).all()}
    out, seen = [], set()
    for f in found:
        uid = _outline_date_uid(f["course"], f["date"], f["title"])
        if uid in known or uid in seen:
            continue
        if _already_on_the_calendar(user_id, f["course"], f["date"], f["title"]):
            continue
        seen.add(uid)
        out.append(dict(f, uid=uid))
    return out[:OUTLINE_DATE_ADD_MAX]


def _already_on_the_calendar(user_id, course, day, title):
    """Whether this is a date the student already has.

    Offering a midterm that is already on the calendar is how a feature becomes
    noise, and this one was removed for being noise once already.
    """
    stem = _assessment_stem(title) if title else ""
    rows = (Task.query.filter_by(user_id=user_id)
            .filter(Task.sync_state != "dismissed")
            .filter(Task.due_raw.in_([day.isoformat(),
                                      (day - timedelta(days=1)).isoformat(),
                                      (day + timedelta(days=1)).isoformat()])).all())
    for row in rows:
        if course and (row.course_full or "") != course:
            continue
        other = _assessment_stem(row.title or "")
        if stem and other and (stem in other or other in stem):
            return True
        if (row.kind or "") == "exam":
            return True               # an exam already sits on that day
    return False


def _outline_dated_assessments(user_id, today, zone):
    """Dates the outline pipeline already pulled out, that never reached the calendar.

    An analysed outline records `important_dates` -- "Midterm 2, October 30, 6pm,
    Southam" -- and the course workspace shows them while the calendar, the one
    place a student goes to find out when things are, never did.

    No model runs here. The pipeline did that work when the outline was analysed,
    and re-reading structured output with an LLM would spend quota to learn
    nothing. That also means this picks up a REVISED outline for free: a
    re-analysis rewrites `grading_json`, and the next scan sees the new dates.

    `_looks_like_an_exam` is deliberately not the gate, for the same reason it is
    not the gate on announcements: it is `_EXAM_WORDS and not _NOT_AN_EXAM`, and
    _NOT_AN_EXAM vetoes an entry for mentioning a review. A row in
    `important_dates` is already the outline saying "this date matters".
    """
    out = []
    rows = CourseOutlineProfile.query.filter_by(user_id=user_id).all()
    verdicts = _term_verdicts(user_id, today)
    for profile in rows:
        try:
            analysis = json.loads(profile.grading_json or "{}")
        except (ValueError, TypeError):
            continue
        course = profile.course_full or "OTHER"
        # A third-year account carries first-year outlines -- "import
        # everything" made sure of it -- and a date printed as "October 30"
        # states no year, so `_find_date` anchors it to the nearest
        # occurrence, which is this October. Offering a first-year MATH 1004
        # test as a date this term is precisely what got the old "exams found
        # in your course material" panel deleted.
        #
        # A course KNOWN to be in another term is dropped here, for every
        # caller. A course that cannot be placed is carried with
        # `term_is_current: None`, and what to do about that is the caller's
        # decision: the preview offers it with a tick beside it, the auto-add
        # refuses to write it.
        current = verdicts.get(course)
        if current is False:
            continue
        # The outline's own year is the reference, so "Oct 30" in a Fall outline
        # is this Fall and not whichever one the server happens to be in.
        reference = today
        for item in (analysis.get("important_dates") or [])[:60]:
            if not isinstance(item, dict):
                continue
            description = str(item.get("description") or item.get("title") or "").strip()
            raw = str(item.get("date") or "").strip()
            if not description and not raw:
                continue
            when = _find_date(raw, reference) or _find_date(description, reference)
            if not when:
                continue
            out.append({
                "course": course,
                "term_is_current": current,
                "date": when,
                "title": _outline_date_title(description or raw, course),
                # Not every date an outline states is an exam, and the badge is
                # the loudest thing the calendar can say about a day.
                "kind": _outline_date_kind(description or raw),
                "time": _find_time(raw) or _find_time(description) or "",
                "location": _find_location(description) or "",
                "why": (description or raw)[:240],
            })
    return out


IMAGE_MAX_BYTES = 8 * 1024 * 1024
IMAGE_MIMES = {"image/png", "image/jpeg", "image/webp", "image/gif"}

# A timetable is a small table, not an outline, and the default vision chain is
# ordered for the harder job. Measured on a real Carleton exam schedule,
# 2026-10-09: 3.7-flash (which leads that chain) timed out at 60s, 3.6-flash
# answered 503 after 8.3s, 3.8-flash took 29.1s -- so roughly 70 seconds was
# spent on dead candidates before anything answered. flash-lite transcribed the
# same image in 2.0s with all seven courses and every date present. The full
# chain still follows, so a lite failure costs nothing but the usual fallback.
# End to end on that image: 106s before, 4.8s after.
def _anchor_undated_year(month, day, today):
    """The year for a row printed as "07-Sep", which states no year at all.

    A course schedule is written for people who already know which term it is,
    so most of them print the day and the month and nothing else. The year is
    then the one thing on the row that nobody wrote down -- and it is exactly
    what the "exams found in your course material" panel got wrong before it was
    deleted: it offered a MATH 1004 test from first year as "Tue, Sep 29" this
    September, ten of them above the calendar.

    So the year is never the model's to choose. The server takes the nearest
    occurrence to the student's own today, which is right for a term schedule
    read during that term in either direction -- 07-Sep lands in the autumn just
    gone, 07-Dec in the December ahead -- and is at worst six months out where a
    guess could be a whole year out.
    """
    best = None
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue                      # 29 February in a common year
        gap = abs((candidate - today).days)
        if best is None or gap < best[0]:
            best = (gap, candidate)
    return best[1] if best else None


_WEEKDAY_INDEX = {"monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1,
                  "wednesday": 2, "wed": 2, "thursday": 3, "thu": 3, "thurs": 3,
                  "friday": 4, "fri": 4, "saturday": 5, "sat": 5,
                  "sunday": 6, "sun": 6}


def _day_in_stated_week(stated, weekday_name):
    """The actual date of a weekday inside a week a schedule named.

    A great many course schedules are printed by WEEK -- "Week of 19 October" --
    because the lab or tutorial falls on whichever day that student is enrolled
    for. Turning that into a date is arithmetic, and the model proved it cannot
    be trusted with it: asked for the Tuesday of the week of 19 October it
    answered 2026-10-21 (a Wednesday) from a table and 2026-10-20 (correct) from
    the same information written as prose. Two answers to one question, one of
    them a day out, on exactly the screen a student checks to decide what to do.

    The week is anchored on its Monday rather than on the printed date itself,
    so "week of Sunday 18 October" and "week of Monday 19 October" mean the same
    week -- which is what they mean to the student reading the schedule.
    """
    index = _WEEKDAY_INDEX.get(str(weekday_name or "").strip().lower())
    if stated is None or index is None:
        return None
    monday = stated - timedelta(days=stated.weekday())
    return monday + timedelta(days=index)


_TIMETABLE_VISION_MODELS = (["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
                            + _gemini_model_candidates(vision=True))

# Deliberately not "exam timetable": the table that prompted the instruction
# support is a weekly lab/tutorial schedule with a Note column carrying
# "Thanksgiving Monday", "Fall Break" and "Midterm", and the note column is
# where half the meaning lives.
_SCHEDULE_OCR_PROMPT = (
    "Read this screenshot of a university timetable or course schedule exactly. "
    "Transcribe every visible row and preserve the table structure, keeping each "
    "row on its own line with its columns in order. Include column headers, and "
    "include every note or comment column even when most of its cells are empty. "
    "Do not summarise, reorder, omit or infer anything that is not printed. "
    "Return plain text only."
)


@app.route("/api/calendar/from-image", methods=["POST"])
@ai_limit
@login_required
@requires_active
def calendar_from_image():
    """Read a timetable out of a screenshot, following what the student says.

    A university publishes finals as a table -- course, type, date, start, end --
    and a student otherwise types seven of them in by hand, which is both the
    most tedious thing Nexora could ask for and the easiest place to make a
    mistake that matters.

    **The picture is half of it; the sentence beside it is the other half.** The
    table that prompted this is a weekly lab/tutorial schedule, and what the
    owner wanted from it was "for everything written as Tutorial here, treat it
    as Test -- Tutorial 2 would be Test 2 for ELEC". No amount of reading the
    image produces that: the word Test is not printed anywhere on it, and nor is
    the course. An image reader with no instruction can only ever give back what
    the table already says, which the student can already see.

    So `instruction` reaches the same call the image does, and may rename rows,
    change what kind of entry they become, say which course they belong to, and
    drop the rows that are not wanted. Everything the rest of the calendar does
    still holds: the model decides WHAT each row means, the SERVER resolves every
    date, and nothing is written until the student has seen the list and
    confirmed it. `understood` comes back with the plan so a misread instruction
    is visible on the page rather than silently reshaping a term.
    """
    upload = request.files.get("image")
    if upload is None:
        return jsonify({"error": "Attach a screenshot of your timetable."}), 400
    raw = upload.read(IMAGE_MAX_BYTES + 1)
    if not raw:
        return jsonify({"error": "That file was empty."}), 400
    if len(raw) > IMAGE_MAX_BYTES:
        return jsonify({"error": "That image is too large. Keep it under 8 MB."}), 400
    mime = (upload.mimetype or "").split(";")[0].strip().lower()
    if mime not in IMAGE_MIMES:
        return jsonify({"error": "Attach a PNG, JPG, WEBP or GIF."}), 400

    instruction = str(request.form.get("instruction") or "").strip()[:500]
    today = _today_for_request()
    try:
        text = _gemini_image_to_outline_text(raw, mime, prompt=_SCHEDULE_OCR_PROMPT,
                                             models=_TIMETABLE_VISION_MODELS)
    except Exception as exc:
        app.logger.warning("Timetable OCR failed: %s", exc)
        return jsonify({"error": ("Nexora's AI is at its limit right now. Try again "
                                  "later, or add the dates with + Add event."
                                  if _looks_like_quota_error(exc) else
                                  "Nexora could not read that image.")}), 503
    if not str(text or "").strip():
        return jsonify({"error": "Nexora could not read any text in that image."}), 422

    codes = sorted(_known_course_codes(current_user.id))
    schema = {"understood": "",
              "rows": [{"course": "", "title": "", "kind": "exam", "date": "",
                        "year_printed": False, "names_a_week": False, "weekday": "",
                        "time": "", "location": "", "skip": False, "why": ""}]}
    rules = [
        f"Today is {today.isoformat()}. Every date is ISO yyyy-mm-dd.",
        "The text below was transcribed from a student's timetable or course "
        "schedule. Turn each row that schedules something on a date into one "
        "entry.",
        "Use the START date and START time. Ignore end times and durations.",
        'Set skip true for a row that schedules nothing -- "No sessions", a '
        "break or holiday with no activity, a blank date, a placeholder.",
        # The course is as often named in the INSTRUCTION as in the table -- a
        # schedule printed by one course rarely repeats its own code on every
        # row -- and it is named loosely there: "for elec" has to resolve to
        # ELEC2501B, or the entries land under a code that joins to no outline,
        # no grades and no study plan.
        "course should match one of the student's own codes whenever the row or "
        "the instruction names that course, however loosely it is written and "
        "even without the section letter. Theirs are: "
        + (", ".join(codes) or "none imported yet") + ". "
        "If none matches, use the code exactly as it is printed.",
        "title is what the entry should be called on a calendar. Default to "
        "what the row itself calls the activity.",
        # A university's exam schedule names the COURSE, the date, the time and
        # the room, and never the activity -- so the default above would title
        # every row with a course code, and `_major_assessment_label` would see
        # no word that means an exam. The FINAL badge, the outlined day and the
        # planner's revision ladder all hang off that word being there.
        'A FINAL EXAM SCHEDULE is a table of courses each with a date, a start '
        'time and a room, naming no other activity. Title every row of one '
        '"Final Exam", set kind "exam", and put the building and room in '
        "location.",
        'kind is "exam" for anything sat or graded, "event" otherwise.',
        # The year is the one part of the date a course schedule usually never
        # prints, so the server replaces it. Asking for this flag is cheaper
        # and far more reliable than asking the model not to guess.
        'year_printed is true only if the row itself shows a year. A row '
        'reading "07-Sep" shows none, so it is false -- still give your best '
        "date, and the server will fix the year.",
        # Measured: asked for the Tuesday of "Week of 19 October" the model
        # answered 2026-10-21 (a Wednesday) from a table and 2026-10-20
        # (correct) from the same facts written as prose. It must report the
        # week and let the server count the days.
        'names_a_week is true when the row gives a WEEK rather than a day -- '
        '"Week of 19 October", "w/c 19 Oct". Put that week\'s own date in date '
        "and do NOT work out the weekday yourself.",
        'weekday is the day the student\'s instruction asks for inside that '
        'week ("Monday".."Sunday"), or "" if they did not say. The server turns '
        "the week and the weekday into the date.",
        'time is 24-hour HH:MM taken from the start time, or "" if blank.',
        "why is the row as printed, so the student can check it.",
    ]
    if instruction:
        rules += [
            "",
            "THE STUDENT'S INSTRUCTION outranks the defaults above. It may "
            "rename rows, change their kind, name the course, and say which "
            "rows to leave out. Apply it to every row it covers.",
            'For example "treat every Tutorial as a Test" turns a row reading '
            '"Tutorial (2)" into title "Test 2", kind "exam".',
            "INSTRUCTION: " + instruction,
            "",
            "understood: one sentence to the student saying what you took the "
            "instruction to mean, naming the rename and the course if they gave "
            "one. Say so plainly if you could not follow part of it.",
        ]
    else:
        rules += ["", 'understood: "".']
    rules += ["", "TIMETABLE TEXT:", str(text)[:12000]]
    try:
        parsed = _gemini_json("You turn a transcribed exam timetable into JSON rows. "
                              "Output only JSON.",
                              "Return strict JSON matching this schema:\n"
                              + json.dumps(schema, indent=2) + "\n\n" + "\n".join(rules),
                              # Turning a transcribed table into rows is
                              # mechanical, so it starts on flash-lite rather
                              # than walking the thinking chain.
                              max_tokens=2000, mode="fast")
    except Exception as exc:
        app.logger.warning("Timetable parse failed: %s", exc)
        return jsonify({"error": "Nexora read the image but could not make sense of "
                                 "the table. Try a clearer screenshot."}), 503
    if isinstance(parsed, list):
        parsed = {"rows": parsed}
    rows = (parsed or {}).get("rows") if isinstance(parsed, dict) else None
    if not isinstance(rows, list):
        rows = []

    changes, notes, skipped, undated, already, past = [], [], 0, 0, 0, 0
    for item in rows[:40]:
        if not isinstance(item, dict):
            continue
        if item.get("skip"):
            skipped += 1
            continue
        day = parse_iso_date(str(item.get("date") or "").strip())
        if not day:
            undated += 1
            continue
        # The year on a row that never printed one is the model's guess, and a
        # guess here is a whole year out rather than a day out. See
        # _anchor_undated_year: the server takes the nearest occurrence instead.
        if not item.get("year_printed"):
            anchored = _anchor_undated_year(day.month, day.day, today)
            if anchored:
                day = anchored
        # A row that names a week, and an instruction that names the day inside
        # it, are two facts; the date between them is arithmetic and belongs
        # here. Done after the year is settled, because the week's own date is
        # usually printed without one.
        if item.get("names_a_week"):
            in_week = _day_in_stated_week(day, item.get("weekday"))
            if in_week:
                day = in_week
        # Resolved on the server, not left to the prompt. "for elec" came back
        # as ELEC, and a row filed under ELEC when the student's course is
        # ELEC2501B joins to no outline, no grades and no study plan -- the same
        # dead end as OTHER, wearing a better label.
        course = _resolve_known_course(str(item.get("course") or ""),
                                       current_user.id) or "OTHER"
        title = str(item.get("title") or "").strip()[:200] or "Scheduled"
        if _already_on_the_calendar(current_user.id, course, day, title):
            already += 1
            continue
        # Same mapping _recurrence_events uses -- EVENT_KINDS is due|exam|event
        # and a test is an exam. `due` is deliberately unreachable from here: it
        # means an LMS deadline, and this row came from a picture.
        kind = str(item.get("kind") or "event").strip().lower()
        if kind in {"test", "midterm", "final", "quiz", "exam"}:
            kind = "exam"
        else:
            kind = "event"
        time_raw = str(item.get("time") or "").strip()
        if time_raw and not _TIME_RE.match(time_raw):
            time_raw = ""
        gone = day < today
        if gone:
            past += 1
        changes.append({
            "op": "add", "title": title, "date": day.isoformat(), "time": time_raw,
            "course": course, "kind": kind,
            "location": str(item.get("location") or "").strip()[:200],
            "source_title": "Timetable",
            "why": str(item.get("why") or "").strip()[:240],
            # A term schedule always carries weeks that have already happened.
            # They are offered rather than dropped -- a row the student can see
            # in their own picture must not vanish without a word -- but the
            # sheet leaves them unticked, so nothing from last month is added by
            # pressing one button.
            "past": gone,
            "label": f"Add “{title}” on {day.isoformat()}"
                     + (f" at {time_raw}" if time_raw else "")
                     + f" · {course}",
        })

    if skipped:
        notes.append(f"{skipped} row{'s' if skipped != 1 else ''} scheduled nothing.")
    if undated:
        notes.append(f"{undated} row{'s' if undated != 1 else ''} stated no date.")
    if already:
        notes.append(f"{already} {'is' if already == 1 else 'are'} already on your calendar.")
    if past:
        notes.append(f"{past} {'date has' if past == 1 else 'dates have'} already "
                     "passed, so they start unticked.")
    if not changes and not notes:
        notes.append("Nexora found nothing dated in that image.")
    understood = ""
    if isinstance(parsed, dict):
        understood = str(parsed.get("understood") or "").strip()[:400]
    return jsonify({"ok": True, "preview": True, "changes": changes,
                    "counts": {"add": len(changes)} if changes else {},
                    "understood": understood, "notes": notes})


@app.route("/api/calendar/outline-dates", methods=["POST"])
@login_required
@requires_active
def add_outline_dates():
    """Put the dates a confirmed outline states onto the calendar.

    Deliberately NOT behind `ai_limit`: no model runs here. The pipeline did
    the extraction when the outline was analysed, so this is a database read
    and a write, and charging it against the quota that protects outline
    analysis would be charging for nothing.

    POST, not GET, for the reason `/api/tour` is: it writes, and a prefetch
    must not spend it. The page asks after it has painted; the SERVER decides
    whether there is anything to do, the same split as `/api/sync/auto` --
    three open tabs each ask, and the uid check means only the first writes.
    """
    today = _today_for_request()
    zone = _user_zone(current_user)
    pending = _pending_outline_dates(current_user.id, today, zone)
    if not pending:
        return jsonify({"ok": True, "added": 0, "events": []})

    events = []
    for found in pending:
        title = found["title"][:200]
        course = found["course"]
        task = Task(
            id=uuid4().hex, user_id=current_user.id,
            group_id=make_group_id(course, title), title=title, base_title=title,
            course_full=course, course_prefix=course_prefix(course),
            due_raw=found["date"].isoformat(), due_time=found["time"] or "",
            location=found["location"] or "", kind=found.get("kind") or "exam",
            is_deadline=True,
            # Not "manual": `delete_event` removes a manual row outright and
            # dismisses an imported one, and dismissal is what has to happen
            # here -- a deleted row whose uid is gone would be written again on
            # the next load, which is the delete looking broken.
            source="outline", sync_state="active", source_uid=found["uid"],
            created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )
        db.session.add(task)
        events.append({"id": task.id, "title": title, "course": course,
                       "date": task.due_raw, "time": task.due_time,
                       "why": found.get("why", "")})
    db.session.commit()
    return jsonify({"ok": True, "added": len(events), "events": events})


@app.route("/api/calendar/scan-announcements", methods=["POST"])
@ai_limit
@login_required
@requires_active
def scan_announcements():
    """Find dates your instructors announced but never put on the calendar.

    The announcement that prompted this said a midterm "is set to Saturday Nov 7
    at 2PM". Brightspace publishes that as prose in an announcement and never as
    a calendar item, so Nexora had every word of it and the calendar stayed
    empty -- which, as the owner put it, is most of the point of the calendar.

    Nothing is written. It returns changes in the same shape the calendar
    assistant uses, so the student confirms them through the same path.
    """
    data = request.get_json(silent=True) or {}
    today = _today_for_request()
    zone = _user_zone(current_user)
    # Dates the outline pipeline already extracted. Deterministic, so these cost
    # nothing and are collected whether or not anything is announced.
    outline_changes, outline_past, outline_have = [], 0, 0
    for found in _outline_dated_assessments(current_user.id, today, zone):
        day = found["date"]
        if day < today:
            outline_past += 1
            continue
        if day > today + timedelta(days=ANNOUNCEMENT_HORIZON_DAYS):
            continue
        if _already_on_the_calendar(current_user.id, found["course"], day, found["title"]):
            outline_have += 1
            continue
        outline_changes.append({
            "op": "add", "title": found["title"], "date": day.isoformat(),
            "time": found["time"], "course": found["course"],
            "kind": found.get("kind") or "exam",
            "location": found["location"], "source_title": "Course outline",
            "why": found["why"],
            "label": f"Add “{found['title']}” on {day.isoformat()}"
                     + (f" at {found['time']}" if found["time"] else "")
                     + f" · {found['course']}",
        })

    candidates = _announcement_candidates(current_user.id, today, zone)
    if not candidates:
        notes = []
        if outline_past:
            notes.append(f"{outline_past} date{'s' if outline_past != 1 else ''} in your "
                         "outlines have already passed.")
        if outline_have:
            notes.append(f"{outline_have} {'is' if outline_have == 1 else 'are'} already "
                         "on your calendar.")
        if not outline_changes and not notes:
            notes.append("No announcement or course outline states a date that is not "
                         "already on your calendar.")
        return jsonify({"ok": True, "preview": True, "changes": outline_changes,
                        "counts": {"add": len(outline_changes)} if outline_changes else {},
                        "understood": "", "notes": notes})

    listing = []
    for i, (row, ref, blob) in enumerate(candidates):
        listing.append(f"[{i}] course={row.course_full or 'OTHER'} "
                       f"published={ref.isoformat()}\n{blob[:900]}")
    schema = {"found": [{"i": 0, "is_dated_assessment": True, "title": "",
                         "kind": "exam", "date": "", "time": "", "location": "",
                         "why": ""}]}
    rules = [
        f"Today is {today.isoformat()}. Every date is ISO yyyy-mm-dd.",
        "Each block below is one announcement. Decide whether it STATES the date "
        "of a test, midterm, exam, quiz or other sitting the student must attend.",
        'Set is_dated_assessment false when it only mentions one in passing -- '
        '"the midterm will be covered in the review", "marks are released" -- or '
        "when the date is of something else, like a lecture or an office hour.",
        "A year is often missing. Use the announcement's published date to decide "
        "which year is meant; it is almost always the next occurrence after it.",
        "title is what a student would want to see on their calendar, short, and "
        "naming the assessment rather than quoting the announcement.",
        'kind is "exam" for any sitting, "due" for something to hand in.',
        'time is 24-hour HH:MM, or "" if none is stated. Never invent one.',
        "why is a short quote from the announcement that states the date.",
        "Leave out any announcement that states no date.",
        "",
        "ANNOUNCEMENTS:",
        "\n\n".join(listing),
    ]
    # The clock moves when a CALL is about to be spent, not when the page asks.
    # An outline-only scan costs nothing and must not use up the budget that
    # stops a student's ten calendar visits becoming ten Gemini calls.
    if data.get("auto"):
        current_user.announce_scan_at = datetime.utcnow()
        db.session.commit()

    try:
        parsed = _gemini_json("You find dated assessments in course announcements. "
                              "Output only JSON.",
                              "Return strict JSON matching this schema:\n"
                              + json.dumps(schema, indent=2) + "\n\n" + "\n".join(rules),
                              max_tokens=1600, mode="quick")
    except Exception as exc:
        app.logger.warning("Announcement scan failed: %s", exc)
        return jsonify({"error": ("Nexora's AI is at its limit right now. Try again "
                                  "later, or add the date with + Add event."
                                  if _looks_like_quota_error(exc) else
                                  "Nexora could not read your announcements just now.")}), 503
    if isinstance(parsed, list) and parsed:
        parsed = {"found": parsed}
    found = (parsed or {}).get("found") if isinstance(parsed, dict) else None
    if not isinstance(found, list):
        found = []

    changes, notes, skipped_past, skipped_have = [], [], 0, 0
    for item in found[:ANNOUNCEMENT_SCAN_MAX]:
        if not isinstance(item, dict) or not item.get("is_dated_assessment"):
            continue
        try:
            row, ref, _blob = candidates[int(item.get("i"))]
        except (TypeError, ValueError, IndexError):
            continue
        day = parse_iso_date(str(item.get("date") or "").strip())
        if not day:
            continue
        # Future-dated only, and never further out than a year -- the two rules
        # the old version broke. A model reading "Nov 7" out of a 2024
        # announcement would otherwise put it on next month's calendar.
        if day < today:
            skipped_past += 1
            continue
        if day > today + timedelta(days=ANNOUNCEMENT_HORIZON_DAYS):
            continue
        course = row.course_full or "OTHER"
        title = str(item.get("title") or "").strip()[:200] or (row.title or "Exam")
        if _already_on_the_calendar(current_user.id, course, day, title):
            skipped_have += 1
            continue
        kind = str(item.get("kind") or "exam").strip().lower()
        if kind not in EVENT_KINDS:
            kind = "exam"
        time_raw = str(item.get("time") or "").strip()
        if time_raw and not _TIME_RE.match(time_raw):
            time_raw = ""
        changes.append({
            "op": "add", "title": title, "date": day.isoformat(), "time": time_raw,
            "course": course, "kind": kind,
            "location": str(item.get("location") or "").strip()[:200],
            "source_title": row.title or "",
            "why": str(item.get("why") or "").strip()[:240],
            "label": f"Add “{title}” on {day.isoformat()}"
                     + (f" at {time_raw}" if time_raw else "")
                     + f" · {course}",
        })

    # Outline dates first: they are the course's own statement of when things
    # are, and an announcement is usually a change to one of them.
    seen = {(c["course"], c["date"]) for c in outline_changes}
    changes = outline_changes + [c for c in changes if (c["course"], c["date"]) not in seen]
    skipped_past += outline_past
    skipped_have += outline_have

    if skipped_past:
        notes.append(f"{skipped_past} stated a date that has already passed.")
    if skipped_have:
        notes.append(f"{skipped_have} {'is' if skipped_have == 1 else 'are'} already on your calendar.")
    if not changes and not notes:
        notes.append("Nothing new. Every date your announcements state is already "
                     "on your calendar.")
    return jsonify({"ok": True, "preview": True, "changes": changes,
                    "counts": {"add": len(changes)} if changes else {},
                    "understood": "", "notes": notes,
                    "scanned": len(candidates)})


@app.route("/api/calendar/ai-events", methods=["POST"])
@ai_limit
@login_required
@requires_active
def calendar_ai_events():
    """Say what you want done to your calendar; check the changes; apply them.

    This is an assistant with access to the calendar, not a form with a chat box
    on it. It adds, moves, deletes, retimes and renames, and when a request is
    none of those it says so -- the first version answered "change the colour for
    CCDP2100" by offering to create an event called "Change course color", which
    is the worst kind of wrong: confident, plausible and useless.

    Two calls, always. The first reads the request against the student's real
    entries and returns a PREVIEW of every change. The second applies the plan
    they confirmed. Deletes are in scope now, so acting on a model's first guess
    is out of the question.

    The split that makes it safe is the one the planner uses: the model chooses
    WHAT to do and to WHICH entries, picking from ids it was given; the server
    works out every date, and re-checks every id on the way back in.
    """
    data = request.get_json(silent=True) or {}
    today = _today_for_request()

    # The announcement scan shares this endpoint's preview/confirm shape, so the
    # sheet, the Apply button and the ownership re-check are one implementation.
    if data.get("scan"):
        return scan_announcements()

    if data.get("confirm"):
        changes = data.get("changes")
        if not isinstance(changes, list) or not changes:
            return jsonify({"error": "Nothing to apply."}), 400
        done = _calendar_apply(changes, current_user.id)
        if not any(done.values()):
            return jsonify({"error": "None of those changes could be applied."}), 400
        return jsonify({"ok": True, "done": done})

    text = str(data.get("text") or "").strip()
    if not text:
        return jsonify({"error": "Say what you want doing to your calendar."}), 400
    if len(text) > 2000:
        return jsonify({"error": "That is too long. Ask for one thing at a time."}), 400

    summary = _calendar_summary(current_user.id, today)
    sample = _calendar_sample(current_user.id, today)
    codes = sorted(_known_course_codes(current_user.id))

    schema = {
        "understood": "", "unsupported": "",
        "operations": [{"op": "add", "title": "", "course": "", "kind": "exam",
                        "time": "", "location": "", "start": "", "repeat": "once",
                        "count": 0, "until": "", "skip_dates": [], "skip_ranges": [],
                        "on_excluded": "shift",
                        "match": {"course": "", "kind": "", "title_contains": "",
                                  "from": "", "to": ""},
                        "ids": [], "to": "", "by_days": 0,
                        "replace": {"from": "", "to": ""}, "title_new": "",
                        "course_new": ""}],
    }
    rules = [
        f"Today is {today.isoformat()}. Every date is ISO yyyy-mm-dd.",
        'Each operation has an "op" of: add, move, delete, retime, rename, '
        "recourse.",
        "ADD: set title, course, kind, time, start. For something repeating also "
        'set repeat ("weekly", "biweekly", "monthly"), and count or until. '
        "skip_ranges [[from,to],...] and skip_dates are holidays they excluded. "
        'on_excluded is "shift" when a date landing in a gap should move after it '
        'and the rest carry on ("no class that week", "we continue after"), and '
        '"drop" only when that one is cancelled outright. Default "shift".',
        "",
        "MOVE, DELETE, RETIME, RENAME and RECOURSE choose their entries in ONE of "
        "two ways, and you do not need to list anything to use them:",
        '  (a) "match": a filter the server runs over ALL their entries. Set any '
        'of course, kind, title_contains, from, to. This is how you do "all the '
        'exams of ELEC2501" or "every Module quiz" -- you do NOT need ids, and '
        'you must NOT refuse for want of ids. At least one field must be set.',
        '  (b) "ids": only when they mean specific entries you can see in the '
        "sample below. Never invent an id.",
        "",
        'MOVE takes "to" (one entry onto a date) or "by_days" (shift them all).',
        "RETIME takes time.",
        'RENAME takes "replace": {"from": ..., "to": ...} -- a substitution inside '
        'each title, so "Elec Lab 4" becomes "Elec Test 4" and the numbering '
        'survives. Use "title_new" ONLY when exactly one entry is meant; giving '
        "many entries one name would make them identical.",
        # Entries land on OTHER whenever nothing named a course, and a student
        # looking at them wants exactly this and nothing else. Without the verb
        # the model promised the change in `understood` and emitted an op that
        # was silently dropped.
        'RECOURSE changes which course entries belong to. Put the new code in '
        '"course_new", and use "match" to choose them -- match.course is which '
        'course they are on NOW ("OTHER" is allowed there), course_new is where '
        "they are going. This is the op for \"these are ELEC2501, not OTHER\".",
        "",
        'kind is "exam" for tests, midterms, finals and quizzes, "due" for work to '
        'hand in, "reminder" when they want to BE REMINDED of something rather '
        'than recording an assessment ("remind me to...", "remind me about..."), '
        'otherwise "event".',
        'A reminder is emailed at its time, so give it one. If they said no time, '
        'leave time "" and the server uses their morning -- never guess an hour '
        'they did not say.',
        "course must be one of the student's own codes or \"\". Theirs are: "
        + (", ".join(codes) or "none imported yet") + ".",
        "Never invent a course code or an id.",
        'time is 24-hour HH:MM, or "" if they gave none. Never guess a time.',
        "If the request is not something a calendar can do -- changing colours, "
        "settings or grades, anything that is not an entry and a date -- put why "
        'in "unsupported", leave operations empty, and do NOT invent an entry. '
        "Needing to act on many entries at once is NOT a reason to call something "
        "unsupported; use a match filter.",
        "understood is one short sentence to the student saying what you are "
        "about to do, including anything you were unsure about.",
        "",
        "WHAT THEY HAVE (course | kind | count | dates | example titles):",
        summary or "(nothing imported yet)",
        "",
        "SOME ENTRIES WITH IDS (id|date|time|course|kind|title):",
        sample or "(nothing in this window)",
    ]
    prompt = ("Return strict JSON matching this schema:\n" + json.dumps(schema, indent=2)
              + "\n\n" + "\n".join(rules) + "\n\nREQUEST: " + text)
    try:
        parsed = _gemini_json("You turn a student's request into calendar operations. "
                              "Output only JSON.", prompt, max_tokens=1800, mode="quick")
    except Exception as exc:
        app.logger.warning("Calendar AI failed: %s", exc)
        message = ("Nexora's AI is at its limit right now. Use + Add event, or edit "
                   "an entry by clicking it."
                   if _looks_like_quota_error(exc) else
                   "Nexora could not read that. Try naming the course, the dates, "
                   "and what you want done.")
        return jsonify({"error": message}), 503
    if isinstance(parsed, list) and parsed:
        parsed = parsed[0]          # flash-lite sometimes wraps the object in a list
    if not isinstance(parsed, dict):
        return jsonify({"error": "Nexora could not read that."}), 503

    understood = str(parsed.get("understood") or "").strip()
    unsupported = str(parsed.get("unsupported") or "").strip()
    if unsupported:
        return jsonify({"error": unsupported, "understood": understood,
                        "unsupported": True}), 422

    changes, notes = _calendar_plan(parsed.get("operations"), current_user.id, today)
    if not changes:
        # Usually this is not a misreading -- it is that nothing matched. Saying
        # "could not work out any changes" sends a student off to rephrase a
        # request that was perfectly clear and simply had no entries to act on.
        return jsonify({"error": "Nexora found nothing to change. It can only act on "
                                 "entries already in your calendar, between a month "
                                 "back and about five months ahead. "
                                 + (" ".join(notes) or ""),
                        "understood": understood}), 422

    counts = {}
    for c in changes:
        counts[c["op"]] = counts.get(c["op"], 0) + 1
    return jsonify({"ok": True, "preview": True, "understood": understood,
                    "notes": notes, "counts": counts, "changes": changes})


# ============================
# Finding exams a student has not put on their calendar
# ============================
# The dates are already in the building: an analysed outline records
# important_dates, and announcements say "Midterm 2 is on Oct 30 at 6pm in
# Southam". Neither ever became a calendar entry, so a student who had done
# everything Nexora asked still had to copy their own midterms across by hand.
#
# Deliberately deterministic. Dates are the one thing a model must not be
# allowed to be creative about, and this runs on every page view -- a Gemini
# call here would burn the quota the outline pipeline needs.

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun",
     "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}

# "Midterm 2", "Final Exam", "Unit Test 1", "Term Test", "Quiz 3"
_EXAM_WORDS = re.compile(
    r"\b((?:unit|term)\s*\d*\s*test|final\s+exam(?:ination)?|final|"
    r"midterm(?:\s+exam)?|mid-term|test|quiz|exam(?:ination)?)\b", re.I)
# Words that make an "exam" mention about something other than a sitting.
_NOT_AN_EXAM = re.compile(
    r"\b(practice|review|prep(?:aration)?|sample|past|mock|solutions?|"
    r"answers?|study\s+guide|office\s+hours|tutorial\s+on)\b", re.I)

_DATE_PATTERNS = [
    # 2026-10-30
    (re.compile(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b"), ("y", "m", "d")),
    # Oct 30, 2026 / October 30 2026 / Oct. 30
    (re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+"
                r"(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(20\d{2}))?\b", re.I), ("mon", "d", "y?")),
    # 30 October 2026
    (re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+"
                r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?:,?\s+(20\d{2}))?\b", re.I),
     ("d", "mon", "y?")),
]

_TIME_PATTERNS = [
    # 6:30 pm / 6 pm
    re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?\b", re.I),
    # 18:30
    re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b"),
]

_LOCATION_RE = re.compile(
    r"\b(?i:in|at|room|location)\b[:\s]+(?i:the\s+)?"
    r"((?:[A-Z][A-Za-z.]*\s+){0,3}"
    r"(?:Hall|Building|Centre|Center|Theatre|Theater|Gym|Room|Fieldhouse)"
    r"(?:\s+\d{1,4}[A-Z]?)?|[A-Z]{2,4}\s?\d{2,4})\b")


def _guess_year(month, day, reference=None):
    """An outline says "Oct 30" and means the term in progress. Assume the next
    occurrence, so a date in the past few weeks stays in the past rather than
    jumping a year forward."""
    reference = reference or date.today()
    for year in (reference.year, reference.year + 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if candidate >= reference - timedelta(days=45):
            return candidate
    return None


def _find_date(text, reference=None):
    for pattern, order in _DATE_PATTERNS:
        match = pattern.search(text or "")
        if not match:
            continue
        groups = match.groups()
        try:
            if order[0] == "y":
                return date(int(groups[0]), int(groups[1]), int(groups[2]))
            fields = dict(zip(order, groups))
            month = _MONTHS[fields["mon"][:3].lower()]
            day = int(fields["d"])
            year = fields.get("y?")
            if year:
                return date(int(year), month, day)
            return _guess_year(month, day, reference)
        except (ValueError, KeyError, TypeError):
            continue
    return None


def _find_time(text):
    for pattern in _TIME_PATTERNS:
        match = pattern.search(text or "")
        if not match:
            continue
        groups = match.groups()
        try:
            hour = int(groups[0])
            minute = int(groups[1] or 0)
        except (TypeError, ValueError):
            continue
        if len(groups) == 3 and groups[2]:
            meridiem = groups[2].lower()
            if hour == 12:
                hour = 0 if meridiem == "a" else 12
            elif meridiem == "p":
                hour += 12
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return f"{hour:02d}:{minute:02d}"
    return None


def _find_location(text):
    match = _LOCATION_RE.search(text or "")
    return match.group(1).strip()[:255] if match else ""


def _looks_like_an_exam(text):
    text = str(text or "")
    return bool(_EXAM_WORDS.search(text)) and not _NOT_AN_EXAM.search(text)


# A quiz is not a midterm. _EXAM_WORDS above deliberately includes "quiz"
# because the old suggestion panel wanted anything that smelled like a sitting;
# what has to stand out on a calendar is the handful of things that decide the
# grade. Flagging every pre-lab quiz as major is the same as flagging nothing.
# "Final" is an ordinary adjective on coursework -- final draft, final
# submission, final report, final project -- and the qualifier here used to be
# OPTIONAL, so the bare word matched wherever it stood. "Week 7 Quiz ... Final
# Subtopic Report ... Final Submission" wore the FINAL badge, which is the
# loudest thing this calendar can say about a day.
#
# `_NOT_AN_EXAM` could never have caught it: that list is about *practice* and
# *review*, a rehearsal of the thing rather than a different thing wearing the
# same word.
#
# Two positive signals, and no blacklist of nouns -- the `_material_section`
# decision. A list of what names the final is short; a list of everything
# "final" might be modifying is endless and wrong the first time a course
# invents a new one. Anything unrecognised still collects its EXAM or TEST
# badge below, so this can only ever DOWNGRADE a tag, never drop a row.
_FINAL_ALONE = re.compile(r"^\W*finals?\W*$", re.I)


def _names_the_final(title):
    """The title says THE final exam, not that something is the final one.

    Qualified ("Final Exam", "Final Test"), or the word standing alone as the
    assessment once the course code is taken off -- which is how a university
    exam schedule prints it, with no noun for it to be modifying.
    """
    text = str(title or "")
    if re.search(r"\bfinal\s+(exam|examination|test|assessment)\b", text, re.I):
        return True
    return bool(_FINAL_ALONE.match(COURSE_REGEX.sub("", text)))


_MAJOR_WORDS = [
    ("MIDTERM", re.compile(r"\b(midterm|mid-term|mid\s+term)(\s+(exam|examination|test))?\b", re.I)),
    ("TEST", re.compile(r"\b((?:unit|term|chapter)\s*\d*\s*test|test\s*\d*)\b", re.I)),
    ("EXAM", re.compile(r"\bexam(ination)?\b", re.I)),
]
# Task.kind, when the student added it by hand.
_MAJOR_KINDS = {"exam", "midterm", "final", "test"}


def _major_assessment_label(kind, title):
    """"FINAL" / "MIDTERM" / "TEST" / "EXAM" for something that decides a
    grade, or "" for ordinary work.

    The title is the only signal that works for imported deadlines, which is
    nearly all of them: Brightspace hands over every assignment and quiz as the
    same kind of thing, so a midterm arrives as `kind='due'` exactly like a
    discussion-board post. A student scanning a month needs to see which two
    squares matter, and `kind` alone would show them none.

    _NOT_AN_EXAM still applies -- "midterm review session" and "practice final"
    are not the sitting, and flagging them is how a calendar stops being
    trusted.
    """
    title = str(title or "")
    if _NOT_AN_EXAM.search(title):
        return ""
    kind = str(kind or "").strip().lower()
    if _names_the_final(title):
        return "FINAL"
    for label, pattern in _MAJOR_WORDS:
        if pattern.search(title):
            return label
    if kind in _MAJOR_KINDS:
        return "EXAM" if kind == "exam" else kind.upper()
    return ""


# Eight, because past eight a student cannot hold the mapping in their head and
# the legend is doing all the work anyway.
COURSE_COLOUR_COUNT = 8


def _course_colour_map(codes):
    """One colour per course, and the SAME colour on every screen.

    Assigned by position in the sorted list rather than by hashing the code.
    The hash version (`sum(ord(ch) for ch in course) % 8`) collided: any two
    codes whose letters happen to sum alike shared a colour, so a student with
    four courses could see two of them in the same paint and a legend would be
    a lie. Sorted position cannot collide while there are eight or fewer.

    Stable within a term, which is what matters -- a colour shifts only when
    the set of courses itself changes, and the legend on the page shows it.
    """
    return {code: i % COURSE_COLOUR_COUNT
            for i, code in enumerate(sorted({str(c or "").strip() for c in codes if str(c or "").strip()}))}


def _student_course_colours(user_id, extra=()):
    """The colour map, identical on every screen that paints a course.

    One definition of the FUNCTION was not enough. The calendar built its map
    from the courses with dated work and the study plan from its own mix of
    enrolments, sessions and timetable blocks, so the two sorted lists differed
    and SYSC2004 came out blue on one page and green on the other -- caught by
    reading both in the browser, one screenshot apart.

    The primary set is courses with dated work, because that is what both pages
    are actually about. Anything else -- a course on the timetable that has no
    deadlines yet -- is appended AFTER, so it can never shift a colour that is
    already in use somewhere else.
    """
    primary = sorted({str(t.course_full or "").strip()
                      for t in Task.query.filter_by(user_id=user_id).all()
                      if str(t.course_full or "").strip()})
    out = {code: i % COURSE_COLOUR_COUNT for i, code in enumerate(primary)}
    for code in sorted({str(c or "").strip() for c in extra if str(c or "").strip()} - set(out)):
        out[code] = len(out) % COURSE_COLOUR_COUNT
    # A choice the student made outranks the automatic map, and is applied HERE
    # rather than at any one call site -- this function exists because the
    # calendar and the study plan once built their own maps and disagreed about
    # what colour SYSC2004 was. An override honoured on one screen and not the
    # other would be that same bug, reintroduced by the feature meant to fix it.
    for row in CourseColour.query.filter_by(user_id=user_id).all():
        code = str(row.course_full or "").strip()
        if code:
            out[code] = int(row.colour_index or 0) % COURSE_COLOUR_COUNT
    return out


def _exam_title(text, course):
    """A short name for the entry: the exam phrase itself, plus the number that
    tells two of them apart.

    Reading forward from the match with a character class was too eager -- for
    "Unit 1 Test in week 5" it stopped at "Unit 1" and dropped the word that
    said what it was.
    """
    match = _EXAM_WORDS.search(str(text or ""))
    if not match:
        return "Exam"
    name = re.sub(r"\s+", " ", match.group(0)).strip(" -")
    # "Midterm 2" -- the number follows the phrase rather than sitting inside it.
    trailing = re.match(r"\s*#?\s*(\d{1,2}|[IVX]{1,4})\b", str(text)[match.end():])
    if trailing and not re.search(r"\d", name):
        name = f"{name} {trailing.group(1)}"
    return name.title()[:120] or "Exam"


def _detect_course_exams(user, course, profile_json, reference=None):
    """Candidates from one course's analysed outline and its announcements."""
    found = []

    try:
        analysis = json.loads(profile_json or "{}")
    except Exception:
        analysis = {}
    for item in (analysis.get("important_dates") or [])[:60]:
        if not isinstance(item, dict):
            continue
        description = str(item.get("description") or item.get("title") or "")
        if not _looks_like_an_exam(description):
            continue
        when = _find_date(str(item.get("date") or ""), reference) or _find_date(description, reference)
        if not when:
            continue
        found.append({
            "title": _exam_title(description, course), "course": course,
            "date": when.isoformat(), "time": _find_time(description) or "",
            "location": _find_location(description), "kind": "exam",
            "source": "Course outline", "detail": description[:300],
        })

    announcements = CourseContent.query.filter_by(
        user_id=user.id, course_full=course).filter(
        CourseContent.content_type.in_(["announcement", "news"])).order_by(
        CourseContent.updated_at.desc()).limit(40).all()
    for row in announcements:
        text = f"{row.title or ''}. {(row.content_text or '')[:1200]}"
        if not _looks_like_an_exam(text):
            continue
        when = _find_date(text, reference)
        if not when:
            continue
        found.append({
            "title": _exam_title(text, course), "course": course,
            "date": when.isoformat(), "time": _find_time(text) or "",
            "location": _find_location(text), "kind": "exam",
            "source": "Announcement", "detail": (row.title or "")[:300],
        })
    return found


def _existing_exam_keys(user):
    """What is already on the calendar, so a suggestion is never a duplicate."""
    keys = set()
    for row in Task.query.filter_by(user_id=user.id).all():
        if (row.sync_state or "") == "dismissed":
            continue
        keys.add((str(row.course_full or "").upper(),
                  str(row.due_raw or ""),
                  re.sub(r"[^a-z0-9]+", "", str(row.title or "").lower())[:24]))
    return keys


def _exam_suggestions(user, reference=None):
    profiles = CourseOutlineProfile.query.filter_by(user_id=user.id).all()
    by_course = {p.course_full: p.grading_json for p in profiles}
    courses = {c.course_code for c in SyncedCourse.query.filter_by(user_id=user.id).all()
               if c.course_code and not bool(getattr(c, "is_hidden", False))}
    courses.update(by_course.keys())

    existing = _existing_exam_keys(user)
    today = reference or date.today()
    out, seen = [], set()
    for course in sorted(courses):
        for item in _detect_course_exams(user, course, by_course.get(course), reference):
            when = parse_iso_date(item["date"])
            if not when or when < today:
                continue      # a sitting that has already happened is not news
            key = (course.upper(), item["date"],
                   re.sub(r"[^a-z0-9]+", "", item["title"].lower())[:24])
            if key in existing or key in seen:
                continue
            seen.add(key)
            out.append(item)
    out.sort(key=lambda x: (x["date"], x["course"]))
    return out[:25]


@app.route("/api/exams/suggestions")
@login_required
def exam_suggestions():
    items = _exam_suggestions(current_user)
    return jsonify({"ok": True, "count": len(items), "suggestions": items})


@app.route("/api/exams/accept", methods=["POST"])
@login_required
@requires_active
def accept_exam_suggestions():
    """Create the ones the student ticked. Never automatic: these are read out
    of prose by a regex, and a wrong exam date is worse than no exam date."""
    data = request.get_json(silent=True) or {}
    wanted = data.get("events")
    if not isinstance(wanted, list) or not wanted:
        return jsonify({"error": "Nothing was selected."}), 400
    existing = _existing_exam_keys(current_user)
    created = []
    for item in wanted[:25]:
        if not isinstance(item, dict):
            continue
        fields, error = _event_fields({
            "title": item.get("title"), "date": item.get("date"),
            "time": item.get("time") or "", "course": item.get("course") or "OTHER",
            "kind": "exam", "location": item.get("location") or "",
            "notes": item.get("detail") or "",
        })
        if error:
            continue
        key = (str(fields.get("course_full", "OTHER")).upper(), fields["due_raw"],
               re.sub(r"[^a-z0-9]+", "", fields["title"].lower())[:24])
        if key in existing:
            continue
        existing.add(key)
        base = fields["title"]
        task = Task(
            id=uuid4().hex, user_id=current_user.id,
            group_id=make_group_id(fields.get("course_full", "OTHER"), base),
            base_title=base, is_deadline=True, source="manual", sync_state="active",
            created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"), **fields,
        )
        db.session.add(task)
        created.append(_event_json(task))
    db.session.commit()
    return jsonify({"ok": True, "created": created, "count": len(created)})


# ============================
# The study planner
# ============================
# Nexora can do this properly because it already knows three things a generic
# planner never does: when the student is in class, when each piece of work is
# due, and what each piece is worth. So time goes where it moves the grade,
# instead of being spread evenly over courses.
#
# The scheduling is arithmetic, not a model. A plan has to be the same plan
# when you look at it twice, has to explain why each block is there, and must
# not cost quota to redraw. Gemini reads the timetable image; nothing more.

STUDY_HORIZON_DAYS = 14
# Days before an exam that revision may start. Matches the top rung of
# _EXAM_LADDER: starting earlier than the first stage has nothing to say.
EXAM_REVISION_WINDOW = 14
MAX_CONSECUTIVE_SAME = 2       # sessions in a row on one thing before switching

# Rough hours of work a thing deserves, before weight is taken into account.
# A student can always drag more or less at it; these only set proportions.
_BASE_EFFORT = {
    "exam": 6.0, "final": 8.0, "midterm": 5.0, "test": 3.0, "quiz": 1.5,
    "assignment": 3.0, "project": 6.0, "lab": 2.0, "report": 3.0,
    "essay": 5.0, "presentation": 3.0, "reading": 1.5, "event": 0.0,
}

_KIND_WORDS = [
    ("final", re.compile(r"\bfinal\b", re.I)),
    ("midterm", re.compile(r"\bmid[- ]?term\b", re.I)),
    ("exam", re.compile(r"\bexam(?:ination)?\b", re.I)),
    ("test", re.compile(r"\btest\b", re.I)),
    ("quiz", re.compile(r"\bquiz\b", re.I)),
    ("project", re.compile(r"\bproject|milestone\b", re.I)),
    ("essay", re.compile(r"\bessay|paper\b", re.I)),
    ("presentation", re.compile(r"\bpresentation|seminar\b", re.I)),
    ("lab", re.compile(r"\blab\b", re.I)),
    ("report", re.compile(r"\breport\b", re.I)),
    ("reading", re.compile(r"\breading|chapter\b", re.I)),
    ("assignment", re.compile(r"\bassignment|problem\s+set|homework\b", re.I)),
]

# What to actually do in the block. "Study BIOL for 90 minutes" is the advice
# that makes plans useless; a verb and an object is something a person can start.
_FOCUS = {
    "final": "Work through past questions and the topics you score worst on",
    "midterm": "Redo the hardest problems from the covered modules, closed-book",
    "exam": "Practise questions under time, then review what you got wrong",
    "test": "Practise questions from the covered material",
    "quiz": "Skim the module and answer the practice questions",
    "assignment": "Draft the next section and note what you are stuck on",
    "project": "Move one deliverable forward and commit what you finish",
    "essay": "Outline, then write one section without editing",
    "presentation": "Build the next two slides and say them out loud once",
    "lab": "Read the manual section and pre-answer the questions",
    "report": "Write up the results section from your data",
    "reading": "Read actively and write five questions on it",
    "work": "Make progress and note where you got stuck",
}


def _item_kind(title, category=""):
    hay = f"{title} {category}"
    for name, pattern in _KIND_WORDS:
        if pattern.search(hay):
            return name
    return "work"


_CAMEL_SPLIT = (re.compile(r"(?<=[a-z0-9])(?=[A-Z])"),      # finalExam  -> final Exam
                re.compile(r"(?<=[A-Z])(?=[A-Z][a-z])"),    # MCQTest    -> MCQ Test
                re.compile(r"(?<=[A-Za-z])(?=\d)"))         # Assignment3 -> Assignment 3


def _split_camel(name):
    """"FinalExam" is two words, and a gradebook writes it as one.

    Brightspace item names are typed by whoever built the grade book, and
    `FinalExam`, `Midterm_Total` and `Assignment3` are all the same assessment
    as the spaced version. The underscore already came out for free; the case
    boundary did not, so MATH1104F's `FinalExam` matched no component and the
    outline's own Final Exam was reported as not covered by the scheme.

    Acronyms survive: the split is before a capital that STARTS a word, so
    `MCQ` stays one token and `MCQTest` becomes two.
    """
    out = str(name or "")
    for pattern in _CAMEL_SPLIT:
        out = pattern.sub(" ", out)
    return out


def _frozen_stem(name):
    """`_assessment_stem` as it stood before `_split_camel`, for STORED keys.

    `_outline_date_uid` is the only place a stem is written to the database,
    and its entire job is to be stable: it is what stops a date the student
    deleted from coming back on the next page load. Improving the matcher must
    not silently un-dismiss a calendar entry, so this one is frozen on
    purpose. Never route a stored key through the matcher's normaliser again.
    """
    key = re.sub(r"[^a-z0-9]+", " ", str(name or "").lower()).strip()
    return _stem_tail(key)


def _stem_tail(key):
    key = re.sub(r"\b\d+\b", " ", key)                     # "unit 2 test" -> "unit test"
    key = re.sub(r"\b([ivx]{1,4})\b", " ", key)            # "midterm II"  -> "midterm"
    words = [re.sub(r"e?s$", "", w) if len(w) > 3 else w for w in key.split()]
    return " ".join(w for w in words if w)


def _assessment_stem(name):
    """A key that matches a numbered instance to its group.

    An outline lists "Unit tests" worth 30; the deadlines are "Unit 1 Test",
    "Unit 2 Test", "Unit 3 Test". Plain containment misses that in both
    directions -- neither string contains the other -- so the number and the
    plural come off before comparing.
    """
    return _stem_tail(re.sub(r"[^a-z0-9]+", " ", _split_camel(name).lower()).strip())


def _stems_match(left, right):
    """Whether two assessment names name the same assessment.

    The test is a PREFIX on a token boundary, in either direction, never plain
    containment. A gradebook names an instance after its group -- "Assignment
    3: Gate-level implementation" belongs to "Assignments" -- and an outline
    often names a group more fully than the gradebook does, so both directions
    are legitimate.

    **A word in FRONT changes the assessment**, and that is what containment
    cannot see. "lab" sits inside "pre lab quiz", so a substring test answered
    a lab component with a Pre-Lab Quiz mark: a student with no lab marks at
    all was shown "Labs 16/16, 100%" and told the course's lab requirement was
    already satisfied. Same family as a bare "final" matching "Final Lab
    Exam", and the same fix as `_stem_owns` -- match on token boundaries, not
    on characters.
    """
    a = tuple(x for x in str(left or "").split() if x)
    b = tuple(x for x in str(right or "").split() if x)
    if not a or not b:
        return False
    for longer, shorter in ((a, b), (b, a)):
        if len(longer) >= len(shorter) and all(
                _same_token(x, y) for x, y in zip(longer, shorter)):
            return True
    return False


def _same_token(left, right):
    """One word of an assessment name, allowing for how it was singularised.

    `_assessment_stem` strips a trailing "es", which turns "quizzes" into
    "quizz" while "quiz" stays "quiz" -- so a component called "Pre-lab
    quizzes" stopped recognising its own "Pre-lab quiz 1". Tolerating a
    doubled final consonant fixes that class without widening the match: the
    extra character has to REPEAT the last one, so "lab" still does not reach
    "label".
    """
    if left == right:
        return True
    longer, shorter = (left, right) if len(left) > len(right) else (right, left)
    return (len(longer) - len(shorter) == 1 and longer[:-1] == shorter
            and longer[-1] == shorter[-1])


_AGGREGATE_WORDS = ("total", "totals", "overall", "cumulative", "combined",
                    "aggregate", "sum", "final grade", "course grade")


def _drop_aggregate_word(stem):
    """"Midterm_Total" names the midterm, not a component called Total.

    A grade book publishes an assessment that arrived in pieces as the pieces
    plus a roll-up: SYSC2310 has `Mid_MCQ`, `Mid_Last_Question` and
    `Midterm_Total`. The outline calls that one thing "Midterm", so the
    roll-up has a word the component does not, and `_stems_match` is a prefix
    test -- "midterm total" against "midterm exam" agrees on the first token
    and disagrees on the second, which is a refusal.

    Dropping a trailing aggregate word is safe here because it only ever
    decides WHICH component the item feeds. Whether the roll-up is then used
    as the total, with its parts left out of the sum, is
    `_split_total_from_parts`' decision and is made on arithmetic rather than
    on this word -- three ordinary labs are indistinguishable from a total and
    its parts by name alone.
    """
    words = str(stem or "").split()
    while len(words) > 1 and words[-1] in _AGGREGATE_WORDS:
        words.pop()
    return " ".join(words)


def _instance_head(name):
    """The family a NUMBERED item belongs to, or "" when it names no series.

    "Lab 1 Assignment" is one of the labs; "Lab Introduction Quiz" is not, and
    nothing about the words can tell them apart -- both begin with "lab" and
    both carry a word after it. **The number is the difference**, and it is
    the only honest signal: a grade book numbers the instances of a group and
    does not number the one-off that happens to sit beside them.

    So the head is whatever stands BEFORE the first number, stemmed. The FIRST
    one, because "Assignment 6 (Midterm 2 Practice)" is the sixth assignment
    and not the second midterm.
    """
    words = re.sub(r"[^a-z0-9]+", " ", _split_camel(name).lower()).split()
    head = []
    for word in words:
        if word.isdigit() or re.fullmatch(r"[ivx]{1,4}", word):
            return _stem_tail(" ".join(head))
        head.append(word)
    return ""


def _belongs_to_family(item_name, component_name):
    """Whether a numbered item is an instance of this component's family.

    The head has to sit at one END of the component's name, never inside it.
    Both ends are real: a grade book names the instance after the group
    ("Lab 1 Assignment" under "Lab Reports"), and an outline names the group
    more fully than the grade book does ("Assignment 1" under "Mastering
    Engineering Assignments"), which is ECOR1034B.

    **Anywhere-inside is the bug this is one step away from.** "lab" sits in
    the middle of "pre lab quizzes", so a run-anywhere test would answer a
    Pre-lab Quiz component with Lab 1's mark -- the mirror image of the
    substring test that once reported a lab requirement satisfied for a
    student with no lab marks at all.
    """
    head = _instance_head(item_name)
    if not head:
        return False
    other = _assessment_stem(component_name)
    if not other:
        return False
    a, b = head.split(), other.split()
    if len(a) > len(b):
        return False
    return (all(_same_token(x, y) for x, y in zip(a, b))
            or all(_same_token(x, y) for x, y in zip(a, b[len(b) - len(a):])))


def _match_assessment(title, table):
    """Find the entry in `table` that this piece of work belongs to.

    Three tries, strongest first, and the ORDER is the whole safety argument:
    a name that matches outright is never reinterpreted, and the looser rules
    only ever see what the stricter ones refused.

      1. the stems name the same assessment (`_stems_match`)
      2. the same, with a trailing aggregate word off the item
         ("Midterm_Total" -> the Midterm)
      3. the item is a numbered instance of the component's family
         ("Lab 1 Assignment" -> Lab Reports)

    Nothing here is a guess at MEANING -- every tier is a string rule with a
    stated reason. An item that survives all three is left unmapped and said
    out loud, because inventing a home for it is how "Labs 16/16" happened.
    """
    if not table:
        return None
    if title in table:
        return table[title]
    stem = _assessment_stem(title)
    if not stem:
        return None
    # Longest name first: where both "Midterm" and "Midterm Total" could claim
    # an item the more specific one is the better answer, and leaving it to
    # whichever order the dict happens to have is the `_newest_offering_per_
    # code` bug one screen over.
    ordered = sorted(table.items(), key=lambda kv: -len(str(kv[0])))
    for name, value in ordered:
        other = _assessment_stem(name)
        if GRADE_RULES_LEGACY:
            if other and (other == stem or other in stem or stem in other):
                return value
        elif _stems_match(stem, other):
            return value
    if GRADE_RULES_LEGACY:
        return None
    rolled = _drop_aggregate_word(stem)
    if rolled and rolled != stem:
        for name, value in ordered:
            if _stems_match(rolled, _assessment_stem(name)):
                return value
    for name, value in ordered:
        if _belongs_to_family(title, name):
            return value
    return None


def _course_study_brief(user_id, course):
    """{assessment name -> what to actually do for it}, read from the outline.

    This is the difference between "study BIOL for 90 minutes" and "Unit 2
    Test: cellular respiration and photosynthesis -- work the module 4-6
    problems". The outline already lists the topics; nothing else in Nexora was
    reading them.

    Cached on the outline profile. Read-only here: building is a separate,
    explicit request, because it costs a Gemini call.
    """
    profile = CourseOutlineProfile.query.filter_by(user_id=user_id, course_full=course).first()
    if not profile or not profile.study_brief_json:
        return {}
    try:
        data = json.loads(profile.study_brief_json)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _build_course_brief(user_id, course):
    """Ask Gemini, once, what each assessment in this course covers."""
    profile = CourseOutlineProfile.query.filter_by(user_id=user_id, course_full=course).first()
    if not profile:
        return None, "Nexora has not read an outline for this course yet."
    try:
        analysis = json.loads(profile.grading_json or "{}")
    except Exception:
        analysis = {}
    components = [c.get("name") for c in (analysis.get("input_components")
                                          or analysis.get("components") or [])
                  if isinstance(c, dict) and c.get("name")]
    if not components:
        return None, "That outline has no assessments to plan around yet."

    outline = _outline_row_for(user_id, course)
    outline_text = _sanitize_extracted_text((outline.content_text or "") if outline else "")
    # Module and lecture titles say what the course is actually covering, which
    # an outline's topic list sometimes does not.
    modules = [f"- {row.module_name or row.title}" for row in CourseContent.query.filter_by(
        user_id=user_id, course_full=course).filter(
        CourseContent.content_type.in_(["lecture", "resource", "outline"])).order_by(
        CourseContent.updated_at.desc()).limit(40).all()]
    rules = [str(r) for r in (analysis.get("rules") or [])][:8]

    if len(outline_text.strip()) < 200 and not modules:
        return None, "There is not enough course material saved yet for this to be worth doing."

    schema = {"assessments": [{
        "name": "Unit 2 Test",
        "topics": ["cellular respiration", "photosynthesis"],
        "how": "Work the module 4-6 problems closed-book, then review what you missed",
    }]}
    instructions = (
        "You are planning revision for one university course.\n"
        f"The assessments are exactly: {json.dumps(components, ensure_ascii=False)}\n"
        "1. Return one entry per assessment in that list, using its name verbatim. "
        "Do not invent assessments and do not rename them.\n"
        "2. topics: at most four short topic names, taken from the outline or the module "
        "titles. If the outline does not say what an assessment covers, return an empty list "
        "rather than guessing.\n"
        "3. how: one sentence, an instruction the student can start on. Name the thing to do "
        "and the material to do it with. Never say \"study\" or \"review the material\".\n"
        "4. Say nothing about dates, weights or marks. Nexora already knows those."
    )
    try:
        parsed = _gemini_json(
            "You turn a course outline into concrete revision instructions. Output only JSON.",
            f"Return strict JSON matching this schema:\n{json.dumps(schema, indent=2)}\n\n"
            f"{instructions}\n\nOUTLINE:\n{outline_text[:24000]}\n\n"
            "MODULES AND MATERIAL:\n" + "\n".join(modules[:40]) + "\n\n"
            "RULES THE OUTLINE STATES:\n" + "\n".join(rules),
            max_tokens=2200)
    except Exception as exc:
        app.logger.warning("Study brief failed for %s: %s", course, exc)
        if _looks_like_quota_error(exc):
            return None, ("Nexora's AI has hit its usage limit for now. Your plan still works "
                          "from weights and deadlines; try this again later.")
        return None, "Nexora could not read that outline for topics right now."

    known = {re.sub(r"[^a-z0-9]+", " ", c.lower()).strip(): c for c in components}
    brief = {}
    for entry in (parsed.get("assessments") if isinstance(parsed, dict) else None) or []:
        if not isinstance(entry, dict):
            continue
        key = re.sub(r"[^a-z0-9]+", " ", str(entry.get("name") or "").lower()).strip()
        name = known.get(key) or next((v for k, v in known.items() if key and (key in k or k in key)), None)
        if not name:
            continue          # a component this course does not have
        topics = [str(t).strip()[:60] for t in (entry.get("topics") or [])
                  if str(t).strip()][:4]
        how = str(entry.get("how") or "").strip()[:300]
        if not how and not topics:
            continue
        brief[name] = {"topics": topics, "how": how}

    if not brief:
        return None, "Nexora could not match that outline to your assessments."
    profile.study_brief_json = json.dumps(brief, ensure_ascii=False)
    profile.brief_built_at = datetime.utcnow()
    db.session.commit()
    return brief, None


def _study_preference(user_id):
    row = StudyPreference.query.filter_by(user_id=user_id).first()
    if not row:
        row = StudyPreference(user_id=user_id)
        db.session.add(row)
        db.session.commit()
    return row


def _days_off(pref):
    out = set()
    for piece in str(pref.days_off or "").split(","):
        piece = piece.strip()
        if piece.isdigit() and 0 <= int(piece) <= 6:
            out.add(int(piece))
    return out


def _block_occurs_on(block, day):
    """Whether a recurring commitment actually falls on this date.

    Weeks are compared Monday-to-Monday so the anchor does not have to be on
    the same weekday as the block -- a student answering "my next lab is
    Thursday the 17th" for a Thursday lab and one answering with the Monday of
    that week both get the same schedule.

    A biweekly block with no anchor is treated as happening EVERY week, on
    purpose. Losing a study slot costs an hour; scheduling revision over a lab
    the student then misses costs the lab.
    """
    if int(block.weekday or 0) != day.weekday():
        return False
    if (getattr(block, "repeat", "") or "weekly") != "biweekly":
        return True
    anchor = parse_iso_date(getattr(block, "anchor_date", "") or "")
    if not anchor:
        return True
    week_of_day = day - timedelta(days=day.weekday())
    week_of_anchor = anchor - timedelta(days=anchor.weekday())
    return ((week_of_day - week_of_anchor).days // 7) % 2 == 0


def _free_slots(user_id, pref, start, days, from_now=False):
    """Windows of a day with nothing already in them.

    Classes are subtracted with a buffer either side, because a block that
    begins the minute a lecture ends is a block nobody attends.
    """
    blocks = ClassBlock.query.filter_by(user_id=user_id).all()
    by_day = {}
    for block in blocks:
        by_day.setdefault(int(block.weekday or 0), []).append(block)

    off = _days_off(pref)
    buffer_min = max(0, int(pref.buffer_min or 0))
    # A plan built at 3 PM must not offer 9 AM today. The first day's window
    # opens at the next quarter-hour after now, on the student's clock; every
    # later day is whole. Only when the caller is planning from the REAL
    # clock (`from_now`): a fixed date handed in -- a test, the insight page
    # -- is a whole day even when it happens to be today, or a test written
    # around 10 September silently changed meaning on 17 September.
    now_min = 0
    if from_now:
        now = _student_now(user_id)
        if start == now.date():
            now_min = (now.hour * 60 + now.minute + 14) // 15 * 15
    slots = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        if day.weekday() in off:
            continue
        busy = []
        for block in by_day.get(day.weekday(), []):
            # Per date, not per weekday: a biweekly lab is only in the way on
            # the weeks it actually runs.
            if not _block_occurs_on(block, day):
                continue
            busy.append((max(0, int(block.start_min or 0) - buffer_min),
                         min(24 * 60, int(block.end_min or 0) + buffer_min)))
        busy.sort()
        cursor = int(pref.earliest_min or 0)
        if offset == 0:
            cursor = max(cursor, now_min)
        limit = int(pref.latest_min or 24 * 60)
        for begin, finish in busy:
            if finish <= cursor or begin >= limit:
                continue
            if begin > cursor:
                slots.append((day, cursor, min(begin, limit)))
            cursor = max(cursor, finish)
        if cursor < limit:
            slots.append((day, cursor, limit))
    return [(d, a, b) for d, a, b in slots if b - a >= 25]


def _component_weights(user_id):
    """Course code -> {normalised assessment name: weight}."""
    weights = {}
    for row in GradeEntry.query.filter_by(user_id=user_id).all():
        key = re.sub(r"[^a-z0-9]+", " ", str(row.name or "").lower()).strip()
        if key:
            weights.setdefault(row.course_full or "", {})[key] = float(row.weight or 0)
    return weights


def _weight_for(item_title, course, weights):
    """What this piece of work is worth, if the outline said.

    Matched loosely: a deadline called "Assignment 3 - Collections" should find
    the outline's "Assignments" row rather than falling back to a default.
    """
    table = weights.get(course) or {}
    if not table:
        return None
    key = re.sub(r"[^a-z0-9]+", " ", str(item_title or "").lower()).strip()
    if key in table:
        return table[key]
    for name, weight in table.items():
        if name and (name in key or key in name):
            return weight
    # A numbered piece belongs to its group: "Unit tests" worth 30 over three
    # tests is 10 each, which is a better guess than "unknown". The trailing-
    # digit strip missed "Unit 2 Test", where the number is in the middle.
    stem = _assessment_stem(key)
    for name, weight in table.items():
        other = _assessment_stem(name)
        if stem and other and (other == stem or stem in other or other in stem):
            return weight
    return None


def _course_standing(user_id):
    """How each course is actually going, from the marks already entered.

    The point of a plan is to put hours where they are needed, and "needed" is
    not only about weight and deadlines: a course someone is scoring 45% in
    needs more of the week than one they are acing, and Nexora is holding both
    numbers already. Without this, a plan gives the same time to a course you
    are failing and one you have locked up.
    """
    standing = {}
    for row in GradeEntry.query.filter_by(user_id=user_id).all():
        if row.score is None or not row.max_score:
            continue
        # A bonus is optional, so it is not evidence about how a course is
        # going. Counting an unearned one dragged the average down and sent
        # hours to a course the student is acing; worse, it became the `worst`
        # assessment, so the plan told them to go and revise extra credit.
        if _is_bonus_row(row):
            continue
        pct = max(0.0, min(100.0, float(row.score) / float(row.max_score) * 100))
        weight = max(0.0, float(row.weight or 0))
        bucket = standing.setdefault(row.course_full or "", {"points": 0.0, "weight": 0.0, "worst": None})
        if weight > 0:
            bucket["points"] += pct * weight
            bucket["weight"] += weight
        if bucket["worst"] is None or pct < bucket["worst"][1]:
            bucket["worst"] = (row.name or "", pct)

    out = {}
    for course, bucket in standing.items():
        average = (bucket["points"] / bucket["weight"]) if bucket["weight"] else None
        out[course] = {"average": average, "worst": bucket["worst"],
                       "marked_weight": bucket["weight"]}
    return out


def _at_risk_courses(user_id):
    """Courses where a mandatory rule is currently NOT satisfied.

    _compute_official_result is the only place the pass-rule maths lives, so it
    is asked rather than reimplemented. A rule that cannot be evaluated yet is
    not a failure and must not pull time toward the wrong course.
    """
    risky = {}
    for profile in CourseOutlineProfile.query.filter_by(user_id=user_id).all():
        try:
            result, error = _compute_official_result(user_id, profile.course_full)
        except Exception:
            continue
        if error or not result:
            continue
        failing = [r for r in (result.get("pass_rules") or []) if r.get("passed") is False]
        if failing:
            risky[profile.course_full] = failing[0].get("message") or "A pass rule is not satisfied"
    return risky


def _target_pressure(user_id):
    """{course: (multiplier, note)} for courses falling behind a SET target.

    `_at_risk_courses` answers "is this course failing", which is the floor.
    This answers "is this course going to miss what the student said they
    wanted", which is the question a plan is actually for -- a student holding
    a B+ and aiming at an A- is not at risk and is still the course that needs
    the hours.

    Three gates, and none of them is optional:

    - **Only a target the student SET.** `_course_target` falls back to a bare
      pass, and treating that fallback as a goal would make every course with
      a confirmed outline start pulling hours the moment this shipped --
      reshaping a plan nobody asked to reshape. The `grading_scale_configured`
      rule: Nexora's guess must never be presented as the student's answer.
    - **Only while it is still reachable.** If even full marks on what is left
      cannot get there, extra revision cannot buy it, and spending a student's
      evenings on an arithmetically settled target is worse than saying
      nothing. A course that is also FAILING is still caught by
      `_at_risk_courses`, which is the signal that matters then.
    - **Only on a gap that is real.** Needing a couple of points more than the
      current average is ordinary; `_course_standing` already ignores a course
      marked on under 5% of its weight for the same reason, because one 2%
      quiz is not evidence.
    """
    pressure = {}
    for row in CourseTarget.query.filter_by(user_id=user_id).all():
        course = row.course_full
        try:
            result, error = _compute_official_result(user_id, course)
        except Exception:
            continue
        if error or not result or not result.get("target_saved"):
            continue
        needed = result.get("needed_average")
        target = result.get("target")
        ceiling = result.get("max_with_perfect_final")
        if needed is None or target is None:
            continue
        if ceiling is not None and float(ceiling) + 0.05 < float(target):
            continue
        standing = result.get("current_on_completed")
        if standing is None or not result.get("completed_weight"):
            continue
        gap = float(needed) - float(standing)
        label = result.get("target_label") or "%g%%" % float(target)
        if gap >= 15:
            pressure[course] = (1.5, f"you need {needed:.0f}% from here to reach {label}")
        elif gap >= 6:
            pressure[course] = (1.2, f"you need {needed:.0f}% from here to reach {label}")
    return pressure


# What counts as an exam when a student says "midterms and finals only". A
# "test" belongs here: in most courses it is a midterm under another name, and
# leaving it out would drop the very thing they are worried about.
_EXAM_KINDS = {"final", "midterm", "exam", "test"}


def _known_course_codes(user_id):
    """Every course code this student actually has, from any source.

    Not just SyncedCourse: a student who connected only the Brightspace
    calendar feed has deadlines and no course rows, and naming one of those
    courses was being silently discarded as "unknown" -- so "only MATH" left
    the plan unchanged and looked broken.
    """
    codes = {c.course_code.upper() for c in SyncedCourse.query.filter_by(
        user_id=user_id).all() if c.course_code}
    codes |= {t.course_full.upper() for t in Task.query.filter_by(
        user_id=user_id).with_entities(Task.course_full).distinct() if t.course_full}
    codes |= {p.course_full.upper() for p in CourseOutlineProfile.query.filter_by(
        user_id=user_id).with_entities(CourseOutlineProfile.course_full).distinct()
        if p.course_full}
    return {c for c in codes if c and c != "OTHER"}


def _focus_courses_set(pref):
    raw = (getattr(pref, "focus_courses", "") or "").strip()
    return {c.strip().upper() for c in raw.split(",") if c.strip()}


# How many finished items of a kind Nexora needs before it trusts its own
# measurement over the generic estimate. Two is noise; one long night with a
# broken laptop should not redefine what a lab costs.
LEARNED_EFFORT_MIN_SAMPLES = int(os.environ.get("LEARNED_EFFORT_MIN_SAMPLES", "3"))


def _median(values):
    ordered = sorted(values)
    if not ordered:
        return None
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[middle])
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _learned_effort(user_id):
    """How long this student's work actually takes, per course and kind.

    The median rather than the mean, because one abandoned six-hour session
    would drag every future estimate with it. Grouped per ITEM, not per block:
    an assignment is several sessions and what matters is what the assignment
    cost in total.

    Returns {(course, kind): hours}. Only pairs with at least
    LEARNED_EFFORT_MIN_SAMPLES finished items appear -- below that the generic
    estimate is the honest answer, and pretending otherwise is how a planner
    starts confidently telling students the wrong thing.
    """
    rows = StudySession.query.filter_by(user_id=user_id, state="done").all()
    per_item = {}
    for row in rows:
        minutes = int(row.actual_minutes or 0)
        if minutes <= 0:
            continue          # the student did not say; never guess for them
        key = (row.course_full or "OTHER", row.item_kind or "work")
        item = row.task_id or f"{key[0]}|{row.title or ''}"
        per_item.setdefault(key, {}).setdefault(item, 0)
        per_item[key][item] += minutes
    learned = {}
    for key, items in per_item.items():
        totals = list(items.values())
        if len(totals) < LEARNED_EFFORT_MIN_SAMPLES:
            continue
        middle = _median(totals)
        if middle:
            learned[key] = max(0.25, min(12.0, middle / 60.0))
    return learned


def _study_items(user_id, today=None, pref=None):
    """Everything worth spending time on, with a priority and an effort budget.

    `pref` narrows it. Without that, the plan schedules every deadline a
    student has, and the small stuff wins on count: a term of pre-lab quizzes
    and milestones filled the week while the exams that decide the grade got
    nothing until they were close.
    """
    today = today or _student_today(user_id)
    focus = (getattr(pref, "focus", "") or "all") if pref is not None else "all"
    only_courses = _focus_courses_set(pref) if pref is not None else set()
    weights = _component_weights(user_id)
    standing = _course_standing(user_id)
    at_risk = _at_risk_courses(user_id)
    # Falling short of a target the student SET. Computed once for the
    # plan, not per item: _compute_official_result runs two queries per
    # course and a plan walks every deadline.
    behind = _target_pressure(user_id)
    learned = _learned_effort(user_id)
    briefs = {}
    horizon = today + timedelta(days=STUDY_HORIZON_DAYS + 21)
    items = []
    for card in sort_cards(build_grouped_cards(load_tasks())):
        due = parse_iso_date(card.get("main_due_raw") or "")
        if not due or due > horizon:
            continue
        title = card.get("title") or "Coursework"
        course = card.get("course_full") or "OTHER"
        # Tested on the RAW kind, before the narrowing below. `reminder` is not
        # in _BASE_EFFORT, so it would be thrown away here and _item_kind would
        # guess from the words instead -- "Email prof about the assignment"
        # came back an assignment and was given three hours of revision.
        if (card.get("kind") or "") == REMINDER_KIND:
            continue
        kind = card.get("kind") if card.get("kind") in _BASE_EFFORT else None
        kind = kind or _item_kind(title)
        if kind == "event":
            continue
        if focus == "exams" and kind not in _EXAM_KINDS:
            continue
        if only_courses and course.upper() not in only_courses:
            continue
        weight = _weight_for(title, course, weights)
        hours = _BASE_EFFORT.get(kind, 2.0)
        measured = learned.get((course, kind))
        if measured:
            # What this student's own finished work of this kind actually cost.
            # Beats both the generic estimate and the weight-scaled one: a
            # student who needs 3h15m for a SYSC lab needs 3h15m for the next.
            hours = measured
        elif weight:
            # Weight is the honest signal when the outline gave one: a 30%
            # midterm earns three times the hours of a 10% one.
            hours = max(1.0, min(12.0, hours * (float(weight) / 12.0) ** 0.7))
        days_left = (due - today).days
        # Value per remaining day. Something worth 25% due in two days beats
        # something worth 25% due in three weeks, which is the whole point.
        urgency = 1.0 / max(0.75, days_left + 0.75)
        priority = (float(weight) if weight else 6.0) * urgency
        if days_left < 0:
            priority *= 2.5          # overdue work is the first thing to clear

        # Where the student actually stands in this course. Capped both ways:
        # a weak course earns more of the week, not the whole of it.
        note = ""
        course_standing = standing.get(course) or {}
        average = course_standing.get("average")
        if average is not None and course_standing.get("marked_weight", 0) >= 5:
            if average < 50:
                priority *= 1.6
                note = f"you are at {average:.0f}% in this course"
            elif average < 65:
                priority *= 1.25
                note = f"you are at {average:.0f}% in this course"
            elif average >= 85:
                priority *= 0.8
                note = f"you are at {average:.0f}% here already"
        # Checked BEFORE at_risk so a failing rule still has the last word on
        # the note: missing an A- is a disappointment, failing is the course.
        if course in behind:
            multiplier, behind_note = behind[course]
            priority *= multiplier
            note = behind_note
        if course in at_risk:
            # A mandatory rule that is currently failing outranks arithmetic.
            priority *= 1.9
            note = at_risk[course]
            if len(note) > 90:
                note = note[:87] + "..."
        extra_hours = 0.0
        if average is not None and average < 55 and hours:
            extra_hours = hours * 0.4
        elif course in behind and hours and behind[course][0] >= 1.5:
            # Short of the target they named, and it is still winnable.
            extra_hours = hours * 0.25
        hours += extra_hours

        # What the outline says this particular assessment covers, if the
        # student has had Nexora read it.
        if course not in briefs:
            briefs[course] = _course_study_brief(user_id, course)
        entry = _match_assessment(title, briefs[course])

        items.append({
            "brief": entry or None,
            "task_id": card.get("task_ids", [""])[0] if card.get("task_ids") else "",
            "title": title, "course": course, "kind": kind, "due": due,
            "days_left": days_left, "weight": weight,
            "minutes_needed": int(round(hours * 60)),
            "priority": priority,
            "standing_note": note,
            "worst": (course_standing.get("worst") or (None, None))[0] or "",
        })
    items.sort(key=lambda x: -x["priority"])
    return items


# Revision has a shape, and it is not "study for two hours" six times over.
# Each rung is (days before the exam this stage starts, what the stage is for).
# Read from the widest gap down, so the first rung a day qualifies for wins.
_EXAM_LADDER = [
    (11, "read back through the material and rebuild your notes"),
    (8, "work the topics you are weakest on, not the ones you enjoy"),
    (5, "problem sets end to end, timed, no notes"),
    (3, "a past paper under exam conditions"),
    (2, "repair whatever the past paper exposed"),
    (0, "light review only — sleep is worth more than another hour now"),
]


def _exam_stage(days_left):
    """Which rung of the revision ladder a day sits on.

    A student asked for exactly this and it is also simply how revision works:
    reading, then weak topics, then problems, then a past paper, then repair,
    then leave it alone. Deterministic on the gap to the exam, so the same day
    always gets the same stage and the plan can explain itself.
    """
    for threshold, purpose in _EXAM_LADDER:
        if days_left >= threshold:
            return purpose
    return _EXAM_LADDER[-1][1]


def _focus_for(item, day=None):
    """What to do in this block.

    The outline's own topics when Nexora has read them, and the generic verb
    for the kind of assessment otherwise. Naming the topics is most of what
    makes a block something a person can start rather than dread.
    """
    brief = item.get("brief") or {}
    how = str(brief.get("how") or "").strip()
    topics = [t for t in (brief.get("topics") or []) if t]
    # For an exam, WHAT to study comes from the outline and HOW depends on how
    # close it is. Four sessions all saying "revise" is the advice that makes
    # plans useless.
    if day is not None and item.get("kind") in _EXAM_KINDS and item.get("due"):
        # Three different things, and a block needs all of them: the topics are
        # WHAT, the outline's own pointer is WHERE, and the ladder rung is HOW.
        # Dropping the outline's "module 4-6" for the rung lost the only part
        # that tells a student which pages to open.
        stage = _exam_stage((item["due"] - day).days)
        head = ", ".join(topics[:3])
        if head and how:
            return f"{head} ({how}) — {stage}"[:500]
        if head:
            return f"{head} — {stage}"[:500]
        if how:
            return f"{how} — {stage}"[:500]
        return stage[:500]
    if topics:
        listed = ", ".join(topics[:3])
        return (f"{listed} — {how}" if how else
                f"{listed} — {_FOCUS.get(item['kind'], _FOCUS['work'])}")[:500]
    if how:
        return how[:500]
    return _FOCUS.get(item["kind"], _FOCUS["work"])


def _reason_for(item, today):
    bits = []
    if item.get("standing_note"):
        # The most useful half of "why now" is usually where they stand, not
        # the weight -- so it goes first.
        bits.append(item["standing_note"])
    if item["weight"]:
        bits.append(f"worth {item['weight']:g}% of the course")
    if item["days_left"] < 0:
        bits.append(f"overdue by {abs(item['days_left'])} day{'' if abs(item['days_left']) == 1 else 's'}")
    elif item["days_left"] == 0:
        bits.append("due today")
    else:
        bits.append(f"due in {item['days_left']} day{'' if item['days_left'] == 1 else 's'}")
    return "; ".join(bits)[:255]


def _build_plan(user_id, today=None, days=None):
    """Fill the free time with the work that matters most, soonest.

    Deliberately simple and greedy. A cleverer optimiser would produce a plan
    nobody could argue with -- and nobody could follow, because they could not
    see why any block was where it was.
    """
    from_now = today is None
    today = today or _student_today(user_id)
    days = days or STUDY_HORIZON_DAYS
    pref = _study_preference(user_id)
    slots = _free_slots(user_id, pref, today, days, from_now=from_now)
    items = _study_items(user_id, today, pref)
    if not items or not slots:
        return []

    session_len = max(20, int(pref.session_min or 50))
    break_len = max(0, int(pref.break_min or 0))
    daily_cap = max(session_len, int(pref.max_daily_min or 240))
    remaining = {id(i): i["minutes_needed"] for i in items}
    # Revision has to be SPREAD, not spent. The greedy loop poured a midterm's
    # whole five hours into the first two free days, so the plan finished
    # revising eleven days early and never reached the past-paper stage --
    # _EXAM_LADDER existed and could not be climbed. Cap an exam at roughly its
    # fair share of the days it may be revised over.
    exam_daily_cap = {}
    # Which days-before-the-exam an exam may be revised on. Capping the daily
    # minutes alone was not enough: a five-hour midterm still finished in six
    # consecutive days and stopped eleven days out, so the problem-set and
    # past-paper rungs were never reached. Spacing the same six sessions across
    # the window is both what a student asked for and how revision works.
    exam_gaps = {}
    for item in items:
        if item["kind"] not in _EXAM_KINDS or not item.get("due"):
            continue
        window = max(1, min(EXAM_REVISION_WINDOW, (item["due"] - today).days))
        exam_daily_cap[id(item)] = max(session_len, int(item["minutes_needed"] / window))
        needed = max(1, -(-item["minutes_needed"] // max(1, session_len)))
        if needed >= window:
            gaps = set(range(1, window + 1))
        else:
            step = window / float(needed)
            gaps = {max(1, int(round(1 + index * step))) for index in range(needed)}
        # The last two days are always open, so the final light-review rung
        # cannot be lost to a day with no free time earlier in the week.
        exam_gaps[id(item)] = gaps | {1, 2}
    spent_per_item_day = {}
    # Work that is already late still has to fit somewhere. Without this the
    # "never schedule past the deadline" rule silently excluded exactly the
    # work the student is most behind on -- every day is past its deadline.
    OVERDUE_GRACE = 3
    latest_day = {id(i): (i["due"] if i["due"] >= today else today + timedelta(days=OVERDUE_GRACE))
                  for i in items}
    spent_on_day = {}
    plan = []
    last_item, run = None, 0

    for day, begin, end in slots:
        cursor = begin
        while cursor + session_len <= end:
            used = spent_on_day.get(day, 0)
            if used + session_len > daily_cap:
                break

            choices = []
            for item in items:
                if remaining[id(item)] <= 0:
                    continue
                # Never after the deadline, and revision for a distant exam
                # does not start now just because there is a gap in the week.
                if day > latest_day[id(item)]:
                    continue
                if item["kind"] in _EXAM_KINDS and item.get("due") and \
                        (item["due"] - day).days > EXAM_REVISION_WINDOW:
                    continue
                cap = exam_daily_cap.get(id(item))
                if cap is not None and spent_per_item_day.get((day, id(item)), 0) >= cap:
                    # Its share of today is used. Something else takes this slot
                    # and this exam gets a later day -- which is what turns six
                    # blocks of "revise" into a sequence of stages.
                    continue
                gaps = exam_gaps.get(id(item))
                if gaps is not None and (item["due"] - day).days not in gaps:
                    continue
                score = item["priority"]
                if item is last_item and run >= MAX_CONSECUTIVE_SAME:
                    # Interleaving beats blocking for retention, and stops one
                    # course eating a whole evening.
                    score *= 0.35
                # Bring work forward when its deadline is inside the plan.
                if (latest_day[id(item)] - day).days <= 1:
                    score *= 1.6
                choices.append((score, item))
            if not choices:
                break
            choices.sort(key=lambda x: -x[0])
            item = choices[0][1]

            length = min(session_len, remaining[id(item)])
            if length < 20:
                length = min(session_len, max(20, remaining[id(item)]))
            cap = exam_daily_cap.get(id(item))
            if cap is not None:
                room = cap - spent_per_item_day.get((day, id(item)), 0)
                length = min(length, max(20, room))
            plan.append({
                "on_date": day.isoformat(), "start_min": cursor,
                "end_min": cursor + length, "course_full": item["course"],
                "title": item["title"], "item_kind": item["kind"],
                "task_id": item["task_id"] or "",
                "focus": _focus_for(item, day),
                "reason": _reason_for(item, today),
            })
            remaining[id(item)] -= length
            spent_on_day[day] = used + length
            key = (day, id(item))
            spent_per_item_day[key] = spent_per_item_day.get(key, 0) + length
            run = run + 1 if item is last_item else 1
            last_item = item
            cursor += length + break_len
    return plan


def _close_off_yesterday(user_id, today=None):
    """Retire plan blocks whose day has gone by without them being touched.

    They used to stay `planned` for ever: `_save_plan` only replaces sessions
    from today forward, so last week's untouched blocks accumulated as ghosts
    that no rebuild could clear and no count could trust.

    Returns what was missed, so the page can say what it is doing about it.
    Deliberately not framed as a failing: the work still has a deadline, and
    the only useful response is to put it back in the week that is left.
    """
    today = (today or _student_today(user_id)).isoformat()
    rows = StudySession.query.filter_by(user_id=user_id, state="planned").filter(
        StudySession.on_date < today).all()
    if not rows:
        return {"count": 0, "minutes": 0, "courses": [], "dates": []}
    minutes = 0
    courses, dates = set(), set()
    for row in rows:
        row.state = "missed"
        minutes += max(0, int(row.end_min or 0) - int(row.start_min or 0))
        if row.course_full:
            courses.add(row.course_full)
        if row.on_date:
            dates.add(row.on_date)
    db.session.commit()
    return {"count": len(rows), "minutes": minutes,
            "courses": sorted(courses), "dates": sorted(dates)}


def _catch_up_message(missed, rebuilt):
    """What changed, in one sentence, with no scolding in it.

    Every planner fails the same way: the moment a student misses Tuesday the
    plan is wrong, stays wrong, and quietly becomes something they avoid
    opening. Saying plainly what moved is what makes it survivable.
    """
    if not missed.get("count"):
        return ""
    hours, mins = divmod(max(0, int(missed["minutes"])), 60)
    spent = f"{hours}h{mins:02d}" if hours else f"{mins} min"
    where = ", ".join(missed.get("courses") or [])
    tail = (f" It is back in your plan{f' across {rebuilt} blocks' if rebuilt else ''}, "
            "ahead of the lighter work.") if rebuilt else \
        " There was no free time left to move it into, so shorten something or free up a day."
    return (f"{spent} of planned study did not happen"
            + (f" ({where})" if where else "") + "." + tail)


def _save_plan(user_id, plan):
    """Replace the plan from today forward, keeping what is already done.

    A regenerate must not quietly erase the evidence that someone did the work,
    and must not touch a week they have already lived through.
    """
    today = _student_today(user_id).isoformat()
    stale = StudySession.query.filter_by(user_id=user_id).filter(
        StudySession.on_date >= today, StudySession.state == "planned").all()
    for row in stale:
        db.session.delete(row)
    db.session.flush()
    kept = {(r.on_date, r.start_min) for r in
            StudySession.query.filter_by(user_id=user_id).filter(
                StudySession.on_date >= today).all()}
    made = 0
    for entry in plan:
        if (entry["on_date"], entry["start_min"]) in kept:
            continue      # that slot already holds a session they acted on
        db.session.add(StudySession(id=uuid4().hex, user_id=user_id, **entry))
        made += 1
    db.session.commit()
    return made


def _session_links(rows):
    """task_id -> LMS link, for a batch of plan blocks in one query.

    A lookup per block would be N+1 against a week that is routinely twenty
    sessions long.
    """
    ids = {r.task_id for r in rows if r.task_id}
    if not ids:
        return {}
    found = Task.query.filter(Task.id.in_(list(ids)[:400])).all()
    return {t.id: content_href(t.source_link or "") for t in found if t.source_link}


def _sessions_json(rows):
    """A list of plan blocks, resolving every link in one query rather than
    one per block."""
    links = _session_links(rows)
    return [_session_json(r, links) for r in rows]


def _session_json(row, links=None):
    # A single-row response resolves its own link; the list endpoints pass a
    # batch so they do not query once per block.
    if links is None:
        links = _session_links([row])
    return {
        "id": row.id, "date": row.on_date, "start": row.start_min, "end": row.end_min,
        "start_label": f"{row.start_min // 60:02d}:{row.start_min % 60:02d}",
        "end_label": f"{row.end_min // 60:02d}:{row.end_min % 60:02d}",
        "minutes": max(0, row.end_min - row.start_min),
        "course": row.course_full, "title": row.title, "focus": row.focus,
        "reason": row.reason, "kind": row.item_kind, "state": row.state,
        "task_id": row.task_id or "",
        # Where the work itself lives, so a plan block is one click from the
        # assignment rather than a reminder to go and find it.
        "link": links.get(row.task_id or "", ""),
        "actual_minutes": int(row.actual_minutes or 0),
    }


_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_WEEKDAY_INDEX = {name: i for i, name in enumerate(_WEEKDAYS)}
_WEEKDAY_INDEX.update({name[:3]: i for i, name in enumerate(_WEEKDAYS)})
_WEEKDAY_INDEX.update({"tues": 1, "thur": 3, "thurs": 3, "r": 3, "m": 0, "t": 1, "w": 2, "f": 4})

CLASS_KINDS = {"lecture", "lab", "tutorial", "seminar", "work", "commute", "other"}


def _parse_clock(value):
    """Minutes from midnight, from anything a timetable writes a time as.

    Accepts a real number as minutes-from-midnight, because that is what
    `/api/timetable/analyze` emits and the confirm step posts straight back.
    It did not, so every class read out of an uploaded timetable was rejected
    on save -- and the page still said "Saved. Building your plan...". The
    upload path had never once worked end to end; only "Add a class by hand"
    did, because an <input type=time> sends "09:00".

    A numeric STRING stays rejected on purpose: "540" could be 540 minutes or
    5:40, and guessing wrong moves a class by hours.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        minutes = int(value)
        return minutes if 0 <= minutes <= 24 * 60 - 1 else None
    # `str(value or "")` turned 0 into "" -- midnight is a real time.
    raw = ("" if value is None else str(value)).strip().lower().replace(".", ":")
    if not raw:
        return None
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(a|p)?m?", raw)
    if not match:
        match = re.fullmatch(r"(\d{1,2}):(\d{2})", raw)
        if not match:
            return None
        hour, minute, meridiem = int(match.group(1)), int(match.group(2)), None
    else:
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        meridiem = match.group(3)
    if meridiem == "p" and hour < 12:
        hour += 12
    if meridiem == "a" and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def _parse_weekday(value):
    """0-6 from a name or a number. Monday is 0, and 0 is falsy.

    `str(value or "")` turned Monday into an empty string, so every Monday
    class posted as a number was refused with "Choose a day of the week."
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        index = int(value)
        return index if 0 <= index <= 6 else None
    raw = ("" if value is None else str(value)).strip().lower()
    if raw.isdigit() and 0 <= int(raw) <= 6:
        return int(raw)
    return _WEEKDAY_INDEX.get(raw[:9]) if raw[:9] in _WEEKDAY_INDEX else _WEEKDAY_INDEX.get(raw[:3])


def _block_json(row):
    return {
        "id": row.id, "course": row.course_full or "", "label": row.label or "",
        "weekday": int(row.weekday or 0), "start": int(row.start_min or 0),
        "end": int(row.end_min or 0),
        "start_label": f"{int(row.start_min or 0) // 60:02d}:{int(row.start_min or 0) % 60:02d}",
        "end_label": f"{int(row.end_min or 0) // 60:02d}:{int(row.end_min or 0) % 60:02d}",
        "location": row.location or "", "kind": row.kind or "lecture",
        "repeat": getattr(row, "repeat", "") or "weekly",
        "anchor_date": getattr(row, "anchor_date", "") or "",
        "source": row.source or "manual",
    }


def _block_fields(data, partial=False):
    fields = {}
    if not partial or "label" in data:
        label = str(data.get("label") or "").strip()
        if not label:
            return None, "Give the class a name."
        fields["label"] = label[:200]
    if not partial or "weekday" in data:
        weekday = _parse_weekday(data.get("weekday"))
        if weekday is None:
            return None, "Choose a day of the week."
        fields["weekday"] = weekday
    if not partial or "start" in data:
        start = _parse_clock(data.get("start"))
        if start is None:
            return None, "That start time could not be read. Use something like 11:35."
        fields["start_min"] = start
    if not partial or "end" in data:
        end = _parse_clock(data.get("end"))
        if end is None:
            return None, "That end time could not be read. Use something like 12:55."
        fields["end_min"] = end
    if "course" in data:
        fields["course_full"] = _normalize_course_code(str(data.get("course") or "")) or ""
    if "location" in data:
        fields["location"] = str(data.get("location") or "").strip()[:255]
    if "kind" in data:
        kind = str(data.get("kind") or "lecture").strip().lower()
        fields["kind"] = kind if kind in CLASS_KINDS else "other"
    if "repeat" in data:
        repeat = str(data.get("repeat") or "weekly").strip().lower()
        fields["repeat"] = "biweekly" if repeat in {"biweekly", "fortnightly",
                                                    "alternate", "every_other_week"} else "weekly"
    if "anchor_date" in data or "anchor" in data:
        raw = str(data.get("anchor_date") or data.get("anchor") or "").strip()[:10]
        fields["anchor_date"] = raw if parse_iso_date(raw) else ""

    start = fields.get("start_min")
    end = fields.get("end_min")
    if start is not None and end is not None and end <= start:
        return None, "The class has to end after it starts."
    return fields, None


def _plan_runway(user_id, sessions, today, colours):
    """What the student is actually working toward, and how far along they are.

    The plan rendered as a flat list of blocks -- "SYSC2004, 50 min" over and
    over -- which says what to do in the next hour and nothing about why, or
    what it is building to, or whether it is enough. The owner's words were
    "doesn't make a proper study plan, just a list of what to do for 50 mins
    for each thing".

    This is the missing half: for each deadline the plan is feeding, the hours
    already done, the hours still booked, and how long there is. Built from the
    sessions themselves rather than from a second pass over the deadlines,
    because the sessions ARE the plan -- anything else could disagree with what
    is on the page directly underneath it.

    `done` counts `actual_minutes`, the minutes the clock really recorded, on
    the same rule `_learned_effort` follows: a block marked done with no
    duration is not evidence of anything.
    """
    items = {}
    rows = StudySession.query.filter_by(user_id=user_id).filter(
        StudySession.on_date >= (today - timedelta(days=28)).isoformat()).all()
    for row in rows:
        key = (row.course_full or "OTHER", (row.title or "").strip())
        if not key[1]:
            continue
        it = items.setdefault(key, {
            "course": key[0], "title": key[1], "kind": row.item_kind or "",
            "planned": 0, "done": 0, "blocks": 0, "done_blocks": 0,
        })
        minutes = max(0, (row.end_min or 0) - (row.start_min or 0))
        if row.state == "done":
            it["done"] += int(row.actual_minutes or 0)
            it["done_blocks"] += 1
        elif row.state == "planned" and row.on_date >= today.isoformat():
            it["planned"] += minutes
            it["blocks"] += 1

    # When is each of these actually due? The deadline lives on Task, and the
    # plan's own title is what links them.
    due_by_title = {}
    for task in Task.query.filter_by(user_id=user_id, completed=False).all():
        stem = (task.title or "").strip()
        if stem:
            due_by_title.setdefault(((task.course_full or "OTHER"), stem), task.due_raw or "")

    out = []
    for key, it in items.items():
        if it["planned"] <= 0 and it["done"] <= 0:
            continue
        due = due_by_title.get(key, "")
        days = days_until(due) if due else None
        # _major_assessment_label is the ONLY authority, and deliberately has
        # no `or kind in _EXAM_KINDS` fallback beside it. The planner files a
        # revision block under an exam kind -- that is what it is revision FOR
        # -- so an `or` on the kind put an EXAM tag on "Midterm review session"
        # and on "Weekly Quiz 4", re-flagging the exact titles _NOT_AN_EXAM
        # exists to exclude. Caught in the browser one screenshot after this
        # strip first rendered.
        label = _major_assessment_label(it["kind"], it["title"])
        if days is not None and days < -1:
            continue
        total = it["planned"] + it["done"]
        out.append({**it,
                    "major": bool(label),
                    "label": label,
                    "days_left": days,
                    "due": due,
                    "colour": colours.get(it["course"], 0),
                    "total": total,
                    "pct": int(round(100 * it["done"] / total)) if total else 0})
    # Soonest first, and an exam ahead of ordinary work due the same day --
    # which is the order the hours should be read in.
    out.sort(key=lambda x: (x["days_left"] if x["days_left"] is not None else 999,
                            0 if x["major"] else 1, -x["total"]))
    return out[:6]


@app.route("/study-plan")
@login_required
def study_plan_page():
    user_id = current_user.id
    pref = _study_preference(user_id)
    blocks = ClassBlock.query.filter_by(user_id=user_id).order_by(
        ClassBlock.weekday.asc(), ClassBlock.start_min.asc()).all()
    today = _student_today(user_id)
    sessions = StudySession.query.filter_by(user_id=user_id).filter(
        StudySession.on_date >= today.isoformat()).order_by(
        StudySession.on_date.asc(), StudySession.start_min.asc()).all()

    courses = sorted({c.course_code for c in SyncedCourse.query.filter_by(user_id=user_id).all()
                      if c.course_code and not bool(getattr(c, "is_hidden", False))})
    # ONE colour map, built once and handed to everything on this page and to
    # the runway. Computing it twice from two different inputs is how two parts
    # of the same screen end up painting one course two colours.
    colours = _student_course_colours(
        user_id,
        extra=list(courses)
        + [s.course_full for s in sessions if s.course_full]
        + [b.course_full for b in blocks if getattr(b, "course_full", None)])
    return render_template(
        "study_plan.html",
        # With no timetable saved, uploading one is the only thing worth doing
        # on this page -- and it was the second card, under an empty plan. The
        # student who asked "where is the study plan option where I add my
        # timetable" was looking straight at it.
        has_timetable=bool(blocks),
        blocks=[_block_json(b) for b in blocks],
        sessions=_sessions_json(sessions),
        preferences={
            "earliest_min": pref.earliest_min, "latest_min": pref.latest_min,
            "session_min": pref.session_min, "break_min": pref.break_min,
            "max_daily_min": pref.max_daily_min, "buffer_min": pref.buffer_min,
            "days_off": [int(d) for d in str(pref.days_off or "").split(",") if d.strip().isdigit()],
            "focus": pref.focus or "all",
            "focus_courses": sorted(_focus_courses_set(pref)),
        },
        courses=courses,
        weekdays=["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
        today_iso=today.isoformat(),
        # The same rule the calendar follows. Two screens painting a course
        # differently is the same class of bug as two disagreeing about a
        # grade, and this page sits one rail item away from that one.
        course_colours=colours,
        runway=_plan_runway(user_id, sessions, today, colours),
    )


@app.route("/api/timetable", methods=["GET", "POST"])
@login_required
def timetable_api():
    if request.method == "GET":
        rows = ClassBlock.query.filter_by(user_id=current_user.id).order_by(
            ClassBlock.weekday.asc(), ClassBlock.start_min.asc()).all()
        return jsonify({"blocks": [_block_json(r) for r in rows]})

    data = request.get_json(silent=True) or {}
    # A confirmed extraction posts the whole week at once; the editor posts one.
    if isinstance(data.get("blocks"), list):
        if data.get("replace"):
            ClassBlock.query.filter_by(user_id=current_user.id).delete(synchronize_session=False)
        made, skipped = 0, 0
        for entry in data["blocks"][:80]:
            fields, error = _block_fields(entry if isinstance(entry, dict) else {})
            if error:
                skipped += 1
                continue
            fields.setdefault("course_full", "")
            db.session.add(ClassBlock(id=uuid4().hex, user_id=current_user.id,
                                      source="import", **fields))
            made += 1
        db.session.commit()
        rows = ClassBlock.query.filter_by(user_id=current_user.id).order_by(
            ClassBlock.weekday.asc(), ClassBlock.start_min.asc()).all()
        if not made and skipped:
            # Reporting ok:true here is what hid the round-trip bug: the page
            # said "Saved. Building your plan..." over an empty week for as
            # long as this feature has existed. A save that saved nothing is a
            # failure and has to read as one.
            return jsonify({"error": f"None of those {skipped} classes could be saved. "
                                     "Check the days and times, or add them by hand.",
                            "skipped": skipped,
                            "blocks": [_block_json(r) for r in rows]}), 422
        return jsonify({"ok": True, "added": made, "skipped": skipped,
                        "blocks": [_block_json(r) for r in rows]})

    fields, error = _block_fields(data)
    if error:
        return jsonify({"error": error}), 400
    fields.setdefault("course_full", "")
    row = ClassBlock(id=uuid4().hex, user_id=current_user.id, source="manual", **fields)
    db.session.add(row)
    db.session.commit()
    return jsonify({"ok": True, "block": _block_json(row)}), 201


@app.route("/api/timetable/<block_id>", methods=["POST", "DELETE"])
@login_required
def timetable_block(block_id):
    row = ClassBlock.query.filter_by(user_id=current_user.id, id=block_id).first()
    if not row:
        return jsonify({"error": "That class is no longer there."}), 404
    if request.method == "DELETE":
        db.session.delete(row)
        db.session.commit()
        return jsonify({"ok": True})
    fields, error = _block_fields(request.get_json(silent=True) or {}, partial=True)
    if error:
        return jsonify({"error": error}), 400
    for key, value in fields.items():
        setattr(row, key, value)
    if int(row.end_min or 0) <= int(row.start_min or 0):
        return jsonify({"error": "The class has to end after it starts."}), 400
    db.session.commit()
    return jsonify({"ok": True, "block": _block_json(row)})


@app.route("/api/timetable/analyze", methods=["POST"])
@ai_limit
@login_required
@requires_active
def timetable_analyze():
    """Read a timetable screenshot or PDF into proposed class blocks.

    Proposed, not saved. A misread class time silently poisons every study
    block for the rest of term, so the student confirms the week first.
    """
    uploads = [u for u in (request.files.getlist("files") or []) if u and u.filename]
    text = ""
    if uploads:
        if len(uploads) > 5:
            return jsonify({"error": "Upload at most 5 pages at once."}), 400
        try:
            parts = []
            for index, upload in enumerate(uploads, 1):
                name, extracted, _hash, _size = _extract_uploaded_course_file(upload)
                extracted = _sanitize_extracted_text(extracted)
                if not extracted:
                    raise ValueError(f"Nexora could not read any text from {name}.")
                parts.append(f"\n===== PAGE {index}: {name} =====\n{extracted}")
            text = "\n".join(parts)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 422
        except Exception:
            app.logger.exception("Timetable extraction failed")
            return jsonify({"error": "Nexora could not read that timetable file."}), 422
    else:
        text = _sanitize_extracted_text(str((request.get_json(silent=True) or {}).get("text") or ""))

    if len(text.strip()) < 15:
        return jsonify({"error": "That timetable looks empty. Upload a clearer screenshot, or add your classes by hand."}), 400

    schema = {"blocks": [{"label": "BIOL 1103 Lecture", "course": "BIOL1103",
                          "weekday": "monday", "start": "11:35", "end": "12:55",
                          "location": "Southam Hall", "kind": "lecture",
                          "repeat": "weekly"}]}
    rules = (
        "Read this university timetable and return every recurring class.\n"
        "1. One entry per day a class meets. A class listed as Monday & Wednesday is TWO entries.\n"
        "2. weekday is the full day name in English. start and end are 24-hour HH:MM.\n"
        "3. A range like 11:35-12:55 gives start 11:35 and end 12:55. Times before 8:00 in a "
        "university timetable are almost always afternoons -- 4:35 means 16:35.\n"
        "4. course is the course code with no space, e.g. BIOL1103, or \"\" if there is none.\n"
        "5. kind is one of lecture, lab, tutorial, seminar, other.\n"
        "6. Never invent a class, a time or a room. Omit anything you cannot read.\n"
        "7. Return only classes and other recurring commitments, never one-off events, "
        "deadlines or holidays.\n"
        # Biweekly labs are common and the timetable usually says so in a word.
        # The planner blocks the wrong weeks without this, either stealing study
        # time or scheduling over the lab.
        "8. repeat is \"biweekly\" when the timetable says a class runs every other week, "
        "on alternating, odd or even weeks, fortnightly, or in a repeating A/B week "
        "pattern. Otherwise repeat is \"weekly\". Do not guess which specific weeks it "
        "falls on -- the student confirms that afterwards."
    )
    try:
        parsed = _gemini_json(
            "You read university timetables into strict JSON. Output only JSON.",
            f"Return strict JSON matching this schema:\n{json.dumps(schema, indent=2)}\n\n"
            f"{rules}\n\nTIMETABLE:\n{text[:40000]}",
            max_tokens=3000)
    except Exception as exc:
        app.logger.warning("Timetable analysis failed: %s", exc)
        message = ("Nexora's AI has hit its usage limit for now, so it could not read this "
                   "timetable. Add your classes by hand below, or try again later."
                   if _looks_like_quota_error(exc) else
                   "Nexora could not read that timetable. Add your classes by hand below.")
        return jsonify({"error": message, "retryable": True}), 503

    proposed, dropped = [], 0
    for entry in (parsed.get("blocks") if isinstance(parsed, dict) else None) or []:
        fields, error = _block_fields(entry if isinstance(entry, dict) else {})
        if error:
            dropped += 1
            continue
        proposed.append({
            "label": fields["label"], "course": fields.get("course_full", ""),
            "weekday": fields["weekday"], "start": fields["start_min"],
            "end": fields["end_min"], "location": fields.get("location", ""),
            "kind": fields.get("kind", "lecture"),
            # Carried through the confirm step, or a biweekly lab the model
            # correctly spotted silently becomes a weekly one on save.
            "repeat": fields.get("repeat", "weekly"),
            "anchor_date": fields.get("anchor_date", ""),
            "start_label": f"{fields['start_min'] // 60:02d}:{fields['start_min'] % 60:02d}",
            "end_label": f"{fields['end_min'] // 60:02d}:{fields['end_min'] % 60:02d}",
        })
    proposed.sort(key=lambda b: (b["weekday"], b["start"]))
    if not proposed:
        return jsonify({"error": "Nexora could not find any classes in that file. Add them by hand below."}), 422
    return jsonify({"ok": True, "blocks": proposed, "dropped": dropped,
                    "notice": "Check every day and time before you save these. A wrong class "
                              "time quietly moves every study block for the rest of term."})


@app.route("/api/study-preferences", methods=["GET", "POST"])
@login_required
def study_preferences_api():
    pref = _study_preference(current_user.id)
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        numbers = {
            "earliest_min": (0, 23 * 60), "latest_min": (60, 24 * 60),
            "session_min": (20, 180), "break_min": (0, 60),
            "max_daily_min": (30, 12 * 60), "buffer_min": (0, 120),
        }
        for key, (low, high) in numbers.items():
            if key in data:
                try:
                    setattr(pref, key, max(low, min(high, int(float(data[key])))))
                except (TypeError, ValueError):
                    return jsonify({"error": f"{key.replace('_', ' ')} needs to be a number."}), 400
        if pref.latest_min - pref.earliest_min < pref.session_min:
            return jsonify({"error": "That leaves no room for a session. Widen the hours or shorten the session."}), 400
        if "days_off" in data:
            days = data["days_off"] if isinstance(data["days_off"], list) else str(data["days_off"]).split(",")
            clean = sorted({int(d) for d in days if str(d).strip().isdigit() and 0 <= int(d) <= 6})
            if len(clean) >= 7:
                return jsonify({"error": "Keep at least one day available to study."}), 400
            pref.days_off = ",".join(str(d) for d in clean)
        if "focus" in data:
            pref.focus = "exams" if str(data.get("focus") or "").lower() == "exams" else "all"
        if "focus_courses" in data:
            wanted = data.get("focus_courses") or []
            if isinstance(wanted, str):
                wanted = [c for c in wanted.split(",")]
            known = _known_course_codes(current_user.id)
            # Only real courses: an unknown code would silently empty the plan.
            keep = [str(c).strip().upper() for c in wanted if str(c).strip().upper() in known]
            pref.focus_courses = ",".join(sorted(set(keep)))[:400]
        db.session.commit()
    return jsonify({"ok": True, "preferences": {
        "earliest_min": pref.earliest_min, "latest_min": pref.latest_min,
        "session_min": pref.session_min, "break_min": pref.break_min,
        "max_daily_min": pref.max_daily_min, "buffer_min": pref.buffer_min,
        "days_off": [int(d) for d in str(pref.days_off or "").split(",") if d.strip().isdigit()],
        "focus": pref.focus or "all",
        "focus_courses": sorted(_focus_courses_set(pref)),
    }})


@app.route("/api/study-plan", methods=["GET"])
@login_required
def study_plan_api():
    today = _student_today(current_user)
    rows = StudySession.query.filter_by(user_id=current_user.id).filter(
        StudySession.on_date >= today.isoformat()).order_by(
        StudySession.on_date.asc(), StudySession.start_min.asc()).all()
    return jsonify({
        "ok": True,
        "sessions": _sessions_json(rows),
        "has_timetable": ClassBlock.query.filter_by(user_id=current_user.id).count() > 0,
    })


@app.route("/api/study-plan/brief", methods=["POST"])
@ai_limit
@login_required
@requires_active
def study_plan_brief():
    """Read every analysed outline for what each assessment actually covers.

    Separate from generating a plan on purpose: this is the only part that
    costs a Gemini call, and the answer does not change between rebuilds. One
    call per course, cached on the outline profile.
    """
    profiles = CourseOutlineProfile.query.filter_by(user_id=current_user.id).all()
    if not profiles:
        return jsonify({"error": "Analyse a course outline first — that is where the topics come from."}), 400
    wanted = _normalize_course_code(str((request.get_json(silent=True) or {}).get("course") or ""))
    if wanted:
        profiles = [p for p in profiles if p.course_full == wanted] or profiles

    done, failed, last_error = [], [], ""
    for profile in profiles[:12]:
        brief, error = _build_course_brief(current_user.id, profile.course_full)
        if brief:
            done.append({"course": profile.course_full, "assessments": len(brief)})
        else:
            failed.append(profile.course_full)
            last_error = error or last_error
    if not done:
        return jsonify({"error": last_error or "Nexora could not read topics out of your outlines."}), 503
    return jsonify({"ok": True, "read": done, "skipped": failed,
                    "notice": last_error if failed else ""})


@app.route("/api/study-plan/ask", methods=["POST"])
@ai_limit
@login_required
@requires_active
def study_plan_ask():
    """Say what you want the plan to be for, in your own words.

    The AI reads the REQUEST; it does not write the schedule. That split is
    deliberate and is the same rule as the rest of the planner: a plan has to
    be the same plan when you look at it twice, has to explain why every block
    is where it is, and must not cost quota to redraw. A model laying out the
    week directly satisfies none of those. So a sentence becomes settings --
    what to plan for, which courses, how many days, how long a day -- and the
    existing arithmetic builds it.

    It answers with what it understood, so a misreading is visible and
    correctable rather than silently reshaping someone's term.
    """
    question = str((request.get_json(silent=True) or {}).get("question") or "").strip()
    if not question:
        return jsonify({"error": "Tell Nexora what you want the plan to be for."}), 400
    if len(question) > 500:
        return jsonify({"error": "Keep it under 500 characters."}), 400

    pref = _study_preference(current_user.id)
    codes = sorted(_known_course_codes(current_user.id))
    schema = {"focus": "all", "courses": [], "days": 14,
              "max_daily_minutes": 240, "understood": ""}
    rules = [
        "Turn a student's request about their study plan into settings.",
        'focus is "exams" when they want only tests, midterms and finals, otherwise "all".',
        "courses is the subset of the student's own course codes they named, or [] for all.",
        "Their courses are: " + (", ".join(codes) or "none imported yet") + ".",
        "days is how far ahead to plan, 3 to 60, default 14.",
        "max_daily_minutes is 30 to 720. Keep the current value unless they asked to "
        f"change it; it is currently {int(pref.max_daily_min or 240)}.",
        "understood is one short sentence, addressed to the student, saying what you changed.",
        "Never invent a course code that is not in their list.",
    ]
    prompt = (
        "Return strict JSON matching this schema:\n"
        + json.dumps(schema, indent=2)
        + "\n\n" + "\n".join(rules)
        + "\n\nREQUEST: " + question
    )
    try:
        parsed = _gemini_json("You convert study-plan requests into JSON settings. "
                              "Output only JSON.", prompt, max_tokens=700)
    except Exception as exc:
        app.logger.warning("Study-plan ask failed: %s", exc)
        message = ("Nexora's AI is at its limit right now. Use the buttons above to "
                   "pick what the plan is for."
                   if _looks_like_quota_error(exc) else
                   "Nexora could not read that. Use the buttons above instead.")
        return jsonify({"error": message}), 503
    if not isinstance(parsed, dict):
        parsed = {}

    focus = "exams" if str(parsed.get("focus") or "").lower() == "exams" else "all"
    wanted = [str(c).strip().upper() for c in (parsed.get("courses") or []) if str(c).strip()]
    # Only codes the student actually has. A hallucinated course would silently
    # empty their plan.
    known = {c.upper() for c in codes}
    chosen = sorted({c for c in wanted if c in known})
    try:
        days = max(3, min(60, int(parsed.get("days") or STUDY_HORIZON_DAYS)))
    except (TypeError, ValueError):
        days = STUDY_HORIZON_DAYS
    try:
        daily = max(30, min(720, int(parsed.get("max_daily_minutes") or pref.max_daily_min)))
    except (TypeError, ValueError):
        daily = int(pref.max_daily_min or 240)

    pref.focus = focus
    pref.focus_courses = ",".join(chosen)
    pref.max_daily_min = daily
    db.session.commit()

    plan = _build_plan(current_user.id, days=days)
    made = _save_plan(current_user.id, plan)
    rows = StudySession.query.filter_by(user_id=current_user.id).filter(
        StudySession.on_date >= _student_today(current_user).isoformat()).order_by(
        StudySession.on_date.asc(), StudySession.start_min.asc()).all()
    return jsonify({
        "ok": True,
        "understood": str(parsed.get("understood") or "")[:300],
        "focus": focus, "courses": chosen, "days": days,
        "max_daily_minutes": daily,
        "created": made,
        "sessions": _sessions_json(rows),
        "reason": "" if rows else ("No tests, midterms or finals are coming up in that "
                                   "window." if focus == "exams" else
                                   "Nothing is due in that window."),
    })


@app.route("/api/study-plan/generate", methods=["POST"])
@login_required
@requires_active
def study_plan_generate():
    # Before planning: anything whose day has passed untouched is missed, and
    # its work has to be considered again rather than left behind.
    missed = _close_off_yesterday(current_user.id)
    plan = _build_plan(current_user.id)
    if not plan:
        # Three different reasons produce an empty plan, and the student can
        # only act on the one that applies to them.
        if not ClassBlock.query.filter_by(user_id=current_user.id).count():
            reason = "Add your timetable first so Nexora knows when you are free."
        elif not _study_items(current_user.id, pref=_study_preference(current_user.id)):
            pref = _study_preference(current_user.id)
            if (pref.focus or "all") == "exams":
                reason = ("No tests, midterms or finals are coming up in this window. "
                          "Switch the plan back to all coursework, or widen the dates.")
            elif _focus_courses_set(pref):
                reason = ("Nothing is due for the courses this plan is limited to. "
                          "Add a course, or plan for all of them.")
            else:
                reason = "Nothing is due in the next two weeks, so there is nothing to plan. Sync your courses if that looks wrong."
        else:
            reason = "Your week has no free time inside your study hours. Widen the hours, or free up a day."
        return jsonify({"ok": True, "created": 0, "sessions": [], "reason": reason,
                        "missed": missed,
                        "catch_up": _catch_up_message(missed, 0)})
    made = _save_plan(current_user.id, plan)
    rows = StudySession.query.filter_by(user_id=current_user.id).filter(
        StudySession.on_date >= _student_today(current_user).isoformat()).order_by(
        StudySession.on_date.asc(), StudySession.start_min.asc()).all()
    return jsonify({"ok": True, "created": made,
                    "missed": missed,
                    "catch_up": _catch_up_message(missed, len(rows)),
                    "sessions": _sessions_json(rows)})


@app.route("/api/study-plan/<session_id>", methods=["POST"])
@login_required
def study_session_state(session_id):
    row = StudySession.query.filter_by(user_id=current_user.id, id=session_id).first()
    if not row:
        return jsonify({"error": "That session is no longer in your plan."}), 404
    data = request.get_json(silent=True) or {}
    state = str(data.get("state") or "").lower()
    if state not in {"planned", "done", "skipped"}:
        return jsonify({"error": "Unknown session state."}), 400
    row.state = state
    if state == "done":
        row.completed_at = datetime.utcnow()
        if "minutes" in data:
            try:
                # Capped at eight hours: a forgotten timer must not teach the
                # estimator that a lab takes a day and a half.
                row.actual_minutes = max(0, min(480, int(float(data.get("minutes") or 0))))
            except (TypeError, ValueError):
                return jsonify({"error": "Give the minutes as a number."}), 400
    else:
        row.completed_at = None
        row.actual_minutes = 0
    db.session.commit()
    return jsonify({"ok": True, "session": _session_json(row)})


@app.route("/api/tour", methods=["POST", "DELETE"])
@login_required
def tour_state():
    """POST marks the first-run tour as seen; DELETE arms it again.

    Finishing and skipping are the same outcome on purpose. A student who
    dismisses it has decided, and showing it again on the next visit would be
    the app arguing with them.
    """
    current_user.tour_done = request.method == "POST"
    db.session.commit()
    return jsonify({"ok": True, "tour_done": bool(current_user.tour_done)})


DAY_NOTE_MAX = 40            # per day, loud rather than silent


def _day_notes_for(user_id, today):
    """Today's list, plus anything unfinished from before.

    Something written yesterday and not done has not stopped mattering, and a
    list that empties itself overnight teaches people not to use it. Finished
    items stay on the day they were finished, so today's list does not fill up
    with last week's ticks.
    """
    rows = (DayNote.query.filter_by(user_id=user_id)
            .filter(db.or_(DayNote.day == today.isoformat(),
                           db.and_(DayNote.done == False,  # noqa: E712
                                   DayNote.day < today.isoformat())))
            .order_by(DayNote.done.asc(), DayNote.created_at.asc())
            .limit(DAY_NOTE_MAX * 2).all())
    return [{
        "id": r.id, "text": r.text, "done": bool(r.done),
        "day": r.day or "",
        # Shown so a carried-over item reads as carried over rather than as
        # something the student wrote this morning and forgot.
        "carried": bool(r.day and r.day < today.isoformat() and not r.done),
    } for r in rows]


@app.route("/api/course-colour", methods=["POST"])
@login_required
def set_course_colour():
    """Pick the colour a course is drawn in, everywhere.

    The index is validated against the palette rather than taken on trust: it
    reaches `style="--ev:var(--c{{ index }})"` in three templates, and a value
    outside the ramp would render the course with no colour at all -- an entry
    that looks broken rather than one that looks wrong.

    Going back to the automatic colour is the DELETE below rather than a value
    here, so a student is never pinned to a choice they did not make.
    """
    data = request.get_json(silent=True) or {}
    # The raw string is checked BEFORE normalising: _normalize_course_code("")
    # returns "OTHER", which is a real bucket in the legend -- so an empty
    # field would quietly recolour it instead of being refused.
    raw = str(data.get("course") or "").strip()
    course = _normalize_course_code(raw) if raw else ""
    if not course:
        return jsonify({"error": "That is not a course."}), 400
    try:
        index = int(data.get("index"))
    except (TypeError, ValueError):
        return jsonify({"error": "That is not a colour."}), 400
    if not 0 <= index < COURSE_COLOUR_COUNT:
        return jsonify({"error": "That is not one of the colours."}), 400

    row = CourseColour.query.filter_by(user_id=current_user.id, course_full=course).first()
    if row is None:
        row = CourseColour(id=uuid4().hex, user_id=current_user.id,
                           course_full=course, colour_index=index)
        db.session.add(row)
    else:
        row.colour_index = index
    db.session.commit()
    return jsonify({"ok": True, "course": course, "index": index,
                    "colours": _student_course_colours(current_user.id)})


@app.route("/api/course-colour/<path:course>", methods=["DELETE"])
@login_required
def clear_course_colour(course):
    """Back to the automatic colour for this course."""
    code = _normalize_course_code(str(course or ""))
    row = CourseColour.query.filter_by(user_id=current_user.id, course_full=code).first()
    if row is not None:
        db.session.delete(row)
        db.session.commit()
    return jsonify({"ok": True, "colours": _student_course_colours(current_user.id)})


@app.route("/api/day-notes", methods=["POST"])
@limiter.limit("120 per hour")
@login_required
def add_day_note():
    text = str((request.get_json(silent=True) or {}).get("text") or "").strip()
    if not text:
        return jsonify({"error": "Write something first."}), 400
    today = _student_today(current_user)
    existing = DayNote.query.filter_by(
        user_id=current_user.id, day=today.isoformat()).count()
    if existing >= DAY_NOTE_MAX:
        return jsonify({"error": f"That is {DAY_NOTE_MAX} things for one day, which "
                                 "is already more than a day holds."}), 400
    row = DayNote(id=uuid4().hex, user_id=current_user.id, text=text[:500],
                  day=today.isoformat())
    db.session.add(row)
    db.session.commit()
    return jsonify({"ok": True, "notes": _day_notes_for(current_user.id, today)}), 201


@app.route("/api/day-notes/<note_id>", methods=["POST", "DELETE"])
@login_required
def update_day_note(note_id):
    row = DayNote.query.filter_by(user_id=current_user.id, id=note_id).first()
    if not row:
        return jsonify({"error": "That is no longer on your list."}), 404
    today = _student_today(current_user)
    if request.method == "DELETE":
        db.session.delete(row)
    else:
        row.done = not row.done
        row.done_at = datetime.utcnow() if row.done else None
        # A carried-over item that gets ticked belongs to the day it was
        # actually done, or tomorrow's list shows it again as unfinished.
        if row.done:
            row.day = today.isoformat()
    db.session.commit()
    return jsonify({"ok": True, "notes": _day_notes_for(current_user.id, today)})


@app.route("/api/start-my-day", methods=["GET"])
@login_required
def start_my_day():
    # The SAME list the dashboard queue shows. Without view_filter this planned
    # from every task ever imported, oldest first -- so an account that imported
    # first year got "Lab 0 Pre-lab quiz, Sep 07 2025" as the next thing to do
    # today, five items of it, while the dashboard beside it correctly said one
    # thing was due. Two screens disagreeing about what to do next is the same
    # class of bug as two disagreeing about a grade.
    cards = sort_cards(view_filter(build_grouped_cards(load_tasks()), "all"))
    plan = []
    total_minutes = 0
    for card in cards[:5]:
        dleft = days_until(card.get("main_due_raw", ""))
        minutes = 60 if dleft is not None and dleft <= 1 else 45 if dleft is not None and dleft <= 3 else 30
        total_minutes += minutes
        plan.append({
            "group_id": card.get("group_id", ""),
            "title": card.get("title", "Task"),
            "course": card.get("course_full", "OTHER"),
            "due": pretty_date(card.get("main_due_raw", "")) or "No date",
            "minutes": minutes,
        })
    return jsonify({"plan": plan, "total_minutes": total_minutes, "count": len(plan)})



# Every column holding one of these is String(40). A longer value is silently
# kept by SQLite and rejected outright by Postgres, so the cap belongs here,
# once, rather than at each of the call sites that forgets it.
COURSE_CODE_MAX = 40

# A term reads exactly like a course code: three to six letters, four digits.
# "Winter 2026" is not a subject.
_TERM_WORD = re.compile(r"^(WINTER|SPRING|SUMMER|FALL|AUTUMN|TERM|SEM|SEMESTER|YEAR|SECTION)$", re.I)


def _normalize_course_code(value):
    detected = extract_course_from_text(value or "")
    if detected and not _TERM_WORD.match(re.sub(r"\d.*$", "", detected)):
        return detected[:COURSE_CODE_MAX]
    cleaned = re.sub(r"[^A-Za-z0-9]", "", value or "").upper()
    if _TERM_WORD.match(re.sub(r"\d.*$", "", cleaned)):
        # Nothing here identifies a course, and inventing one from the term
        # would file every unrelated org unit under the same made-up code.
        return "OTHER"
    return cleaned[:COURSE_CODE_MAX] or "OTHER"


def _lecture_sequence_key(item):
    """Order lectures by their actual curriculum sequence, not sync/publish time.

    Brightspace doesn't give us a reliable numeric position for lecture
    content, only a title and a module label, so the sync timestamp used for
    Announcements (newest first) ends up ordering lectures essentially at
    random relative to the course's real Lecture 1/2/3... progression. Every
    real course numbers its lectures somewhere in the title or module name,
    so pull that number out generically -- this isn't tied to any specific
    course's naming convention, just the near-universal "Lecture N" / "Week
    N" / "Module N" pattern.
    """
    title = str(getattr(item, "title", "") or "")
    module = str(getattr(item, "module_name", "") or "")
    combined = f"{module} {title}"
    numbers = [int(n) for n in re.findall(r"\d+", combined)][:3]
    # Pad to a fixed length so items with fewer numbers still compare
    # correctly against items with more (e.g. "Week 3" vs "Week 3 Lecture 2").
    padded = tuple(numbers + [10**9] * (3 - len(numbers))) if numbers else (10**9, 10**9, 10**9)
    has_number = 0 if numbers else 1
    # Natural-sort the title itself as a tiebreaker/fallback so titles with no
    # extractable number still land in a stable, sensible order rather than
    # colliding at the same sort position.
    natural_title = [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", title)]
    return (has_number, padded, natural_title)


def _content_payload_hash(payload):
    raw = json.dumps({
        "title": payload.get("title", ""),
        "type": payload.get("content_type", "resource"),
        "url": payload.get("source_url", ""),
        "text": payload.get("content_text", ""),
        "module": payload.get("module_name", ""),
        "published": payload.get("published_at", ""),
    }, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _html_to_text(value):
    """Flatten an LMS description to readable text.

    Canvas returns assignment and announcement bodies as HTML. Everything
    downstream -- the AI pipeline, search, the study tools -- wants plain text,
    and storing markup would also mean storing script tags from a course page.
    """
    text = str(value or "")
    if not text.strip():
        return ""
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|li|tr|h[1-6])>", "\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "\u2022 ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_module.unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return text.strip()[:120000]


def _sanitize_extracted_text(value):
    """Make extracted document text safe for PostgreSQL and Gemini."""
    if value is None:
        return ""
    value = str(value).replace("\x00", "")
    # Keep normal whitespace while removing other control characters.
    value = "".join(ch for ch in value if ch in "\n\r\t" or ord(ch) >= 32)
    return value.strip()


def _extension_user_from_request():
    auth = request.headers.get("Authorization", "")
    token = auth.removeprefix("Bearer ").strip()
    if not token:
        return None
    return User.query.filter_by(extension_token=token).first()


@app.route("/course/<course_code>")
@login_required
def course_workspace(course_code):
    course = _normalize_course_code(course_code)
    all_cards = sort_cards(build_grouped_cards(load_tasks()))
    task_assignments = [c for c in all_cards if _normalize_course_code(c.get("course_full")) == course]
    contents = CourseContent.query.filter_by(user_id=current_user.id, course_full=course).order_by(CourseContent.updated_at.desc()).all()
    def _content_newest_key(item):
        raw=str(getattr(item,'published_at','') or '')
        try:
            return datetime.fromisoformat(raw.replace('Z','+00:00')).timestamp()
        except Exception:
            dt=getattr(item,'updated_at',None) or getattr(item,'created_at',None) or datetime.min
            try: return dt.timestamp()
            except Exception: return 0
    contents=sorted(contents,key=_content_newest_key,reverse=True)
    synced_assignments = [c for c in contents if c.content_type == "assignment"]
    assignments = task_assignments
    synced_course = SyncedCourse.query.filter_by(user_id=current_user.id, course_code=course).first()
    update_rows = (AcademicUpdate.query
                   .filter_by(user_id=current_user.id, course_full=course)
                   .order_by(AcademicUpdate.created_at.desc()).limit(12).all())
    # An update said "New announcement: Midterm exam date" and stopped there --
    # not a word of what the announcement SAID, and no way to open it. The body
    # and the link were both already on the content row it points at; nothing
    # ever joined them. One query for the lot, not one per update.
    _uids = [u.related_uid for u in update_rows if u.related_uid]
    _bodies = {}
    if _uids:
        for row in (CourseContent.query
                    .filter_by(user_id=current_user.id)
                    .filter(CourseContent.source_uid.in_(_uids)).all()):
            _bodies[row.source_uid] = row
    updates = []
    for u in update_rows:
        row = _bodies.get(u.related_uid)
        body = re.sub(r"\s+", " ", (getattr(row, "content_text", "") or "")).strip()
        updates.append({
            "title": u.title, "detail": u.detail,
            "excerpt": body[:220] + ("…" if len(body) > 220 else ""),
            "link": content_href(getattr(row, "source_url", "") or ""),
            "when": local_date_iso(getattr(row, "published_at", "") or "", _user_zone(current_user)),
        })

    lectures = [c for c in contents if c.content_type == "lecture"]
    lectures = sorted(lectures, key=_lecture_sequence_key)
    # `lectures` is still the raw bucket -- the study-tool picker and the
    # summariser read it. What the PAGE shows is re-sectioned below.
    resources = [c for c in contents if c.content_type in ("file", "resource", "link", "practice", "page")]
    quizzes = [c for c in contents if c.content_type == "quiz"]
    announcements = [c for c in contents if c.content_type == "announcement"]
    # One definition, shared with the analyze route's fallback. This list used
    # to be `content_type == 'outline'` OR a title matching
    # `course\s*outline|syllabus`, which is narrower than the extension's own
    # rule in one direction and wider in another, and in no particular order --
    # the page auto-analyses the FIRST entry that has text, so the document
    # that decided a student's grading scheme was whichever row the query
    # happened to yield first. `_outline_candidates` ranks them and `confident`
    # says which ones may be read without being asked.
    _outline_picks = _outline_candidates(current_user.id, course, rows=contents)
    course_outlines = [c["row"] for c in _outline_picks]
    outline_pick_meta = {c["row"].source_uid: {"why": c["why"], "confident": c["confident"]}
                         for c in _outline_picks}
    grade_entries = GradeEntry.query.filter_by(user_id=current_user.id, course_full=course).order_by(GradeEntry.created_at.asc()).all()
    outline_profile = CourseOutlineProfile.query.filter_by(user_id=current_user.id, course_full=course).first()
    study_artifacts = StudyArtifact.query.filter_by(user_id=current_user.id, course_full=course).order_by(StudyArtifact.updated_at.desc()).limit(30).all()
    try:
        outline_analysis = json.loads(outline_profile.grading_json or "{}") if outline_profile else {}
    except Exception:
        outline_analysis = {}
    if outline_analysis and not outline_analysis.get('confidence_score'):
        outline_analysis['confidence_score'] = {'high': 90, 'medium': 75, 'low': 50}.get(str(outline_analysis.get('confidence') or '').lower(), 0)

    next_assignment = assignments[0] if assignments else None
    grading_scale_profile = _get_user_grading_scale(current_user.id)
    # Re-sectioned from the title here rather than trusted from
    # `content_type`, because the published extension promotes everything in a
    # week-numbered module to `lecture` -- the Piazza link, the welcome note,
    # the integrity policy. Doing it on the server fixes the rows already in
    # the database; the extension fix only helps what is scraped after it.
    _sections = _section_course_material(lectures, resources)
    return render_template(
        "course_workspace.html",
        user=current_user,
        course=course,
        assignments=assignments,
        synced_assignments=synced_assignments,
        synced_course=synced_course,
        contents=contents,
        lectures=lectures,
        resources=resources,
        # Grouped by the TOP of the breadcrumb rather than the whole of it --
        # twenty headings over twenty-two lectures was the complaint.
        # Four headings in the order a student reaches for them: the slides,
        # the recording of the same lecture, the lab or tutorial, and then
        # everything that is not teaching material at all.
        lecture_groups=_flatten_thin_groups(
            _organise_course_items(_sections["lecture"], course)),
        recording_groups=_flatten_thin_groups(
            _organise_course_items(_sections["recording"], course)),
        recording_count=len(_sections["recording"]),
        lab_groups=_flatten_thin_groups(
            _organise_course_items(_sections["lab"], course)),
        lab_count=len(_sections["lab"]),
        # The stat counts what the tab actually SHOWS as teaching material.
        # Left as the raw bucket it would read 18 above a list of seven --
        # the same "37 courses in the extension, 11 on the dashboard" bug,
        # one screen down.
        lecture_count=len(_sections["lecture"]) + len(_sections["recording"]),
        resource_groups=_flatten_thin_groups(
            _organise_course_items(_sections["other"], course)),
        other_count=len(_sections["other"]),
        slide_count=len(_sections["lecture"]),
        quizzes=quizzes,
        announcements=announcements,
        course_outlines=course_outlines,
        outline_pick_meta=outline_pick_meta,
        grade_entries=grade_entries,
        grade_groups=_group_grade_entries(grade_entries),
        outline_profile=outline_profile,
        study_artifacts=study_artifacts,
        outline_analysis=outline_analysis,
        updates=updates,
        next_assignment=next_assignment,
        grading_scale_configured=grading_scale_profile.get("configured", False),
    )


# The two `GradeEntry.source` values that mean "an LMS wrote this row and may
# rewrite it". '' is a mark nobody recorded the provenance of, and 'manual' is
# the student having claimed it -- neither may be claimed again.
_LMS_OWNED_SOURCES = ("brightspace", "canvas")


def _same_mark(before, after):
    """Is this the same mark, allowing for the round trip through the page?

    A mark is stored rounded and comes back as text through `_parse_mark_entry`,
    so an exact tuple comparison would call 16.0 and 16.000000001 a change and
    quietly detach a synced row from its LMS on a save that altered nothing.
    None is only equal to None: clearing a mark IS a change.
    """
    for old, new in zip(before, after):
        if (old is None) != (new is None):
            return False
        if old is None:
            continue
        if abs(float(old) - float(new)) > 0.0001:
            return False
    return True


def _parse_mark_entry(score_value, max_value=100, allow_bare_as_points=False):
    """Accept 15/20, 15 out of 20, 75%, or (for attendance-style counts only) a
    plain number counted against a separate maximum."""
    if score_value is None:
        return None, max(0.0001, float(max_value or 100))
    raw=str(score_value).strip()
    if not raw:
        return None, max(0.0001, float(max_value or 100))
    lowered=raw.lower().strip()
    match=re.fullmatch(r'\s*(-?\d+(?:\.\d+)?)\s*(?:/|out\s+of)\s*(-?\d+(?:\.\d+)?)\s*',lowered,re.I)
    if match:
        earned=float(match.group(1)); maximum=float(match.group(2))
        if maximum<=0 or earned<0:
            raise ValueError('Marks must be zero or greater, and the maximum must be above zero.')
        return earned, maximum
    if '%' in lowered:
        # An explicit percent sign always means the number IS the percentage,
        # regardless of the component's stored maximum -- "75%" must always be
        # 75%, never divided against a max like 50 to produce 150%.
        earned=float(lowered.replace('%','').strip())
        if earned<0:
            raise ValueError('Marks cannot be negative.')
        return earned, 100.0
    earned=float(lowered)
    # A bare number means "this is my percentage" everywhere except attendance
    # counts (e.g. "3" sessions out of 5), where it's genuinely a raw count.
    maximum=max(0.0001,float(max_value or 100)) if allow_bare_as_points else 100.0
    if earned<0:
        raise ValueError('Marks cannot be negative.')
    return earned, maximum


@app.route("/api/course/<course_code>/grades", methods=["GET", "POST", "DELETE"])
@login_required
def course_grades(course_code):
    course = _normalize_course_code(course_code)
    if request.method == "GET":
        rows = GradeEntry.query.filter_by(user_id=current_user.id, course_full=course).order_by(GradeEntry.created_at.asc()).all()
        return jsonify({"grades": [{"id": r.id, "name": r.name, "weight": r.weight, "score": r.score, "max_score": r.max_score, "category": r.category, "notes": r.notes, "missed": bool(r.missed)} for r in rows]})
    data = request.get_json(silent=True) or {}
    if request.method == "DELETE":
        row = GradeEntry.query.filter_by(id=str(data.get("id") or ""), user_id=current_user.id, course_full=course).first()
        if row:
            db.session.delete(row); db.session.commit()
        return jsonify({"ok": True})
    name = str(data.get("name") or "Assessment").strip()[:255]
    try:
        weight = max(0.0, min(100.0, float(data.get("weight") or 0)))
        is_attendance = str(data.get("category") or "").strip().lower() == "attendance"
        score, max_score = _parse_mark_entry(data.get("score"), data.get("max_score") or 100, allow_bare_as_points=is_attendance)
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc) or "Enter a mark like 15/20 or 75%."}), 400
    row_id = str(data.get("id") or "")
    row = GradeEntry.query.filter_by(id=row_id, user_id=current_user.id, course_full=course).first() if row_id else None
    if not row:
        row = GradeEntry.query.filter_by(user_id=current_user.id, course_full=course, name=name).first()
    if not row:
        row = GradeEntry(id=uuid4().hex, user_id=current_user.id, course_full=course)
        db.session.add(row)
    # Who owns this row, decided BEFORE it is overwritten. A row an LMS wrote
    # stays the LMS's until the student changes the MARK on it -- at which
    # point it is theirs, and no later sync may put the old number back.
    #
    # Without this there was no way to keep your own figure on a row Canvas or
    # Brightspace had created: `source` stayed 'canvas'/'brightspace', the
    # next sync saw a value it did not write, and overwrote it in silence.
    # Only the Brightspace conflict panel could set 'manual', and Canvas had
    # no panel at all -- so on Canvas a hand-typed correction could not
    # survive half an hour. Same family as every other bug in this file: the
    # student's own work replaced by a machine without being asked.
    #
    # Only the SCORE claims it. Renaming a row or fixing its weight is
    # bookkeeping about the scheme, not a statement about the mark, and the
    # grade sheet autosaves -- so flipping on any touch would detach every
    # synced row from its LMS the first time the page was opened.
    was_mark = (row.score, row.max_score)
    row.name=name; row.weight=weight; row.score=score; row.max_score=max_score; row.category=str(data.get("category") or row.category or "assessment")[:80]
    if row.source in _LMS_OWNED_SOURCES and not _same_mark(was_mark, (row.score, row.max_score)):
        row.source = "manual"
    # Only touched when the caller says so, so saving a mark never silently
    # clears the flag and an older client cannot unset it by omission.
    if "missed" in data:
        row.missed=bool(data.get("missed"))
    row.updated_at=datetime.utcnow()
    db.session.commit()
    return jsonify({"ok": True, "id": row.id, "missed": bool(row.missed)})


def _grade_row_map(rows):
    return {re.sub(r'[^a-z0-9]+',' ',str(r.name or '').lower()).strip():r for r in rows}


def _row_percent(row, override=None):
    if override is not None:
        return max(0.0,min(100.0,float(override)))
    if not row or row.score is None:
        return None
    return max(0.0,min(100.0,float(row.score)/max(float(row.max_score or 100),0.0001)*100))


def _find_grade_row(row_map, name):
    key=re.sub(r'[^a-z0-9]+',' ',str(name or '').lower()).strip()
    if key in row_map: return row_map[key]
    for k,row in row_map.items():
        if key and (key in k or k in key): return row
    return None


def _component_weight_lookup(analysis):
    weights={}
    for comp in (analysis.get("input_components") or analysis.get("components") or []):
        if not isinstance(comp,dict):
            continue
        key=re.sub(r"[^a-z0-9]+"," ",str(comp.get("name") or comp.get("source") or "").lower()).strip()
        try: weights[key]=float(comp.get("weight") or 0)
        except Exception: weights[key]=0.0
    return weights


def _grade_key(name):
    return re.sub(r"[^a-z0-9]+"," ",str(name or "").lower()).strip()


def _scheme_component_names(analysis):
    out=[]
    for comp in (analysis.get("input_components") or analysis.get("components") or []):
        if isinstance(comp,dict) and (comp.get("name") or comp.get("source")):
            out.append(str(comp.get("name") or comp.get("source")))
    return out


def _expand_group_members(analysis,components,_seen=None):
    """Flatten a rule's component list down to names the scheme actually holds.

    An outline that splits a course in two -- "lecture 60, lab 40, you must
    pass the combined mark and also the lecture" -- invites the model to
    describe the combined requirement in terms of the two halves, which are
    themselves derived components and match no grade row. Left unexpanded the
    group resolved to nothing, which the evaluator scored as a failure, and a
    student with every mark at full marks was shown FAIL and an F.
    """
    _seen=set() if _seen is None else _seen
    derived={_grade_key(g.get("name")):g for g in (analysis.get("derived_components") or [])
             if isinstance(g,dict) and g.get("name")}
    out=[]
    for name in components or []:
        key=_grade_key(name)
        if not key or key in _seen: continue
        group=derived.get(key)
        if group:
            _seen.add(key)
            out.extend(_expand_group_members(analysis,group.get("components") or group.get("includes") or [],_seen))
            continue
        out.append(str(name))
    # Order-preserving dedupe: two halves of a course can name the same shared
    # component, and counting it twice would skew the weighted average.
    seen=set(); unique=[]
    for name in out:
        key=_grade_key(name)
        if key in seen: continue
        seen.add(key); unique.append(name)
    return unique


def _group_state(analysis,row_map,components,final_override=None):
    """Weighted percent for a group of components, and how far it can be trusted.

    State is 'ok' when every member carries a mark, 'pending' when at least one
    does not, and 'unbound' when no member names anything in the scheme. Only
    'ok' may fail a student: a requirement that cannot be evaluated yet is not
    a requirement they have broken.
    """
    weights=_component_weight_lookup(analysis)
    known=[_grade_key(n) for n in _scheme_component_names(analysis)]
    members=_expand_group_members(analysis,components)
    # Only one member is the final exam. Applying the hypothetical mark to
    # every member whose name contains "final" gave a group holding both a
    # lecture final and a lab final two overridden components. See
    # _final_name_score.
    final_member=_pick_final_name((n,weights.get(_grade_key(n),0.0)) for n in members)
    values=[]; pending=False; bound=False
    for name in members:
        key=_grade_key(name)
        row=_find_grade_row(row_map,name)
        if row is None and not any(k and key and (key in k or k in key) for k in known):
            continue
        bound=True
        override=final_override if (final_member is not None and name==final_member) else None
        pct=_row_percent(row,override)
        if pct is None:
            pending=True
            continue
        weight=weights.get(key,0.0)
        if not weight:
            for wk,wv in weights.items():
                if key and (key in wk or wk in key):
                    weight=wv; break
        values.append((pct,weight))
    if not bound:
        return None,'unbound'
    if not values:
        return None,'pending'
    weighted=[x for x in values if x[1]>0]
    if weighted:
        total=sum(w for _,w in weighted)
        percent=sum(pct*w for pct,w in weighted)/total if total else None
    else:
        percent=sum(pct for pct,_ in values)/len(values)
    return percent,('pending' if pending else 'ok')


def _group_percent(analysis,row_map,components,final_override=None):
    percent,state=_group_state(analysis,row_map,components,final_override)
    return percent if state=='ok' else None


def _apply_selection_rules(analysis,row_map):
    virtual={}
    for rule in analysis.get("selection_rules") or []:
        if not isinstance(rule,dict):
            continue
        typ=str(rule.get("type") or "").lower()
        sources=rule.get("components") or rule.get("source_components") or []
        vals=[]
        for source in sources:
            pct=_row_percent(_find_grade_row(row_map,source))
            if pct is not None:
                vals.append((source,pct))
        if not vals or typ not in {"best_n_of_m","select_best","drop_lowest"}:
            continue
        keep=max(1,len(vals)-int(rule.get("drop") or 1)) if typ=="drop_lowest" else max(1,int(rule.get("keep") or rule.get("count") or 1))
        chosen=sorted(vals,key=lambda x:x[1],reverse=True)[:keep]
        name=str(rule.get("output_component") or rule.get("name") or "Selected assessments")
        virtual[re.sub(r"[^a-z0-9]+"," ",name.lower()).strip()]={"percent":sum(v for _,v in chosen)/len(chosen),"chosen":[x[0] for x in chosen]}
    return virtual


def _normalize_advanced_grading_model(parsed):
    if not isinstance(parsed,dict):
        parsed={}
    for key,default in (("selection_rules",[]),("derived_components",[]),("conditional_rules",[]),("scheme_policies",[]),("ambiguities",[])):
        if not isinstance(parsed.get(key),list):
            parsed[key]=default
    # A "selection rule" (best N of M, drop lowest, etc.) only means something
    # when there are at least two real items to select among. A degenerate
    # 1-member rule (e.g. extracted from "Midterms (worth 20%)... if you miss
    # one, the second helps" when the outline table only lists one "Midterm"
    # line) isn't selecting anything -- keeping it around just makes the sync
    # logic synthesize a confusing near-duplicate card (e.g. both "Midterms"
    # and "Midterm" at the same weight) with no real calculation value.
    parsed["selection_rules"]=[r for r in parsed["selection_rules"] if isinstance(r,dict) and len(r.get('components') or [])>=2]
    parsed.setdefault("confidence","low")
    parsed.setdefault("accuracy_notice","AI interpretation may not be 100% accurate. Confirm the detected scheme before relying on it.")
    if not isinstance(parsed.get("pass_rules"),list):
        parsed["pass_rules"]=[]
    def _rule_signature(rule):
        # Only rules with a single named component + numeric minimum (the shape
        # both component_minimums and plain-text extraction can independently
        # produce for the same real-world requirement) get a loose signature.
        # Every other rule type is deduplicated only on an exact full-content
        # match, so genuinely different rules are never collapsed together.
        if isinstance(rule,dict) and rule.get('component') and rule.get('minimum_percent') is not None:
            try:
                return ('component_minimum', str(rule.get('component')).strip().lower(), round(float(rule.get('minimum_percent')),2))
            except (TypeError,ValueError):
                pass
        return json.dumps(rule, sort_keys=True, default=str)
    seen_signatures={_rule_signature(r) for r in parsed["pass_rules"]}
    # A derived component carrying a minimum IS a pass rule. Only the
    # course-workspace route used to convert them, so every aggregate
    # requirement the standalone analyzer found was silently dropped.
    # from_derived keeps this idempotent: _compile_pass_rules rewrites the
    # member list afterwards, so a second pass would not recognise the rewritten
    # rule as the same one and would append a duplicate.
    already_derived={str(r.get("from_derived")) for r in parsed["pass_rules"] if isinstance(r,dict) and r.get("from_derived")}
    for group in parsed.get("derived_components") or []:
        if not isinstance(group,dict) or group.get("minimum_percent") is None:
            continue
        tag=_grade_key(group.get("name")) or _grade_key(json.dumps(group,sort_keys=True,default=str))
        if tag in already_derived:
            continue
        already_derived.add(tag)
        parsed["pass_rules"].append({
            "type":"aggregate_minimum","from_derived":tag,
            "components":group.get("components") or group.get("includes") or [],
            "minimum_percent":group.get("minimum_percent"),
            "message":group.get("message") or f"{group.get('name','Derived component')} must meet the minimum.",
        })
    seen_signatures={_rule_signature(r) for r in parsed["pass_rules"]}
    for item in parsed.get("component_minimums") or []:
        if not isinstance(item,dict):
            continue
        name=item.get("name") or item.get("component")
        minimum=item.get("minimum") if item.get("minimum") is not None else item.get("minimum_percent")
        if name and minimum is not None:
            candidate={"type":"component_minimum","component":name,"minimum_percent":minimum,"message":item.get("consequence") or f"{name} minimum"}
            sig=_rule_signature(candidate)
            if sig in seen_signatures:
                continue
            seen_signatures.add(sig)
            parsed["pass_rules"].append(candidate)
    # This function can run more than once on the same already-normalized model
    # further down the pipeline (e.g. once inside the audit stage, once again
    # in the route that calls it). Deduplicate the final list defensively so
    # that scenario never doubles up every requirement shown to the student.
    deduped=[]; final_signatures=set()
    for rule in parsed["pass_rules"]:
        sig=_rule_signature(rule)
        if sig in final_signatures:
            continue
        final_signatures.add(sig)
        deduped.append(rule)
    parsed["pass_rules"]=deduped
    return _compile_pass_rules(parsed)


def _compile_pass_rules(parsed):
    """Bind every pass rule to components the scheme actually contains.

    This is the deterministic check between what the model read in an outline
    and the arithmetic the calculator is about to run on it. Three repairs, in
    order: expand a group written in terms of other derived components; treat a
    group that covers the whole scheme as the overall minimum, which is a
    number the calculator already holds; and mark whatever is still unmatched
    so it is shown to the student rather than enforced against them.

    Without this, an outline saying "you must pass the course overall and also
    pass the lecture half" produced two aggregate rules naming groups that
    matched no component, and a student with every mark at full marks was told
    FAIL, 100%, F.
    """
    names=_scheme_component_names(parsed)
    if not names:
        return parsed
    known={}
    for name in names:
        key=_grade_key(name)
        if key: known.setdefault(key,name)
    weights=_component_weight_lookup(parsed)
    scheme_total=sum(w for w in weights.values() if w>0)
    whole_course=re.compile(r"combined|overall|whole course|course total|total course|final grade|course as a whole",re.I)

    def _match(name):
        key=_grade_key(name)
        if not key: return None
        if key in known: return known[key]
        return next((v for k,v in known.items() if key in k or k in key),None)

    def _unenforceable(rule):
        rule["unbound"]=True
        parsed.setdefault("ambiguities",[]).append(
            f"\u201c{rule.get('message') or 'A pass requirement'}\u201d could not be matched to any component "
            "above, so Nexora is not enforcing it. Name the components it applies to if it matters.")

    compiled=[]
    for rule in parsed.get("pass_rules") or []:
        if not isinstance(rule,dict):
            continue
        rule=dict(rule); rule.pop("unbound",None)
        typ=str(rule.get("type") or "")
        if typ in {"aggregate_minimum","derived_component_minimum","group_minimum"}:
            bound=[]
            for member in _expand_group_members(parsed,rule.get("components") or rule.get("includes") or []):
                match=_match(member)
                if match and match not in bound: bound.append(match)
            covered=sum(max(0.0,weights.get(_grade_key(b),0.0)) for b in bound)
            if whole_course.search(str(rule.get("message") or "")) or (scheme_total and covered>=scheme_total*0.95):
                minimum=rule.get("minimum_percent") if rule.get("minimum_percent") is not None else rule.get("minimum")
                compiled.append({"type":"overall_minimum","minimum_percent":minimum,
                                 "message":rule.get("message") or "Overall course minimum"})
                continue
            if bound:
                rule["components"]=bound; rule.pop("includes",None)
            else:
                _unenforceable(rule)
        elif typ=="component_minimum":
            match=_match(rule.get("component"))
            if match: rule["component"]=match
            else: _unenforceable(rule)
        compiled.append(rule)

    seen=set(); unique=[]
    for rule in compiled:
        sig=json.dumps(rule,sort_keys=True,default=str)
        if sig in seen: continue
        seen.add(sig); unique.append(rule)
    parsed["pass_rules"]=unique
    # Two runs over the same model would otherwise repeat the same warning.
    notes=[]; seen_notes=set()
    for note in parsed.get("ambiguities") or []:
        key=str(note)
        if key in seen_notes: continue
        seen_notes.add(key); notes.append(note)
    parsed["ambiguities"]=notes
    return parsed


def _component_source_name(comp):
    """The grade-row name a scheme component refers to.

    Gemini and the local parsers variously call it `source`, `name`,
    `component` or `label`; normalising in one place is what lets an
    alternative scheme reuse the student's single saved mark.
    """
    return str(comp.get('source') or comp.get('name') or comp.get('component')
               or comp.get('label') or '').strip()


# A scheme that only applies to a student who did not sit something. The
# condition is the one shape the eligibility machinery could not express:
# `requires_completed` asks whether a mark is PRESENT, and a `scheme_gate`
# compares another option's GRADE. Neither can say "only when this is absent".
_MISSED_SCHEME = re.compile(
    r"\b(missed?|deferred|absent|absence|excused|no[\s-]?show"
    r"|unable\s+to\s+(write|sit|attend|take|complete)"
    r"|(did|do|could|can)\s?not\s+(write|sit|attend|take)"
    r"|cannot\s+(write|sit|attend|take))\b", re.I)

# The OTHER kind of transfer: one the outline applies by itself, to everyone,
# on how the student performed. `weight_migration` in the corpus is the shape
# -- "if your percentage on the final examination is HIGHER than your
# percentage on the midterm test, the midterm weight will be transferred ...
# This adjustment is AUTOMATIC and applies only in the student's favour."
#
# Every student is entitled to that, so it is an ordinary alternative scheme
# and gating it would UNDERSTATE a grade. This pattern is what keeps the fix
# below from breaking it.
_AUTOMATIC_TRANSFER = re.compile(
    r"\b(higher|greater|better|best|exceeds?|outperforms?|whichever"
    r"|automatic(?:ally)?|in\s+the\s+student'?s?\s+favour|favor)\b", re.I)


def _option_evidence(option, analysis):
    """Everything the saved analysis says ABOUT this option.

    The option's NAME alone was the old test, and a name is whatever the model
    chose to call it -- "Midterm Weight Transferred to Final" describes the
    arithmetic and says nothing about who it is for. The sentences the model
    was told to record (rule 15: "record the triggering condition in rules")
    are where the condition actually lives, so they are read too.
    """
    eligibility = option.get('eligibility') or {}
    bits = [str(option.get('option_name') or ''),
            str(eligibility.get('message') or ''),
            str(option.get('notes') or ''),
            str(option.get('description') or '')]
    for comp in (option.get('components') or []):
        if isinstance(comp, dict):
            bits.append(str(comp.get('notes') or ''))
    # A rule that names an assessment this option leaves out is the sentence
    # explaining why it is left out.
    # ONLY rules that name an assessment THIS option leaves out. An earlier
    # version also swept in any rule mentioning transferred/added-to weight,
    # and the note this very gate appends says both "Transferred" (from the
    # other option's name) and "missed" -- so the explanation written for
    # scheme 2 made scheme 1 look conditional too, and the student was left
    # with no eligible option and no grade at all. Found by running it.
    omitted = [str(n).lower() for n in _omitted_by_option(option, analysis).values()]
    if omitted:
        for rule in (analysis.get('rules') or []):
            text = rule if isinstance(rule, str) else str(rule)
            if any(name and name in text.lower() for name in omitted):
                bits.append(text)
    return " \n".join(b for b in bits if b)


def _assessment_key(name):
    """The lookup key for an assessment name.

    `_grade_row_map`, `_find_grade_row` and `_evaluate_option` each inline this
    same regex. Not refactoring the three of them here -- that is a change to
    how every grade row is matched and does not belong in a correctness fix --
    but new code uses one definition rather than adding a fourth copy.
    """
    return re.sub(r'[^a-z0-9]+', ' ', str(name or '').lower()).strip()


def _row_is_missed(row):
    return bool(row is not None and getattr(row, "missed", False))


def _scheme_component_names(option):
    return [_component_source_name(c) for c in (option.get('components') or [])
            if isinstance(c, dict)]


def _omitted_by_option(option, analysis):
    """Assessments the rest of the scheme has and this option leaves out.

    That set is what a "missed X" option is conditional on. Taken from the
    other options and the top-level component list rather than from the model,
    so this works on every analysis already saved -- which is the point, since
    the failure mode IS the model not emitting a rule.
    """
    mine = {_assessment_key(n) for n in _scheme_component_names(option)}
    everything = {}
    pools = [analysis.get('components') or []]
    pools += [opt.get('components') or [] for opt in (analysis.get('grading_options') or [])]
    for pool in pools:
        for comp in pool:
            if not isinstance(comp, dict):
                continue
            name = _component_source_name(comp)
            key = _assessment_key(name)
            if key and key not in mine:
                everything[key] = name
    return everything


def _missed_scheme_state(option, analysis, row_map):
    """(is_conditional, eligible, message) for a missed/deferred scheme.

    The gate is the student's own flag, never an empty mark. Until they say
    they missed it, the option is computed and offered as a SCENARIO -- "if
    you miss the midterm, this is what happens" -- and can never be the
    official result.
    """
    eligibility = option.get('eligibility') or {}
    named = [str(x) for x in (eligibility.get('requires_missing') or []) if str(x).strip()]
    # Read the TRIGGER rather than the name. A SYSC2004 outline moved a
    # midterm's weight onto the final for students "unable to write" it, the
    # model called the option "Midterm Weight Transferred to Final", and none
    # of the missed-vocabulary appears in that -- so the scheme was offered to
    # a student who sat the midterm and reported a grade 6.9 points high.
    #
    # `_AUTOMATIC_TRANSFER` is what stops this gating the legitimate case: a
    # transfer the outline grants everyone on performance is an ordinary
    # alternative scheme, and gating that would understate a grade instead.
    # An option that leaves NOTHING out cannot be a missed-assessment scheme:
    # the whole mechanism is that omitting an assessment redistributes its
    # weight. Without this, the stated scheme -- which contains every
    # component -- could be talked into gating itself by a stray sentence, and
    # a student with every option ineligible is shown no grade at all. That is
    # worse than the bug being fixed, and it happened.
    if not (named or _omitted_by_option(option, analysis)):
        return False, True, ''
    evidence = _option_evidence(option, analysis)
    absence = bool(_MISSED_SCHEME.search(evidence))
    automatic = bool(_AUTOMATIC_TRANSFER.search(evidence))
    if not (named or (absence and not automatic)):
        return False, True, ''
    # `requires_missing` when the outline gave it, otherwise whatever this
    # option leaves out that the rest of the scheme includes.
    candidates = named or list(_omitted_by_option(option, analysis).values())
    flagged = [c for c in candidates if _row_is_missed(_find_grade_row(row_map, c))]
    if flagged:
        return True, True, ''
    if candidates:
        pretty = ', '.join(sorted(candidates)[:3])
        return True, False, (
            'Applies only once you mark %s as missed. Until then this is a '
            'scenario, not your grade.' % pretty)
    return True, False, (
        'Applies only to a student who missed an assessment. Mark the '
        'assessment as missed to apply it.')


# Language that says a weight MOVES. Deliberately not "worth" or "counts":
# every outline says those about every component.
_WEIGHT_MOVES = re.compile(
    r"\b(transferr?ed|transfer|added\s+to|carried\s+(?:over|forward)|moved\s+to"
    r"|re-?weight\w*|redistribut\w*|reallocat\w*|shifted\s+to)\b", re.I)

# How far either side of the movement phrase to read. A sentence cannot be
# split on "." here -- "(e.g., family or religious obligations)" ends one
# mid-clause in the real outline this was written for -- so it is a window.
_TRANSFER_WINDOW = 420


def _conditional_transfer_quotes(source_text):
    """Passages where the outline moves a weight ONLY for a student who was
    absent. Each one is returned verbatim, because it is what the student will
    be shown as the reason.

    A window qualifies only when it says all three things: that weight moves,
    that the trigger is absence, and NOT that the move is automatic. The last
    is what preserves the legitimate performance transfer -- "if your
    percentage on the final is higher ... this adjustment is automatic" is
    every student's right and gating it would understate a grade.
    """
    body = re.sub(r"\s+", " ", str(source_text or ""))
    if not body:
        return []
    out, seen = [], set()
    for match in _WEIGHT_MOVES.finditer(body):
        start = max(0, match.start() - _TRANSFER_WINDOW)
        window = body[start:match.end() + _TRANSFER_WINDOW]
        if not _MISSED_SCHEME.search(window):
            continue
        if _AUTOMATIC_TRANSFER.search(window):
            continue
        quote = window.strip()
        key = quote[:120].lower()
        if key not in seen:
            seen.add(key)
            out.append(quote)
    return out


def _gate_conditional_transfers(parsed, source_text):
    """Mark every option that is really a missed-assessment scheme.

    Reported on SYSC2004 F26: the outline moves the midterm's weight onto the
    final for students "unable to write" it, "can request", with documentation,
    within three working days. Nexora offered that scheme to a student who sat
    the midterm and scored 75 -- and because omitting a component redistributes
    its weight, it scored HIGHER, so `max()` chose it and reported **97.4%
    against a real 90.5%**.

    The option is matched by what it LEAVES OUT rather than by what it is
    called: an option is gated when the outline's absence passage mentions an
    assessment that this option omits and the others include. That needs no
    agreement from the model about naming, so it works whatever it called the
    scheme.
    """
    if not isinstance(parsed, dict):
        return parsed
    options = [o for o in (parsed.get('grading_options') or []) if isinstance(o, dict)]
    if not options:
        return parsed
    quotes = _conditional_transfer_quotes(source_text)
    if not quotes:
        return parsed
    for option in options:
        omitted = _omitted_by_option(option, parsed)
        if not omitted:
            continue
        eligibility = option.get('eligibility') if isinstance(
            option.get('eligibility'), dict) else {}
        if eligibility.get('requires_missing'):
            continue        # the model already said so; do not restate it
        hits, why = [], ''
        for quote in quotes:
            low = quote.lower()
            found = [name for key, name in omitted.items()
                     if key and key in _assessment_key(low)]
            if found:
                hits = found
                why = quote
                break
        if not hits:
            continue
        eligibility['requires_missing'] = sorted(set(hits))
        eligibility['message'] = (
            'The outline applies this only to a student who did not sit %s: "%s"'
            % (', '.join(sorted(set(hits))), why[:300]))
        option['eligibility'] = eligibility
        rules = parsed.get('rules') if isinstance(parsed.get('rules'), list) else []
        note = ('"%s" applies only when %s was missed, so Nexora keeps it as a '
                'scenario until you mark that assessment missed.'
                % (option.get('option_name') or 'An alternative scheme',
                   ', '.join(sorted(set(hits)))))
        if note not in rules:
            rules.append(note)
        parsed['rules'] = rules
    return parsed


def _evaluate_option(option,row_map,final_override=None,analysis=None):
    points=0.0; missing=[]; details=[]
    analysis=analysis or {}
    virtual=_apply_selection_rules(analysis,row_map)
    # Exactly one component in this option is the final exam. Testing each
    # component for the word "final" handed the hypothetical mark to both
    # "Final Exam" and "Final Lab Exam" at once, so the required-final solver
    # for an alternative scheme answered a question nobody asked. See
    # _final_name_score.
    option_final=_pick_final_name(
        (_component_source_name(c), c.get('weight'))
        for c in (option.get('components') or []) if isinstance(c,dict))
    eligibility=option.get('eligibility') or {}
    # An option is often only open to a student who actually sat some number of
    # a group of assessments. The group used to be hardcoded as 'Test 1'..'Test
    # 3', which matched exactly one course's outline; every other multi-option
    # course found no such rows, counted zero against a threshold of zero, and
    # was silently treated as eligible. from_components names the group so any
    # outline can express the rule. minimum_written_tests is still honoured so
    # analyses saved before this change keep working.
    required=int(eligibility.get('requires_completed') or eligibility.get('minimum_written_tests') or 0)
    sources=[str(x) for x in (eligibility.get('from_components') or []) if str(x).strip()]
    if not sources:
        sources=[f'Test {i}' for i in (1,2,3)]
    completed=sum(1 for source in sources if (lambda r: r and r.score is not None)(_find_grade_row(row_map,source)))
    eligible=completed>=required
    if not eligible:
        missing.append(eligibility.get('message') or f'Requires at least {required} of {len(sources)} listed assessment(s); {completed} entered.')
    # B1. ELEC2501B reported 83% from "Missed Midterm Scheme" with a midterm
    # mark entered, against 82.2% from the standard scheme. The winner is
    # `max(grade)` over every eligible option, and a missed-X scheme carried no
    # eligibility at all -- so `required` was 0, `completed >= 0` was always
    # true, and leaving the midterm out redistributed its weight, which is
    # exactly why it scored HIGHER. The scheme that won was the one that should
    # have been impossible.
    conditional,missed_ok,missed_note=_missed_scheme_state(option,analysis,row_map)
    scenario=False
    if conditional and not missed_ok:
        eligible=False
        scenario=True
        # The note does NOT go in `missing`. `complete` means "every mark this
        # option needs is entered" and `eligible` means "its condition holds";
        # folding one into the other is the `_evaluate_pass_rules` mistake --
        # two different facts sharing an answer. It also made the scenario
        # unshowable, since the UI reads `complete` to decide whether a figure
        # is worth printing, and left the audit unable to see which students
        # had been given the wrong scheme.
    for comp in option.get('components') or []:
        weight=float(comp.get('weight') or 0)
        method=str(comp.get('method') or 'direct')
        pct=None
        if comp.get('source_group'):
            vals=[]
            for source in comp.get('source_group') or []:
                r=_find_grade_row(row_map,source)
                v=_row_percent(r)
                if v is not None: vals.append(v)
            count=int(comp.get('count') or len(vals) or 1)
            if method in {'best','best_average'}:
                vals=sorted(vals,reverse=True)[:count]
            elif method=='average':
                vals=vals[:count]
            if len(vals)>=count:
                pct=sum(vals)/len(vals)
            else:
                missing.append(f"Needs {count} test score(s) for {option.get('option_name','this option')}.")
        else:
            # Gemini/local parsers may call the component field `source`, `name`,
            # `component`, or `label`. Normalize all shapes here so alternative
            # schemes can always reuse the student's single saved mark.
            source=_component_source_name(comp)
            virtual_key=re.sub(r'[^a-z0-9]+',' ',source.lower()).strip()
            virtual_match=virtual.get(virtual_key)
            if virtual_match is not None:
                # A selection rule (best_n_of_m / drop_lowest / select_best) produced
                # this component (e.g. "Midterm" from best 1 of Midterm 1/2). Use the
                # computed result instead of falling through to a raw row, otherwise
                # _find_grade_row's substring matching can silently grab the wrong
                # individual assessment (e.g. "Midterm 1" for a "Midterm" lookup).
                pct=virtual_match.get('percent')
            else:
                r=_find_grade_row(row_map,source)
                # A scheme that INCLUDES something the student says they missed
                # cannot be computed, whatever is in the score box. Without
                # this the standard scheme stays complete on a stale mark and
                # out-scores the missed scheme it is supposed to hand over to.
                # The score itself is never deleted -- unflagging restores it.
                if _row_is_missed(r):
                    missing.append(f'{source or "Assessment"} is marked as missed.')
                    pct=None
                else:
                    override=final_override if (option_final and source==option_final) else None
                    pct=_row_percent(r,override)
            if pct is None and not _row_is_missed(_find_grade_row(row_map,source)):
                missing.append(f'{source or "Assessment"} is not entered.')
        if pct is not None:
            contribution=pct/100*weight; points+=contribution
            details.append({
                'name': source if not comp.get('source_group') else (comp.get('name') or 'Tests'),
                'percent':round(pct,2),'weight':weight,'points':round(contribution,2)
            })
    # `grade` is points out of the whole scheme, which is only the student's
    # grade once the scheme is finished. While it is open that number reads
    # catastrophically low -- 36 for a student on 90 with one mark in -- so
    # `standing` is the figure to SHOW: how they are doing on the work that
    # has been marked. Bonus weight adds points and is never a denominator.
    scheme_weight=0.0; counted_weight=0.0
    for comp in option.get('components') or []:
        if not isinstance(comp,dict): continue
        name=_component_source_name(comp) or str(comp.get('name') or '')
        if _is_bonus_label(name): continue
        scheme_weight+=float(comp.get('weight') or 0)
    for detail in details:
        if not _is_bonus_label(detail.get('name') or ''):
            counted_weight+=float(detail.get('weight') or 0)
    standing=round(points/counted_weight*100,2) if counted_weight>0 else None
    outstanding=max(0.0,scheme_weight-counted_weight)
    low=round(points/scheme_weight*100,2) if scheme_weight>0 else None
    high=round((points+outstanding)/scheme_weight*100,2) if scheme_weight>0 else None
    return {'option_name':option.get('option_name') or 'Grading option','grade':round(points,2),
            'standing':standing,'low':low,'high':high,
            'scheme_weight':round(scheme_weight,2),'counted_weight':round(counted_weight,2),
            'eligible':eligible,'complete':not missing,'missing':missing,'details':details,'final_source':option_final,
            # Computed, shown, and never allowed to be the official result.
            'scenario':scenario,'scenario_note':missed_note if scenario else '',
            'conditional':conditional}


def _typed_record(row):
    """The aggregation record for a mark nobody synced.

    A mark the student typed is final the moment it is typed -- there is no
    second instance still to come -- so `low` and `high` are the figure
    itself. An empty row is the open case: the component can still finish
    anywhere, and nothing may be concluded from it.
    """
    percent=_row_percent(row)
    if percent is None:
        return {"percent":None,"low":0.0,"high":100.0,"based_on":0,"of":1,
                "dropped":0,"pending":True,"points":None,"max_points":None,
                "total_name":"","unsure":[],"counted_uids":[],"method":"typed"}
    return {"percent":percent,"low":percent,"high":percent,"based_on":1,"of":1,
            "dropped":0,"pending":False,
            "points":None if row.score is None else float(row.score),
            "max_points":None if row.max_score is None else float(row.max_score),
            "total_name":"","unsure":[],"counted_uids":[],"method":"typed"}


def _synced_item_groups(user_id,course):
    """{component key: the gradebook items feeding it}, by the mapping rules.

    The same filters `_apply_synced_grades` applies, because the breakdown a
    student reads and the figure stored on their sheet have to be the same
    arithmetic over the same items. Two readings of one payload is how every
    deadline once landed under OTHER.
    """
    groups={}
    for row in SyncedGrade.query.filter_by(user_id=user_id,course_full=course).all():
        if not row.mapped_to or row.map_source=="skip": continue
        if _grade_is_display_only(row): continue
        if row.excluded and row.map_source!="student": continue
        groups.setdefault(_grade_key(row.mapped_to),[]).append(row)
    return groups


def _component_records(user_id,course,row_map):
    """{component key: aggregation record} for every component on the sheet.

    Derived at read time rather than stored, so a correction to the rules
    reaches every student on their next page load instead of waiting for a
    sync -- the `content_href` reasoning. A component the LMS does not feed
    falls back to the typed mark, which is the only thing there is to say
    about it.
    """
    groups=_synced_item_groups(user_id,course)
    out={}
    for key,row in row_map.items():
        group=groups.get(key)
        if group and str(getattr(row,"source","") or "") in _LMS_OWNED_SOURCES:
            out[key]=_aggregate_component(
                [_item_record(r) for r in group],
                drop=max((int(r.drop_lowest or 0) for r in group),default=0))
            out[key]["items"]=[{"name":r.name,"points":r.points,
                                "max_points":r.max_points,"displayed":r.displayed,
                                "counted":str(r.item_uid) in set(out[key]["counted_uids"]),
                                "released":_grade_is_released(r)} for r in group]
        else:
            out[key]=_typed_record(row)
            out[key]["items"]=[]
    return out


def _how_this_was_calculated(record):
    """One sentence saying where a component's figure came from.

    A figure with no account of itself cannot be checked, and a student who
    cannot check it has to take it on trust -- which is the whole problem this
    file exists to stop. It says what was counted, what was dropped and why,
    and what is still outstanding.
    """
    if record.get("pending"):
        if record.get("of"):
            return "Nothing marked yet, out of %d." % record["of"]
        return "Nothing marked yet."
    bits=[]
    if record.get("total_name"):
        bits.append("Read from %s, the total; its parts are not added again."
                    % record["total_name"])
    elif record.get("method")=="average":
        bits.append("The average of %d mark%s, as percentages."
                    % (record["based_on"],"" if record["based_on"]==1 else "s"))
    elif record.get("points") is not None and record.get("max_points"):
        bits.append("One mark: %g out of %g."
                    % (float(record["points"]),float(record["max_points"])))
    else:
        bits.append("The mark on this component.")
    outstanding=int(record.get("of") or 0)-int(record.get("based_on") or 0)-int(record.get("dropped") or 0)
    if record.get("dropped"):
        bits.append("%d dropped as the lowest." % record["dropped"])
    if outstanding>0:
        bits.append("%d still to be marked." % outstanding)
    if record.get("unsure"):
        bits.append("Not counted, because the mark has not been released: %s."
                    % ", ".join(record["unsure"]))
    return " ".join(bits)


def _component_breakdown(rows,records):
    """The per-component rows a student is shown, in scheme order."""
    out=[]
    for row in rows:
        record=records.get(_grade_key(row.name)) or _typed_record(row)
        percent=record.get("percent")
        out.append({
            "name":row.name,"weight":float(row.weight or 0),
            "category":row.category or "","bonus":_is_bonus_row(row),
            "percent":None if percent is None else round(percent,2),
            "pending":bool(record.get("pending")),
            "based_on":int(record.get("based_on") or 0),
            "of":int(record.get("of") or 0),
            "dropped":int(record.get("dropped") or 0),
            "low":round(float(record.get("low") or 0),2),
            "high":round(float(record.get("high") if record.get("high") is not None else 100),2),
            "points":record.get("points"),"max_points":record.get("max_points"),
            "method":record.get("method") or "","total_name":record.get("total_name") or "",
            "unsure":list(record.get("unsure") or []),
            "items":list(record.get("items") or []),
            "how":_how_this_was_calculated(record),
        })
    return out


def _uncovered_gradebook_items(user_id,course):
    """Gradebook items the scheme does not account for.

    Counting one invents a scheme the outline does not state; dropping one
    loses a mark the student earned. Nexora does neither: it says so, and the
    student places it. The one thing it must not do is stay silent, which is
    what "Labs 16/16" was -- a quiz answering a lab component because nobody
    was told the quiz had nowhere to go.

    An item the student has already DECLINED is not listed again: they were
    asked, and `_STUDENT_DECIDED_MAP` is what makes an answer stick.

    A row carries `suggested` where a model has proposed a home for it and
    was NOT sure. It is still uncovered -- nothing has been applied -- but the
    student is answering a question rather than filling a blank, and
    `unasked` tells the page whether there is anything left to ask about.
    """
    out=[]
    for row in SyncedGrade.query.filter_by(user_id=user_id,course_full=course).all():
        if row.map_source in _STUDENT_DECIDED_MAP: continue
        if row.mapped_to: continue
        if _grade_is_display_only(row): continue
        percent=None
        if _grade_is_released(row) and (_lms_float(row.max_points) or 0)>0:
            percent=round(float(row.points)/float(row.max_points)*100,2)
        out.append({"name":row.name,"item_uid":row.item_uid,"percent":percent,
                    "points":row.points,"max_points":row.max_points,
                    "displayed":row.displayed,"category_name":row.category_name,
                    "suggested":row.suggested_to or "",
                    "unasked":row.map_source not in _MODEL_DECIDED_MAP})
    return sorted(out,key=lambda x:str(x["name"]).lower())


_RULE_MINIMUM_KEYS=("minimum_percent","minimum","required","required_percent",
                    "threshold","minimum_grade")


def _rule_minimum(rule):
    """The threshold a rule states, or None where it states none readably.

    **A threshold Nexora cannot read is not a threshold of zero.** `or 0` on a
    missing minimum made every such rule unfailable AND reported it as
    SATISFIED -- a claim about a requirement nobody had read. The keys the
    model has been seen to use are all accepted, and anything else leaves the
    rule unanswerable and visible, which is the only safe pair of answers.
    """
    for key in _RULE_MINIMUM_KEYS:
        if rule.get(key) is None: continue
        try: return float(rule[key])
        except (TypeError,ValueError): continue
    return 0.0 if GRADE_RULES_LEGACY else None


def _rule_verdict(low,high,required):
    """Tri-state, and only ever from arithmetic that has settled.

    True where the requirement cannot fail whatever happens to the marks still
    outstanding, False where it can no longer be met, and None the rest of the
    time -- which is most of a term.

    Answering from the marks that happen to be in is a claim about the future.
    A student with three of twelve labs at 100% has not satisfied a 50% lab
    requirement; they are on course to. Telling them it is satisfied is the
    reason they stop working on it, and it is the same mistake as reporting a
    rule FAILED because nobody has sat the exam yet -- `_evaluate_pass_rules`
    was written for that direction and this is the other one.
    """
    if required is None: return None
    if GRADE_RULES_LEGACY:
        # The marks that happen to be in, scored as if the term had ended.
        # See GRADE_RULES_LEGACY.
        if low is None: return None
        return float(low)>=float(required)
    if low is not None and float(low)>=float(required)-1e-9: return True
    if high is not None and float(high)<float(required)-1e-9: return False
    return None


def _record_bounds(records,row_map,name,override=None):
    """(low, high) for the component a rule names, by that name only."""
    if override is not None:
        value=max(0.0,min(100.0,float(override)))
        return value,value
    key=_grade_key(name)
    record=(records or {}).get(key)
    if record is None:
        row=_find_grade_row(row_map,name)
        if row is None: return None,None
        record=_typed_record(row)
    if GRADE_RULES_LEGACY and record.get("pending"):
        # Legacy had no bounds at all: an unmarked component left the rule
        # unanswered rather than treating it as a possible zero.
        return None,None
    return record.get("low"),record.get("high")


def _weighted_bounds(records,row_map,rows,override=None,final_name=''):
    """(current, low, high) for a set of component rows, weighted.

    Weight is what a group of components means: a 70-weight final beside a
    30-weight midterm is not an even average, and treating it as one answers a
    combined requirement with the wrong number. A row carrying no weight gets
    an even share, because a group of unweighted rows is all there is to go on.
    """
    current_weighted=0.0; current_weight=0.0; low_total=0.0; high_total=0.0; total=0.0
    open_member=False
    for row in rows or []:
        weight=max(0.0,float(getattr(row,'weight',0) or 0)) or 1.0
        name=getattr(row,'name','')
        use=override if (override is not None and final_name
                         and _names_same_component(name,final_name)) else None
        percent=_row_percent(row,use)
        low,high=_record_bounds(records,row_map,name,use)
        if low is None or high is None: open_member=True
        total+=weight
        low_total+=(0.0 if low is None else float(low))*weight
        high_total+=(100.0 if high is None else float(high))*weight
        if percent is not None:
            current_weighted+=percent*weight; current_weight+=weight
    if total<=0:
        return None,None,None
    current=(current_weighted/current_weight) if current_weight>0 else None
    if GRADE_RULES_LEGACY and open_member:
        return current,None,None
    return current,low_total/total,high_total/total


def _evaluate_pass_rules(analysis,row_map,course_grade,final_override=None,
                         records=None,course_bounds=None):
    """Score every mandatory rule as passed, failed, or not yet answerable.

    `ok` is deliberately tri-state. Scoring "cannot be evaluated" as False --
    which is what `actual is not None and actual>=required` did for every rule
    type here -- turns a rule Nexora failed to bind, or one whose marks are not
    in yet, into a course failure. A student who had entered every component at
    full marks was shown FAIL, 100% and an F, because two aggregate rules named
    groups that resolved to no components at all. A requirement nobody can
    check is not a requirement the student has broken.
    """
    results=[]; failed=False
    # A component_minimum on "Final Lab Exam" is not a rule about the final
    # exam, and must not be answered with the hypothetical final mark.
    scheme_final=_scheme_final_name(analysis)
    rules=analysis.get('pass_rules') or []
    if not rules:
        for name,minimum in _outline_rule_minimums(analysis).items():
            rules.append({'type':'component_minimum','component':name,'minimum_percent':minimum,'message':f'{name} minimum'})
        rules.append({'type':'overall_minimum','minimum_percent':float(analysis.get('pass_mark') or 50),'message':'Overall course minimum'})
    known=[_grade_key(n) for n in _scheme_component_names(analysis)]
    def _in_scheme(name):
        key=_grade_key(name)
        return bool(key) and any(k and (key in k or k in key) for k in known)
    unmatched='Not matched to a component in this scheme, so it is not being enforced.'
    for rule in rules:
        typ=rule.get('type'); ok=None; actual=None; required=None; note=''
        if rule.get('unbound'):
            # _compile_pass_rules could not match this requirement to anything
            # in the scheme. It stays visible so the student can correct it,
            # and stays unenforced, because enforcing it can only fail them.
            results.append({'message':rule.get('message') or typ,'passed':None,'state':'pending',
                            'actual':None,'required':rule.get('minimum_percent'),'note':unmatched})
            continue
        required=_rule_minimum(rule)
        low=high=None
        if typ=='component_minimum':
            name=rule.get('component'); row=_find_grade_row(row_map,name)
            override=final_override if (scheme_final and _names_same_component(name,scheme_final)) else None
            actual=_row_percent(row,override)
            low,high=_record_bounds(records,row_map,name,override)
            if row is None and not _in_scheme(name): note=unmatched; low=high=None
        elif typ=='any_component_minimum':
            names=[n for n in (rule.get('components') or []) if str(n).strip()]
            vals=[_row_percent(_find_grade_row(row_map,n)) for n in names]
            vals=[v for v in vals if v is not None]; actual=max(vals) if vals else None
            bounds=[_record_bounds(records,row_map,n) for n in names]
            lows=[b[0] for b in bounds if b[0] is not None]
            highs=[b[1] for b in bounds if b[1] is not None]
            # "At least one of these" is met as soon as the BEST of them
            # cannot fall short, and lost only when the best of them cannot
            # reach it.
            low=max(lows) if lows else None
            high=max(highs) if highs else None
        elif typ=='raw_minimum':
            row=_find_grade_row(row_map,rule.get('component')); actual=None if not row or row.score is None else float(row.score)
            required=_rule_minimum(rule) if rule.get('minimum_raw') is None else float(rule.get('minimum_raw'))
            # Raw points, not a percentage, so the percentage bounds do not
            # apply: an unmarked row says nothing either way.
            if actual is not None: low=high=actual
        elif typ in {'category_minimum','non_category_minimum'}:
            category=str(rule.get('category') or '').lower()
            stem=_assessment_stem(category)
            picked=[]
            for row in row_map.values():
                row_category=str(getattr(row,'category','') or '').lower()
                # The name is matched on token boundaries, never containment:
                # "Pre-Lab Quiz" is not a lab, and answering a lab requirement
                # with it is the bug `_stems_match` exists for.
                matches=(row_category==category
                         or bool(stem and _stems_match(_assessment_stem(getattr(row,'name','')),stem)))
                if typ=='non_category_minimum': matches=not matches
                if matches: picked.append(row)
            actual,low,high=_weighted_bounds(records,row_map,picked)
        elif typ in {'aggregate_minimum','derived_component_minimum','group_minimum'}:
            members=rule.get('components') or rule.get('includes') or []
            actual,group_state=_group_state(analysis,row_map,members,final_override)
            if group_state=='unbound':
                note=unmatched
            else:
                expanded=_expand_group_members(analysis,members)
                picked=[r for r in (_find_grade_row(row_map,n) for n in expanded) if r is not None]
                _mid,low,high=_weighted_bounds(records,row_map,picked,final_override,
                                              scheme_final if final_override is not None else '')
        elif typ=='overall_minimum':
            actual=None if course_grade is None else float(course_grade)
            if actual is not None:
                low=high=actual
            elif course_bounds and not GRADE_RULES_LEGACY:
                # The course is still open, and the overall minimum can still
                # be answered where the arithmetic has settled it: a student
                # who cannot reach 50 with full marks on everything left has
                # failed that requirement, and one who already holds it cannot
                # lose it.
                low,high=course_bounds
        else:
            continue
        ok=_rule_verdict(low,high,required)
        if required is None and not note:
            note=('The outline states a minimum here and Nexora could not read '
                  'the number, so it is not being checked.')
        if ok is False: failed=True
        results.append({'message':rule.get('message') or typ,'passed':ok,
                        'state':'pass' if ok is True else 'fail' if ok is False else 'pending',
                        'actual':None if actual is None else round(actual,2),'required':required,
                        'note':note or ('' if ok is not None else 'Waiting on a mark that has not been entered yet.')})
    return (not failed),results


def _decorate_grade_result(user_id, analysis, grade):
    scale_profile=_get_user_grading_scale(user_id)
    letter=_numeric_to_letter(user_id,grade)
    letter_results=[_letter_requirement_result(user_id,grade,r) for r in (analysis.get('letter_requirements') or []) if isinstance(r,dict)]
    course_pass_rules=[r for r in letter_results if r.get('scope')=='course_pass']
    prerequisite_rules=[r for r in letter_results if r.get('scope')=='prerequisite']
    return {"letter_grade":letter,"grading_scale_name":scale_profile.get("university_name") or "Your grading scale","grading_scale_configured":scale_profile.get("configured",False),"letter_rule_results":letter_results,"course_letter_rules_passed":all(r.get("passed") is True for r in course_pass_rules) if course_pass_rules else True,"prerequisite_eligibility":prerequisite_rules}

def _fail_letter(user_id):
    """The letter to display when the official status is FAIL, regardless of
    the numeric grade — a mandatory-rule failure (e.g. attendance) must never
    be shown alongside a passing letter like A+."""
    profile=_get_user_grading_scale(user_id)
    scale=profile.get("scale") or []
    return scale[-1]["letter"] if scale else "F"

def _final_name_score(name):
    """How much a component name means *the* final exam. 0 means it does not.

    `\bfinal\b` also matches "Final Lab Exam", and BIOL 1103 has both. Wherever
    that mattered, every matching component was treated as the final at once:
    the single-scheme solver excluded both from term work and computed against
    whichever came last, and the alternative-scheme solver applied one
    hypothetical mark to two different components. A course with a lecture
    final and a lab final is ordinary; only one of them is what "what do I need
    on the final" means.

    Four sites need this answer, so there is one definition of it.
    """
    text = str(name or "")
    if not re.search(r"\bfinal\b", text, re.I):
        return 0
    lowered = text.lower()
    if re.fullmatch(r"\s*final\s+exam(ination)?\s*", lowered):
        return 4
    if "final exam" in lowered and "lab" not in lowered:
        return 3
    if "lab" not in lowered:
        return 2
    return 1


def _pick_final_name(candidates):
    """The best "final exam" name from (name, weight) pairs, or None.

    A tie goes to the heavier component: between two names that read equally
    like the final, the one worth more of the course is the one a student is
    asking about. Never guesses -- with no candidate the caller simply offers
    no required-final figure.
    """
    best = None
    best_score = 0
    best_weight = 0.0
    for name, weight in candidates:
        score = _final_name_score(name)
        if not score:
            continue
        try:
            value = float(weight or 0)
        except (TypeError, ValueError):
            value = 0.0
        if score > best_score or (score == best_score and value > best_weight):
            best, best_score, best_weight = name, score, value
    return best


def _scheme_final_name(analysis):
    """The one component in this scheme that means *the* final exam."""
    weights = _component_weight_lookup(analysis)
    return _pick_final_name((n, weights.get(_grade_key(n), 0.0))
                            for n in _scheme_component_names(analysis))


def _names_same_component(left, right):
    """Whether two component names refer to the same thing.

    A pass rule names its component in the outline's words, which are not
    always the scheme's exact spelling, so this is the same tolerant containment
    match _find_grade_row uses rather than equality.
    """
    a, b = _grade_key(left), _grade_key(right)
    return bool(a) and bool(b) and (a in b or b in a)


def _pick_final_row(rows):
    """Which saved mark is *the* final exam, for the required-final solver."""
    chosen = _pick_final_name((r.name, r.weight) for r in rows)
    if chosen is None:
        return None
    # Identity, not a name match: two rows can share a name and the object is
    # what the caller compares against.
    for row in rows:
        if row.name == chosen:
            return row
    return None


def _is_bonus_row(row):
    """Bonus and extra-credit weight is additive, so it never sits below the line.

    Same signal _check_total uses on analysis components, applied to the saved
    grade rows. Keeping one definition matters: if the two ever disagree, an
    outline flagged as totalling 100% would be marked out of 103.
    """
    return _is_bonus_label(row.name, row.category)


def _is_bonus_label(name, category=''):
    """The one definition, so a weight cannot be bonus on one screen and not
    on another. `_check_total` uses it on analysis components, `_is_bonus_row`
    on saved grade rows, and `_evaluate_option` on a scheme's own component
    list -- if they ever disagree, an outline flagged as totalling 100% gets
    marked out of 103."""
    return bool(re.search(r'bonus|extra\s*credit',
                          f"{name or ''} {category or ''}", re.I))


DEFAULT_TARGET_GRADE = 50.0


def _course_target(user_id, course):
    """{"target", "letter", "label", "saved"} -- the mark this course is aimed at.

    One definition, for the reason `_student_course_colours` and `_term_meta`
    are one definition: the dashboard card, the planner, Ask-the-outline and
    the grade calculator all say what the student still needs, and two screens
    measuring that against different targets is the same class of bug as two
    screens disagreeing about whether someone passed.

    `saved` is what separates a target the student CHOSE from Nexora's fallback
    of a bare pass, and nothing may present the fallback as a goal -- the
    `grading_scale_configured` distinction. A student who has not set one is
    not aiming at 50; they have not said.
    """
    row = CourseTarget.query.filter_by(user_id=user_id, course_full=course).first()
    if not row or row.target is None:
        return {"target": DEFAULT_TARGET_GRADE, "letter": "", "saved": False,
                "label": "a pass"}
    value = max(0.0, min(100.0, float(row.target)))
    letter = (row.letter or "").strip()
    return {"target": value, "letter": letter, "saved": True,
            "label": f"{letter} ({value:g}%)" if letter else f"{value:g}%"}


_WHAT_IF_MAX_MARKS = 60


def _what_if_overrides(marks):
    """Read a what-if request into `_hypothetical_rows`' shape.

    Returns (overrides, error). A mark Nexora cannot read is an ERROR, never
    a silently dropped one: the whole value of this panel is that the student
    can trust the figure to be the answer to the question they asked, and an
    ignored input gives them the right answer to a different one.

    A blank score means "suppose this were not marked", which is a legitimate
    thing to ask and the opposite of `missed` -- `missed` is the student
    saying they did not write it, which opens a missed-assessment scheme, and
    "not marked yet" must never do that. `_evaluate_pass_rules`' distinction,
    one layer out.
    """
    if not isinstance(marks, list):
        return None, "Nexora could not read the marks to try."
    if len(marks) > _WHAT_IF_MAX_MARKS:
        return None, "That is more assessments than any course has."
    out = {}
    for item in marks:
        if not isinstance(item, dict):
            return None, "Nexora could not read one of the marks to try."
        name = str(item.get("name") or "").strip()
        if not name:
            return None, "Every mark to try has to say which assessment it is."
        key = re.sub(r'[^a-z0-9]+', ' ', name.lower()).strip()
        if not key:
            return None, "Every mark to try has to say which assessment it is."
        # The key is lowercased and stripped of punctuation so "Final Exam"
        # finds "final exam"; what gets SAID back has to be the student's own
        # words. "Assuming final exam 62/100" reads as Nexora having matched
        # something else, on the one line whose job is proving it did not.
        edit = {"name": name}
        raw = item.get("score")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            edit["score"] = None
        else:
            try:
                edit["score"] = float(raw)
            except (TypeError, ValueError):
                return None, "“%s” is not a mark Nexora can read for %s." % (raw, name)
        raw_max = item.get("max")
        if raw_max is not None and not (isinstance(raw_max, str) and not raw_max.strip()):
            try:
                out_of = float(raw_max)
            except (TypeError, ValueError):
                return None, "“%s” is not a maximum Nexora can read for %s." % (raw_max, name)
            if out_of <= 0:
                return None, "%s cannot be out of %s." % (name, raw_max)
            edit["max_score"] = out_of
        if "missed" in item:
            edit["missed"] = bool(item.get("missed"))
        out[key] = edit
    return out, None


def _hypothetical_rows(rows, overrides):
    """The student's grade rows with some marks replaced, saving nothing.

    **Transient `GradeEntry` objects, never added to a session.** The obvious
    implementation is to set `row.score` on the real rows, compute, and roll
    back -- and it is the one thing this must not do. `_compute_official_result`
    runs several queries, every one of which autoflushes, so a mutated
    persistent row is WRITTEN before the function returns and the rollback
    comes too late. A what-if that silently saves the mark it was asked to
    imagine is the worst bug this feature could have: the student would be
    shown a grade built on work they have not done, on the page whose whole
    job is being right about marks.

    A copy is also what makes the answer honest. The engine is untouched --
    the same function, the same rules, the same arithmetic -- and the only
    difference between the real result and the hypothetical one is the marks
    it was handed.

    `overrides` is keyed on the component key `_grade_row_map` uses, so a
    caller may name a component rather than hold its row id.

    **An overridden row stops being LMS-owned**, and that is not a detail.
    `_component_records` reads a `brightspace`/`canvas` row's figure from the
    SYNCED items rather than from `score`, so without this the pass rules and
    the per-component breakdown would go on answering from the real marks
    while the options answered from the imagined one -- two numbers for one
    student, which is the failure this whole file is about.
    """
    out = []
    for row in rows:
        key = re.sub(r'[^a-z0-9]+', ' ', str(row.name or '').lower()).strip()
        copy = GradeEntry(
            id=row.id, user_id=row.user_id, course_full=row.course_full,
            name=row.name, weight=row.weight, score=row.score,
            max_score=row.max_score, category=row.category,
            missed=row.missed, notes=row.notes, source=row.source,
            lms_uid=row.lms_uid)
        edit = overrides.get(key)
        if edit is not None:
            if "score" in edit:
                copy.score = edit["score"]
            if edit.get("max_score") is not None:
                copy.max_score = edit["max_score"]
            if "missed" in edit:
                copy.missed = bool(edit["missed"])
            copy.source = ""
        out.append(copy)
    return out


def _compute_official_result(user_id, course, target=None, assumed_other_average=100.0,
                             hypothetical=None):
    """Single source of truth for a student's official grade, pass/fail
    status, and pass-rule results for a course.

    `target` of None means "use whatever this course is aimed at" -- the saved
    one, else a bare pass. It is resolved HERE rather than at the four call
    sites so that a student who sets a target sees it honoured on the dashboard
    card, in the planner and in Ask, not only in the box they typed it into.
    A caller with a target of its own (the calculator's box, a question naming
    a mark) still passes it and is unaffected.

    The target cannot move PASS/FAIL. `official_status` is decided by
    `pass_ok` and `official_grade`; the target only feeds `needed_average` and
    `required_final`. That has to stay true: a student aiming at an A must
    never be told they failed a course they passed.

    Both the interactive grade-outcomes endpoint (the "Official Result"
    panel) and the Ask Nexora AI chat call this SAME function -- so the chat
    can never show a number that disagrees with what the calculator itself
    displays. It never recomputes its own version of the math; it's the only
    place the math lives.

    Returns (result_dict, error) where error is None on success, or
    (message, status_code, confirmation_required) on failure.
    """
    aim=_course_target(user_id,course)
    if target is None: target=aim['target']
    else: aim={'target':float(target),'letter':'','saved':False,'label':f"{float(target):g}%"}
    rows=GradeEntry.query.filter_by(user_id=user_id,course_full=course).all()
    # A what-if swaps the marks and nothing else: same function, same rules,
    # same arithmetic, so the hypothetical answer and the real one cannot be
    # produced by two different engines. See `_hypothetical_rows` for why it
    # is copies rather than a mutate-and-roll-back.
    if hypothetical:
        rows=_hypothetical_rows(rows,hypothetical)
    profile=CourseOutlineProfile.query.filter_by(user_id=user_id,course_full=course).first()
    try: analysis=json.loads(profile.grading_json or '{}') if profile else {}
    except Exception: analysis={}
    if profile and analysis.get('confirmed') is False:
        return None, ('Confirm the detected grading policy before calculating official outcomes.',409,True)
    row_map=_grade_row_map(rows)
    # The breakdown and the pass rules are answered from the SAME record per
    # component -- what the figure rests on, and where the component can still
    # finish. Two readings of one gradebook is how a lab requirement came to
    # be answered with a quiz mark.
    records=_component_records(user_id,course,row_map)
    breakdown=_component_breakdown(rows,records)
    uncovered=_uncovered_gradebook_items(user_id,course)
    extra={'component_rows':breakdown,'uncovered_items':uncovered}
    options=analysis.get('grading_options') or []
    if options:
        evaluated=[_evaluate_option(opt,row_map,analysis=analysis) for opt in options]
        by_option={str(x.get('option_name') or '').lower():x for x in evaluated}
        for policy in analysis.get('scheme_policies') or analysis.get('conditional_rules') or []:
            if not isinstance(policy,dict) or str(policy.get('type') or '').lower() not in {'scheme_gate','conditional_scheme','option_eligibility'}:
                continue
            # NOTE: these were previously named `target`/`source`, which shadowed
            # the outer numeric `target` percentage parameter for the rest of the
            # function -- any course using a scheme_policy would silently corrupt
            # the required-final solver below (`ev['grade']>=target`) into a
            # float-vs-string comparison that raises. Renamed to avoid that.
            target_option_key=str(policy.get('target_option') or policy.get('option') or policy.get('then_option') or '').lower()
            source_option_key=str(policy.get('source_option') or policy.get('based_on_option') or policy.get('if_option') or '').lower()
            target_row=next((x for k,x in by_option.items() if target_option_key and (target_option_key in k or k in target_option_key)),None)
            source_row=next((x for k,x in by_option.items() if source_option_key and (source_option_key in k or k in source_option_key)),None)
            if not target_row or not source_row:
                continue
            threshold=policy.get('minimum_percent')
            if threshold is None and policy.get('minimum_letter'):
                scale=_get_user_grading_scale(user_id)
                threshold=next((float(x['minimum']) for x in scale['scale'] if x['letter'].upper()==str(policy.get('minimum_letter')).upper()),None)
            gate_ok=source_row.get('complete') and source_row.get('eligible') and threshold is not None and float(source_row.get('grade') or 0)>=float(threshold)
            if not gate_ok:
                target_row['eligible']=False
                target_row.setdefault('missing',[]).append(policy.get('message') or f"Requires {source_row.get('option_name')} to meet the eligibility threshold.")
        complete=[x for x in evaluated if x['complete'] and x['eligible']]
        best=max(complete,key=lambda x:x['grade']) if complete else None
        official_grade=best['grade'] if best else None
        # Where the course can still finish, over the options open to the
        # student, because the official grade is the best of them.
        open_options=[x for x in evaluated if x.get('eligible')] or evaluated
        lows=[x['low'] for x in open_options if x.get('low') is not None]
        highs=[x['high'] for x in open_options if x.get('high') is not None]
        course_bounds=((max(lows) if lows else None),(max(highs) if highs else None)) if (lows or highs) else None
        # None, not 0: with nothing entered yet the overall minimum is unanswered,
        # and passing 0 made it read as a failed requirement on a blank calculator.
        pass_ok,rule_results=_evaluate_pass_rules(analysis,row_map,official_grade,
                                                  records=records,course_bounds=course_bounds)
        official_status='INCOMPLETE' if official_grade is None else ('PASS' if pass_ok else 'FAIL')
        # Solve required final for every option by binary search, respecting all pass rules.
        required=[]
        for opt in options:
            found=None
            for step in range(0,1001):
                fs=step/10
                ev=_evaluate_option(opt,row_map,final_override=fs,analysis=analysis)
                if not ev['eligible']: continue
                # Missing final is satisfied by override; other missing inputs still block calculation.
                # The override satisfies exactly one component, so only that
                # one's "is not entered" message may be ignored here. Matching
                # the words "final exam" also swallowed a missing "Final Lab
                # Exam" and solved a target the student could not reach.
                option_final=ev.get('final_source')
                nonfinal_missing=[m for m in ev['missing']
                                  if not (option_final and m.startswith(f'{option_final} '))]
                if nonfinal_missing: continue
                pass_rules,_=_evaluate_pass_rules(analysis,row_map,ev['grade'],final_override=fs,
                                                  records=records)
                if ev['grade']>=target and pass_rules:
                    found=fs; break
            required.append({'option_name':opt.get('option_name'),'required_final':found,'eligible_now':_evaluate_option(opt,row_map,final_override=100,analysis=analysis)['eligible']})
        possible=[x for x in required if x['required_final'] is not None]
        best_required=min(possible,key=lambda x:x['required_final']) if possible else None
        decorated=_decorate_grade_result(user_id,analysis,official_grade)
        if official_grade is not None and not decorated['course_letter_rules_passed']:
            official_status='FAIL'
        if official_status=='FAIL':
            decorated['letter_grade']=_fail_letter(user_id)
        return {
            'mode':'multiple_options','target':target,'target_label':aim['label'],'target_saved':aim['saved'],'target_letter':aim['letter'],'options':evaluated,'best_option':best,
            'official_grade':official_grade,'official_status':official_status,'pass_rules':rule_results,
            'required_final_by_option':required,'best_required_final':best_required,
            'pass_mark':float(analysis.get('pass_mark') or (profile.pass_mark if profile else 50)),
            'final_minimum':analysis.get('final_minimum', profile.final_minimum if profile else None),
            **extra,**decorated,
        }, None
    # Single fixed scheme.
    # The denominator is the BASE scheme -- every weighted row except a bonus.
    # Dividing by base+bonus was wrong three separate ways on the same outline:
    # a student perfect on all seven graded components of BIOL 1103 who declined
    # the 2% bonus was shown 97.09% rather than 100%, so optional work he never
    # had to do cost him marks; a student who earned it in full was shown 100
    # while _evaluate_option -- which sums points without normalising -- said
    # 103, so the two paths disagreed about the same student; and an unmarked
    # bonus row kept `remaining` above zero for ever, which left official_grade
    # None and the whole result panel stuck on INCOMPLETE. A bonus is additive:
    # it belongs in the numerator only.
    scheme_total=sum(max(0.0,float(r.weight or 0)) for r in rows if not _is_bonus_row(r)) or float(analysis.get('total_weight') or 100)
    earned=0.0; completed_weight=0.0; base_completed=0.0
    # Separate the final from all other work. Current standing uses every saved
    # mark, but the What-do-I-need solver intentionally ignores a saved final
    # so students can run a hypothetical target at any time.
    nonfinal_earned=0.0; nonfinal_completed_weight=0.0
    # Decided once, up front. Testing each row against a regex made every row
    # containing the word "final" the final exam -- see _pick_final_row.
    final_row=_pick_final_row(rows)
    for r in rows:
        is_final=(r is final_row)
        if r.score is not None and r.weight>0:
            contribution=(_row_percent(r)/100)*float(r.weight)
            is_bonus=_is_bonus_row(r)
            # Earned bonus points count towards the mark and towards what is
            # still needed on the final; bonus WEIGHT never counts towards how
            # much of the course is outstanding, because none of it is owed.
            earned+=contribution; completed_weight+=float(r.weight)
            if not is_bonus: base_completed+=float(r.weight)
            if not is_final:
                nonfinal_earned+=contribution
                if not is_bonus: nonfinal_completed_weight+=float(r.weight)
    remaining=max(0.0,scheme_total-base_completed); normalized_target=target/100*scheme_total
    needed_average=None if remaining<=0 else (normalized_target-earned)/remaining*100
    current_on_completed=earned/base_completed*100 if base_completed else 0
    official_grade=earned/scheme_total*100 if remaining<=0 and scheme_total else None
    course_bounds=((earned/scheme_total*100,(earned+remaining)/scheme_total*100)
                   if scheme_total else None)
    pass_ok,rule_results=_evaluate_pass_rules(analysis,row_map,official_grade,
                                              records=records,course_bounds=course_bounds)
    required_final=None; max_with_perfect_final=None
    if final_row and final_row.weight>0:
        other_unfinished=max(0.0, scheme_total - nonfinal_completed_weight - float(final_row.weight))
        assumed=max(0.0,min(100.0,float(assumed_other_average or 100)))
        # Where the course lands if the final is perfect. Without this the panel
        # had no way to say a target is unreachable and printed "you need
        # 158.33% on the final exam" -- arithmetically the right answer to the
        # wrong question, and it reads as the page being broken.
        if scheme_total:
            max_with_perfect_final=(nonfinal_earned+(assumed/100)*other_unfinished
                                    +float(final_row.weight))/scheme_total*100
        required_final=(normalized_target-nonfinal_earned-(assumed/100)*other_unfinished)/float(final_row.weight)*100
        final_min=analysis.get('final_minimum',profile.final_minimum if profile else None)
        if final_min is not None: required_final=max(required_final,float(final_min))
    decorated=_decorate_grade_result(user_id,analysis,official_grade)
    official_status='INCOMPLETE' if official_grade is None else ('PASS' if pass_ok and decorated['course_letter_rules_passed'] else 'FAIL')
    if official_status=='FAIL':
        decorated['letter_grade']=_fail_letter(user_id)
    return {'mode':'single_scheme','target':target,'final_source':(final_row.name if final_row else ''),'target_label':aim['label'],'target_saved':aim['saved'],'target_letter':aim['letter'],'official_grade':official_grade,'official_status':official_status,'pass_rules':rule_results,'earned_course_points':round(earned,2),
            # `base_completed`, not `completed_weight`: a bonus adds points and
            # is never a denominator, and the number PRINTED as the denominator
            # has to be the one `current_on_completed` was actually divided by.
            # Reporting 105 beside a figure computed over 100 is the app
            # disagreeing with itself in the space of one card.
            'completed_weight':round(completed_weight if GRADE_RULES_LEGACY else base_completed,2),
            'completed_weight_with_bonus':round(completed_weight,2),'remaining_weight':round(remaining,2),'current_on_completed':round(current_on_completed,2),'needed_average':None if needed_average is None else round(needed_average,2),'required_final':None if required_final is None else round(required_final,2),'max_with_perfect_final':None if max_with_perfect_final is None else round(max_with_perfect_final,2),'best_possible':round((earned+remaining)/scheme_total*100,2) if scheme_total else 0,'worst_possible':round(earned/scheme_total*100,2) if scheme_total else 0,**extra,**decorated}, None


@app.route("/api/course/<course_code>/grade-outcomes", methods=["POST"])
@login_required
def grade_outcomes(course_code):
    course=_normalize_course_code(course_code)
    data=request.get_json(silent=True) or {}
    # Absent means "whatever this course is aimed at", not 50 -- the panel asks
    # this on load, before the student has typed anything into the target box.
    raw=data.get('target')
    if raw is None or raw=='': target=None
    else:
        try: target=max(0.0,min(100.0,float(raw)))
        except (TypeError,ValueError): return jsonify({'error':'Enter a valid target percentage.'}),400
    try: assumed=max(0.0,min(100.0,float(data.get('assumed_other_average',100))))
    except (TypeError,ValueError): assumed=100.0
    result,error=_compute_official_result(current_user.id,course,target=target,assumed_other_average=assumed)
    if error:
        message,status,confirmation_required=error
        payload={'error':message}
        if confirmation_required: payload['confirmation_required']=True
        return jsonify(payload),status
    return jsonify(result)


@app.route("/api/course/<course_code>/what-if", methods=["POST"])
@login_required
def course_what_if(course_code):
    """"Suppose I get 62 on the final" -- answered, and never written down.

    Until this existed the only way to ask was to TYPE the mark into the grade
    sheet, which saves as you type. So a student trying a number either
    remembered to clear it or left Nexora reporting a grade built on work they
    have not done -- on every screen, including the dashboard card and the
    study planner, for the rest of term. The feature is the restraint: the
    same engine, the same rules, and nothing persisted.

    POST because it carries a body and is not cacheable; it writes nothing, so
    there is no `requires_active` on it either -- an expired account keeps
    reading what it already has, and this reads.

    No `ai_limit`: no model runs. It is `_compute_official_result` over a
    different set of numbers, which is a database read and some arithmetic.
    """
    course = _normalize_course_code(course_code)
    data = request.get_json(silent=True) or {}
    overrides, problem = _what_if_overrides(data.get("marks") or [])
    if problem:
        return jsonify({"error": problem}), 400
    if not overrides:
        return jsonify({"error": "Pick at least one mark to try."}), 400
    raw = data.get("target")
    if raw is None or raw == "":
        target = None
    else:
        try:
            target = max(0.0, min(100.0, float(raw)))
        except (TypeError, ValueError):
            return jsonify({"error": "Enter a valid target percentage."}), 400
    result, error = _compute_official_result(current_user.id, course, target=target,
                                             hypothetical=overrides)
    if error:
        message, status, confirmation_required = error
        payload = {"error": message}
        if confirmation_required:
            payload["confirmation_required"] = True
        return jsonify(payload), status
    # The caller is told what Nexora actually assumed, not only what it
    # concluded. A misread input would otherwise look exactly like a
    # surprising answer -- the reason `/api/study-plan/ask` returns
    # `understood` and the calendar's image reader returns what it read.
    result["hypothetical"] = True
    result["assumed"] = [{"component": edit.get("name") or key,
                          "score": edit.get("score"),
                          "max": edit.get("max_score"),
                          "missed": edit.get("missed")}
                         for key, edit in overrides.items()]
    return jsonify(result)


@app.route("/api/course/<course_code>/target", methods=["GET", "POST", "DELETE"])
@login_required
def course_target(course_code):
    """Read, set or clear the mark a course is aimed at.

    A letter is resolved against the student's OWN saved scale, never a
    hardcoded table -- `_target_from_question`'s rule, and the reason
    `GRADING_SCALE_PRESETS` reuses `DEFAULT_GRADING_SCALE` rather than
    restating it. A university whose A starts at 80 must not have its students
    aimed at someone else's 85.

    The PERCENTAGE is what gets stored. Keeping only the letter would let a
    later edit to the scale move every target the student had set, without
    them touching one.
    """
    course = _normalize_course_code(course_code)
    if not course or course == "OTHER":
        return jsonify({"error": "Pick a course first."}), 400

    row = CourseTarget.query.filter_by(user_id=current_user.id, course_full=course).first()

    if request.method == "DELETE":
        if row:
            db.session.delete(row)
            db.session.commit()
        return jsonify({"ok": True, **_course_target(current_user.id, course)})

    if request.method == "GET":
        return jsonify(_course_target(current_user.id, course))

    data = request.get_json(silent=True) or {}
    letter = str(data.get("letter") or "").strip()
    value = None
    if letter:
        scale = _get_user_grading_scale(current_user.id)
        band = next((b for b in (scale.get("scale") or [])
                     if str(b.get("letter") or "").strip().upper() == letter.upper()), None)
        if not band:
            return jsonify({"error": f"{letter} is not a grade on your saved scale."}), 400
        value = float(band["minimum"])
        letter = str(band.get("letter") or "").strip()
    else:
        try:
            value = float(data.get("target"))
        except (TypeError, ValueError):
            return jsonify({"error": "Enter a target percentage, or pick a letter grade."}), 400
        if not (0 <= value <= 100):
            return jsonify({"error": "A target has to be between 0 and 100."}), 400

    if row is None:
        row = CourseTarget(id=uuid4().hex, user_id=current_user.id, course_full=course)
        db.session.add(row)
    row.target = value
    row.letter = letter[:4]
    row.updated_at = datetime.utcnow()
    db.session.commit()
    return jsonify({"ok": True, **_course_target(current_user.id, course)})


# Words that mean "the mark I am aiming for" rather than "a mark I already
# have". "What do I need to get 80" is a target; "I got 80 on the midterm" is
# not, and answering the second as though it were the first would hand a
# student the wrong number with a straight face.
_TARGET_CUE = re.compile(
    r"(?:need|needed|require[sd]?|get|getting|achieve|score|earn|end\s+up\s+with|"
    r"finish\s+with|aiming\s+for|target|to\s+reach|for\s+an?)\b[^.?!]{0,40}?$",
    re.I)
_PASS_CUE = re.compile(r"\b(pass|passing|not\s+fail|avoid\s+failing)\b", re.I)


def _target_from_question(user_id, question, analysis):
    """What mark the student is asking about, read out of their own words.

    The model is never allowed to do grade arithmetic -- see `ask_course_ai` --
    so the only way it can answer "what do I need for a B+" is to be handed
    numbers that were computed FOR a B+. `_compute_official_result` takes a
    target and does that maths already; all that was missing was reading the
    target out of the sentence, which is a job for a regex and not for a model.
    Before this, every question was answered with the numbers for a bare pass,
    so "what do I need to get 80" got the mark needed for 50 -- confidently,
    and with the app's own arithmetic behind it.

    Deterministic on purpose. A model reading "85" as "58" once in a hundred
    times is a student planning a term around a number nobody checked.

    Returns {"target", "label", "basis"} or None when the question names no
    mark, in which case the caller keeps the pass-mark default.
    """
    text = str(question or "")
    if not text.strip():
        return None

    # 1. An explicit percentage, but only where the sentence is asking FOR it.
    for match in re.finditer(r"(\d{1,3}(?:\.\d+)?)\s*(%|percent)?", text):
        try:
            value = float(match.group(1))
        except (TypeError, ValueError):
            continue
        if not (0 <= value <= 100):
            continue
        before = text[:match.start()]
        # A number glued to letters is a course code (SYSC2004), not a mark.
        if before[-1:].isalpha():
            continue
        # A percent sign is NOT enough on its own: "is the final worth 40%" is a
        # question about a weight, and answering it with the numbers needed to
        # finish on 40 would be a confident non-sequitur. The sentence has to be
        # asking FOR the mark.
        if _TARGET_CUE.search(before):
            return {"target": value, "label": f"{value:g}%", "basis": "the mark you named"}

    # 2. A letter grade, matched against the student's OWN scale. Uppercase as
    #    written, so the "a" in "what do I need" is never read as an A.
    profile = _get_user_grading_scale(user_id)
    bands = sorted(profile.get("scale") or [], key=lambda b: -len(str(b.get("letter") or "")))
    for band in bands:
        letter = str(band.get("letter") or "").strip()
        if not letter or letter.upper() == "F":
            continue
        if re.search(r"(?<![A-Za-z0-9+-])" + re.escape(letter) + r"(?![A-Za-z0-9+-])", text):
            return {"target": float(band["minimum"]),
                    "label": f"{letter} ({band['minimum']:g}%)",
                    "basis": "your saved grading scale"}

    # 3. Passing, which is the course's own pass mark when the outline gave one.
    if _PASS_CUE.search(text):
        mark = analysis.get("pass_mark")
        try:
            value = float(mark)
        except (TypeError, ValueError):
            value = 50.0
        return {"target": value, "label": f"a pass ({value:g}%)", "basis": "this course's pass mark"}

    return None


def _verify_quote_in_source(quote, source_text):
    """True only if `quote` actually appears verbatim (modulo whitespace) in
    `source_text`. A citation the AI could not have really pulled from the
    outline is worse than no citation -- it looks trustworthy while being
    fabricated. Every citation returned to the student passes this check."""
    def norm(s):
        return re.sub(r'\s+',' ',str(s or '')).strip().lower()
    q=norm(quote)
    if len(q)<6:
        return False
    return q in norm(source_text)


@app.route('/api/course/<course_code>/ask', methods=['POST'])
@ai_limit
@login_required
@requires_active
def ask_course_ai(course_code):
    """Ask Nexora: a grounded, last-resort backup for when a student has a
    question the outline-review UI doesn't answer, or a grading-policy edge
    case they want double-checked in plain language.

    This is deliberately NOT a general chatbot. It only answers from two
    sources: the exact text of the uploaded outline, and the same official
    grade/pass-rule numbers the calculator itself already computed via
    _compute_official_result -- it is never allowed to invent a rule that
    isn't in the outline or do its own grade math. Every text claim must
    come with a verbatim quote that gets checked against the real outline
    text server-side before it's shown; a claim that can't be verified is
    marked unverified rather than presented as fact.
    """
    course=_normalize_course_code(course_code)
    data=request.get_json(silent=True) or {}
    question=str(data.get('question') or '').strip()
    if not question:
        return jsonify({'error':'Ask a question first.'}),400
    if len(question)>2000:
        return jsonify({'error':'Keep your question under 2000 characters.'}),400

    profile=CourseOutlineProfile.query.filter_by(user_id=current_user.id,course_full=course).first()
    # The row the profile was built from, not whatever carries the outline
    # content_type. Every factual claim in the answer has to be quoted and the
    # quote verified against THIS text, so reading a different document than
    # the one that produced the numbers is the one way to make a verified
    # citation meaningless.
    row=_outline_row_for(current_user.id,course,profile)
    outline_text=_sanitize_extracted_text(row.content_text) if row and row.content_text else ''

    try: analysis=json.loads(profile.grading_json or '{}') if profile else {}
    except Exception: analysis={}

    if not outline_text and not analysis:
        return jsonify({'error':"Upload and analyze this course's outline first — Nexora has nothing to answer from yet."}),409

    # "What do I need for a B+" can only be answered with numbers computed FOR
    # a B+. The model must never do the arithmetic, so the target is read out
    # of the question here and handed to the engine that already owns it.
    asked = _target_from_question(current_user.id, question, analysis)
    # None, not 50: a question that names no mark is answered against whatever
    # the course is aimed at. "What do I need?" from a student holding a B+ was
    # being answered with the numbers for a bare pass, which is the right
    # answer to a question they did not ask.
    official_result,official_error=_compute_official_result(
        current_user.id, course, target=asked['target'] if asked else None)
    official_summary=official_result if not official_error else None

    excerpt=_outline_relevant_excerpt(outline_text) if outline_text else ''
    # Also give the model the confirmed structured policy (components, pass
    # rules, grading options) -- the outline text can be long and noisy, and
    # this is the exact same data the confirmation UI already showed the
    # student, so citing it is at least as trustworthy as citing raw text.
    policy_summary={
        'components':analysis.get('components') or [],
        'pass_rules':analysis.get('pass_rules') or [],
        'grading_options':analysis.get('grading_options') or [],
        'pass_mark':analysis.get('pass_mark'),
        'confirmed':bool(analysis.get('confirmed')),
    }

    answer_schema={
        "answer":"",
        "citations":[{"quote":""}],
        "confidence":"high|medium|low",
        "recommend_professor":False,
        "not_covered":False,
    }
    system_prompt=(
        "You are Ask Nexora, a grounded backup assistant for a university course-outline "
        "and grade calculator app. You are the LAST RESORT a student reaches for when the "
        "app's own structured outline review didn't cover their question -- getting this "
        "wrong can make a student think they're passing when they aren't, so you must be "
        "conservative, never guess, and never state anything as fact unless it is directly "
        "supported by what you were given. You have exactly two sources of truth: (1) the "
        "raw outline text excerpt, and (2) the pre-computed grade/pass-rule numbers, which "
        "were already calculated by the app's own grading engine -- you must reuse those "
        "numbers exactly and NEVER perform your own grade math or invent a percentage. If "
        "the student asks something the outline doesn't address, or that depends on "
        "information you were not given, set not_covered=true and tell them plainly to "
        "confirm with their professor or TA rather than guessing. Every factual claim about "
        "a policy or rule must be backed by an exact, verbatim quote from the outline text "
        "in `citations` -- do not paraphrase into a citation, quote the literal text. If a "
        "claim is grounded in the pre-computed numbers instead of outline text, don't "
        "fabricate a text quote for it -- leave citations for that claim empty and say so in "
        "the answer. Set confidence to 'low' whenever you are the least bit unsure, and set "
        "recommend_professor=true for anything grade-critical or ambiguous, even if you "
        "answered it. Return strict JSON matching this schema:\n"+json.dumps(answer_schema,indent=2)
    )
    user_prompt=(
        f"Student's question about {course}: {question}\n\n"
        + (f"The numbers below were computed for a target of {asked['label']}, taken from "
           f"{asked['basis']}. `required_final` is the mark needed on the final exam to reach "
           f"exactly that, and `max_with_perfect_final` is the best possible finish even with "
           f"100% on the final. If max_with_perfect_final is below the target, say plainly "
           f"that it is out of reach and give that best possible figure.\n\n"
           if asked else
           "The student named no particular mark, so the numbers below are for a bare pass.\n\n")
        + "=== PRE-COMPUTED OFFICIAL GRADE RESULT (already calculated by the app's grading "
        "engine -- reuse these numbers exactly, never recompute) ===\n"
        +(json.dumps(official_summary,ensure_ascii=False,indent=2) if official_summary else "Not available yet (outline not confirmed, or no grades entered).")
        +"\n\n=== CONFIRMED STRUCTURED GRADING POLICY ===\n"
        +json.dumps(policy_summary,ensure_ascii=False,indent=2)
        +"\n\n=== RAW OUTLINE TEXT EXCERPT (only source for anything not covered above; quote "
        "it verbatim for citations) ===\n"
        +(excerpt or "No outline text available.")
    )
    try:
        raw=_gemini_json(system_prompt,user_prompt,3000,0.1)
    except Exception as exc:
        app.logger.exception('Ask Nexora failed for %s: %s',course,exc)
        return jsonify({'error':"Nexora couldn't reach the AI right now. Try again in a moment, or double check with your professor in the meantime."}),502

    if not isinstance(raw,dict):
        return jsonify({'error':'Nexora could not produce an answer. Try rephrasing your question.'}),502
    answer=str(raw.get('answer') or '').strip()[:4000]
    if not answer:
        return jsonify({'error':'Nexora could not produce an answer. Try rephrasing your question.'}),502
    raw_citations=[str(c.get('quote') or '').strip() for c in (raw.get('citations') or []) if isinstance(c,dict) and c.get('quote')]
    verified=[q[:500] for q in raw_citations if _verify_quote_in_source(q,outline_text)]
    unverified_count=len(raw_citations)-len(verified)
    confidence=str(raw.get('confidence') or 'low').strip().lower()
    if confidence not in {'high','medium','low'}: confidence='low'
    # A citation the model claimed but that doesn't actually appear in the
    # outline is a signal the answer may be partly fabricated -- never let
    # that pass as high/medium confidence even if the model said otherwise.
    if unverified_count>0 and confidence!='low':
        confidence='low'
    return jsonify({
        'answer':answer,
        'citations':verified,
        'unverified_citation_count':unverified_count,
        'confidence':confidence,
        'recommend_professor':bool(raw.get('recommend_professor')) or confidence=='low',
        'not_covered':bool(raw.get('not_covered')),
        # What Nexora understood the question to be asking for, shown on the
        # page. A misread target is the one failure here that would look
        # completely authoritative, so it is never invisible -- the same reason
        # /api/study-plan/ask returns `understood`.
        # With no mark named in the sentence, the answer was still built
        # against a target -- the course's saved one -- and saying nothing
        # there reads as "a pass", which it may not be.
        'asked_about':asked['label'] if asked
            else ((official_summary or {}).get('target_label') or ''
                  if (official_summary or {}).get('target_saved') else ''),
        'asked_basis':asked['basis'] if asked
            else ('the target you set for this course'
                  if (official_summary or {}).get('target_saved') else ''),
        # The numbers the answer was built from, so the student can check the
        # sentence against the arithmetic rather than taking prose on trust.
        'numbers':{
            'target':official_summary.get('target') if official_summary else None,
            'official_grade':official_summary.get('official_grade') if official_summary else None,
            'required_final':official_summary.get('required_final') if official_summary else None,
            'max_with_perfect_final':official_summary.get('max_with_perfect_final') if official_summary else None,
        } if official_summary else None,
    })


@app.route('/api/course/<course_code>/outline/upload', methods=['POST'])
@ai_limit
@login_required
@requires_active
def upload_course_outline(course_code):
    course=_normalize_course_code(course_code)
    uploads=request.files.getlist('files') or request.files.getlist('file')
    uploads=[u for u in uploads if u and u.filename]
    # Pasted text takes the same road as an uploaded file. It used to go to the
    # generic analyzer instead, which keeps nothing: on the grade calculator a
    # student picked a course, pasted their outline, watched the components
    # appear -- and then vanish, as the page re-read the (empty) saved copy.
    # Storing it here means the analyze route, the confirm step, the official
    # result and Ask all find it, exactly as they would an upload.
    pasted=''
    if not uploads:
        body=request.get_json(silent=True) or {}
        pasted=_sanitize_extracted_text(str(body.get('text') or ''))
        if not pasted:
            return jsonify({'error':'Choose one or more outline files or screenshots, or paste the outline text.'}),400
        if len(pasted)<200:
            return jsonify({'error':'That is too short to be a course outline. Paste the grading section at least.'}),422
    if len(uploads)>8:
        return jsonify({'error':'Upload at most 8 screenshots/pages at once.'}),400
    extracted_parts=[]; hashes=[]; total_size=0; names=[]
    if pasted:
        names=['Pasted course outline']
        hashes=[hashlib.sha256(pasted.encode('utf-8')).hexdigest()]
        total_size=len(pasted.encode('utf-8'))
        extracted_parts=[pasted]
    try:
        for index,upload in enumerate(uploads,1):
            filename, extracted, file_hash, size=_extract_uploaded_course_file(upload)
            extracted=_sanitize_extracted_text(extracted)
            if not extracted:
                raise ValueError(f'Nexora could not read visible text from {filename}. Try a clearer screenshot.')
            names.append(filename); hashes.append(file_hash); total_size+=size
            extracted_parts.append(f'\n===== UPLOAD {index}: {filename} =====\n{extracted}')
    except ValueError as exc:
        app.logger.warning('Course outline upload extraction failed: %s', exc)
        return jsonify({'error':str(exc)}),422
    except Exception:
        app.logger.exception('Course outline upload failed')
        return jsonify({'error':'Nexora could not read one of these outline files.'}),422
    combined=_sanitize_extracted_text('\n'.join(extracted_parts))
    combined_hash=hashlib.sha256(':'.join(hashes).encode()).hexdigest()
    source_uid='manual-outline:'+hashlib.sha256(f'{current_user.id}:{course}:{combined_hash}'.encode()).hexdigest()[:40]
    row=CourseContent.query.filter_by(user_id=current_user.id,course_full=course,source_uid=source_uid).first()
    if not row:
        row=CourseContent(id=uuid4().hex,user_id=current_user.id,course_full=course,source_uid=source_uid)
        db.session.add(row)
    row.title=names[0] if len(names)==1 else f'{len(names)} outline screenshots/pages'
    row.content_type='outline'; row.source_url=''; row.module_name='Uploaded Course Outline'; row.content_text=combined
    row.content_hash=_content_payload_hash({'title':row.title,'content_type':'outline','source_url':'','content_text':combined,'module_name':'Uploaded Course Outline','published_at':''})
    row.updated_at=datetime.utcnow(); db.session.commit()
    return jsonify({'ok':True,'source_uid':source_uid,'title':row.title,'characters':len(combined),'file_size':total_size,'files':names})


@app.route('/api/course/<course_code>/material/upload', methods=['POST'])
@login_required
@requires_active
# `_extract_uploaded_course_file` calls Gemini Vision for an image whenever
# local OCR is missing or thin -- and Render ships no Tesseract binary, so in
# production EVERY image upload is a Gemini call. This route had no AI limit at
# all, leaving it bounded only by the global 600/hour, which is the whole free
# key's quota taken by one account. CLAUDE.md's claim that `AI_LIMIT` guards
# every Gemini-backed route was false here and on /api/sync/process-content.
@ai_limit
def upload_course_material(course_code):
    course=_normalize_course_code(course_code)
    upload=request.files.get('file')
    if not upload or not upload.filename:
        return jsonify({'error':'Choose a supported lecture file.'}),400
    try:
        filename, extracted, file_hash, size=_extract_uploaded_course_file(upload)
        extracted=_sanitize_extracted_text(extracted)
    except ValueError as exc:
        app.logger.warning('Course material upload extraction failed: %s', exc)
        return jsonify({'error':str(exc)}),422
    except Exception:
        app.logger.exception('Course material upload failed')
        return jsonify({'error':'Nexora could not read this file.'}),422
    source_uid='manual-material:'+hashlib.sha256(f'{current_user.id}:{course}:{file_hash}'.encode()).hexdigest()[:40]
    row=CourseContent.query.filter_by(user_id=current_user.id,course_full=course,source_uid=source_uid).first()
    if not row:
        row=CourseContent(id=uuid4().hex,user_id=current_user.id,course_full=course,source_uid=source_uid)
        db.session.add(row)
    row.title=filename; row.content_type='lecture'; row.source_url=''; row.module_name='Uploaded Material'; row.content_text=extracted
    row.content_hash=_content_payload_hash({'title':filename,'content_type':'lecture','source_url':'','content_text':extracted,'module_name':'Uploaded Material','published_at':''})
    row.updated_at=datetime.utcnow(); db.session.commit()
    return jsonify({'ok':True,'source_uid':source_uid,'title':filename,'characters':len(extracted),'file_size':size})



def _outline_relevant_excerpt(text_value, max_chars=90000):
    """Keep the grading/evaluation passages and their nearby context.

    Full outlines are noisy. This extractor preserves every percentage-bearing
    paragraph plus surrounding headings, pass/fail language, and alternative
    scheme wording so Gemini sees the evidence most likely to affect grades.
    """
    text=_sanitize_extracted_text(text_value)
    if len(text)<=max_chars:
        return text
    lines=text.splitlines()
    keys=re.compile(r"(?:assessment|evaluation|grading|grade distribution|marking|weight|final exam|midterm|test|quiz|lab|assignment|tutorial|attendance|pass|fail|prerequisite|scheme|option|best|drop|replace|reweight|bonus|minimum|at least|must obtain|must achieve)",re.I)
    selected=set()
    for i,line in enumerate(lines):
        if keys.search(line) or re.search(r"\b\d+(?:\.\d+)?\s*%",line):
            for j in range(max(0,i-3),min(len(lines),i+5)):
                selected.add(j)
    excerpt='\n'.join(lines[i] for i in sorted(selected))
    return excerpt[:max_chars] if excerpt.strip() else text[:max_chars]


def _outline_model_validation(model):
    """Return deterministic issues for a compiled grading policy."""
    issues=[]
    if not isinstance(model,dict):
        return ['The model is not an object.']
    components=model.get('components') or []
    options=model.get('grading_options') or []
    def _bonus_weight(comps):
        return sum(float(c.get('weight') or 0) for c in comps if isinstance(c,dict) and
                   re.search(r'bonus|extra\s*credit', f"{c.get('name') or ''} {c.get('category') or ''}", re.I))
    def _check_total(label, comps):
        if not comps:
            issues.append(f'{label} has no components.')
            return
        total=sum(float(c.get('weight') or 0) for c in comps if isinstance(c,dict))
        if total < 99.0:
            issues.append(f'{label} totals {total:.2f}%, not 100% — some weight appears to be missing.')
            return
        if total > 101.0:
            # A scheme can legitimately total more than 100% when it includes
            # bonus/extra-credit weight on top of the base 100% (e.g. an outline
            # that lists "Bonus: Class Participation ... 4%" alongside components
            # that already sum to 100%). Only flag the excess if bonus weight
            # doesn't account for it.
            base_total = total - _bonus_weight(comps)
            if not (99.0 <= base_total <= 101.0):
                issues.append(f'{label} totals {total:.2f}%, not 100% (base weight excluding any bonus components is {base_total:.2f}%).')
    if options:
        names=[]
        for idx,opt in enumerate(options,1):
            oname=str(opt.get('option_name') or f'Option {idx}')
            names.append(oname)
            _check_total(oname, opt.get('components') or [])
        for policy in model.get('scheme_policies') or []:
            if not isinstance(policy,dict): continue
            for key in ('source_option','target_option'):
                ref=str(policy.get(key) or '')
                if ref and not any(ref.lower()==n.lower() for n in names):
                    issues.append(f'Scheme policy references unknown option: {ref}.')
    elif components:
        _check_total('Component weights', components)
    else:
        issues.append('No grading components were detected.')
    known=[]
    for c in components:
        if isinstance(c,dict): known.append(str(c.get('name') or '').lower())
    for opt in options:
        for c in opt.get('components') or []:
            if isinstance(c,dict): known.append(str(c.get('name') or c.get('source') or '').lower())
    for rule in model.get('pass_rules') or []:
        if not isinstance(rule,dict): continue
        refs=[]
        if rule.get('component'): refs.append(rule.get('component'))
        refs.extend(rule.get('components') or [])
        for ref in refs:
            refn=str(ref).lower()
            # A pass rule can legitimately reference a component using a
            # generic/singular form (e.g. "lab component", "assignment
            # component") when the actual schemes use the plural or a
            # differently-worded name (e.g. "Labs", "Assignments"). Strip
            # generic words before matching so these don't get falsely
            # flagged as referencing an unknown component.
            refn_stripped=re.sub(r'\b(component|components|category)\b','',refn).strip()
            refn_singular=re.sub(r's\b','',refn_stripped) if refn_stripped else refn_stripped
            candidates={c for c in (refn, refn_stripped, refn_singular) if c}
            if refn and not any(any(c in x or x in c for c in candidates) for x in known if x):
                issues.append(f'Pass rule references a component not found in the schemes: {ref}.')
    return list(dict.fromkeys(issues))


def _high_accuracy_outline_analysis(course, outline_text, scale_profile, schema):
    """Three-stage outline compiler: facts -> executable policy -> adversarial audit.

    This deliberately costs more than a single Gemini call, but greatly reduces
    silent omissions and invented rules. It still cannot guarantee perfect
    interpretation, so unresolved disagreements are surfaced for confirmation.
    """
    excerpt = _outline_relevant_excerpt(outline_text)
    scale = json.dumps(scale_profile.get("scale") or [], ensure_ascii=False)
    fact_schema = {
        "evidence": [{"fact": "", "quote": "", "location": ""}],
        "components": [{"name": "", "weight": 0, "evidence_quote": ""}],
        "alternative_schemes": [],
        "minimum_requirements": [],
        "selection_or_reweight_rules": [],
        "letter_grade_rules": [],
        "missing_or_ambiguous_information": [],
    }
    facts_prompt = (
        f"Extract grading facts from the complete evidence for {course}. "
        "Do not calculate or infer unstated rules. Every extracted fact must "
        "include a short exact evidence quote. Return strict JSON matching:\n"
        + json.dumps(fact_schema, ensure_ascii=False, indent=2)
        + "\nUniversity grading scale (confirmed by student):\n"
        + scale
        + "\nCOURSE OUTLINE EVIDENCE:\n"
        + excerpt
    )
    models_used = []
    facts = _gemini_json(
        "You are a forensic academic-policy fact extractor. Never invent missing information.",
        facts_prompt,
        6000,
        0.0,
        reasoning=True,
        used_model=models_used,
    )
    compile_prompt = (
        "Compile the extracted facts into an executable grading policy. Use only facts "
        "supported by the evidence. Represent alternative schemes separately; best/drop/"
        "replacement rules as selection_rules; aggregate theory/lab rules as derived_components; "
        "scheme eligibility as scheme_policies; prerequisite letter rules separately from "
        "course-pass rules. Return strict JSON matching this schema:\n"
        + json.dumps(schema, ensure_ascii=False, indent=2)
        # These rules were built by the route and thrown away, so the compiler
        # worked from the schema alone and had never been told to drop bonus
        # marks or to keep a prerequisite letter rule out of the pass rules.
        + "\n\n" + _outline_extraction_rules()
        + "\nCONFIRMED UNIVERSITY SCALE:\n"
        + scale
        + "\nEXTRACTED FACTS:\n"
        + json.dumps(facts, ensure_ascii=False)
        + "\nSOURCE EVIDENCE:\n"
        + excerpt
    )
    compiled = _gemini_json(
        "You are a grading-policy compiler. Produce executable JSON only.",
        compile_prompt,
        7000,
        0.0,
        reasoning=True,
        used_model=models_used,
    )
    audit_schema = {
        "approved": False,
        "missing_facts": [],
        "unsupported_claims": [],
        "incorrect_weights": [],
        "missed_conditions": [],
        "ambiguities": [],
        "corrected_model": schema,
        "confidence_score": 0,
    }
    audit_prompt = (
        "Audit this grading model adversarially against the source. Check every weight, "
        "pass rule, alternative scheme, conditional eligibility, best/drop/reweight policy, "
        "aggregate requirement, letter threshold, and prerequisite distinction. Correct the "
        "model only when the source clearly supports a correction. confidence_score MUST be "
        "an integer from 0 to 100 (a percentage, e.g. 96 for 96% confident) — never a 0-1 "
        "fraction. Return strict JSON matching:\n"
        + json.dumps(audit_schema, ensure_ascii=False, indent=2)
        # Audit against the same rules the compiler was given, so a bonus that
        # slipped through, or a prerequisite rule recorded as a course fail, is
        # caught here rather than shown to the student.
        + "\n\nTHE RULES THE MODEL WAS COMPILED AGAINST:\n" + _outline_extraction_rules()
        + "\nSOURCE:\n"
        + excerpt
        + "\nFACTS:\n"
        + json.dumps(facts, ensure_ascii=False)
        + "\nCOMPILED MODEL:\n"
        + json.dumps(compiled, ensure_ascii=False)
    )
    audit = _gemini_json(
        "You are an adversarial verifier of university grading policies. Be conservative.",
        audit_prompt,
        7000,
        0.0,
        reasoning=True,
        used_model=models_used,
    )
    final = (
        audit.get("corrected_model")
        if isinstance(audit, dict) and isinstance(audit.get("corrected_model"), dict)
        else compiled
    )
    final = _normalize_advanced_grading_model(final)
    deterministic = _outline_model_validation(final)
    # Deterministic validation already knows when the model is wrong (weights
    # that do not total 100%, scheme policies pointing at options that do not
    # exist). Reporting that to the student and stopping there wastes the most
    # reliable accuracy signal in the pipeline. Feed the concrete failures back
    # and let the verifier repair them -- keeping the result only when it is
    # actually better, so a repair attempt can never make the model worse.
    if deterministic:
        try:
            repair_prompt = (
                "Your compiled grading model failed deterministic validation. Fix ONLY these "
                "specific problems using the source evidence. Do not restructure anything that "
                "already validates, and do not invent facts the source does not support.\n"
                "VALIDATION FAILURES:\n"
                + json.dumps(deterministic, ensure_ascii=False, indent=2)
                + "\nCURRENT MODEL:\n"
                + json.dumps(final, ensure_ascii=False)
                + "\nSOURCE:\n"
                + excerpt
                + "\nReturn strict JSON matching:\n"
                + json.dumps(schema, ensure_ascii=False, indent=2)
            )
            repaired = _gemini_json(
                "You repair grading policies to satisfy deterministic validation without inventing facts.",
                repair_prompt,
                7000,
                0.0,
                reasoning=True,
                used_model=models_used,
            )
            if isinstance(repaired, dict):
                candidate = _normalize_advanced_grading_model(repaired)
                candidate_issues = _outline_model_validation(candidate)
                if len(candidate_issues) < len(deterministic):
                    final, deterministic = candidate, candidate_issues
        except Exception:
            # A failed repair leaves the original result untouched; whatever is
            # still unresolved surfaces as an ambiguity for the student below.
            pass
    # An outline that never states its weights must not come back with any.
    # See _scheme_is_uncorroborated: this is the one failure mode where the
    # model is both wrong and confident, so it is checked arithmetically
    # rather than asked for in the prompt.
    uncorroborated = _scheme_is_uncorroborated(final, excerpt)
    if uncorroborated:
        final["components"] = []
        final["grading_options"] = []
    # Contact details are checked against the outline's own words and filled
    # from it where the model left them blank. `excerpt` is what the model was
    # shown, so it is what the answer has to be corroborated against --
    # checking against the full document would pass a value the model could
    # not have read.
    final = _verify_contacts(final, excerpt)
    # And a scheme the outline grants only to a student who missed an
    # assessment is gated here, from the outline's own words. See
    # `_gate_conditional_transfers`: the model named one of these after the
    # arithmetic and left all four of its conditions out, so a student who
    # sat the midterm was shown a grade 6.9 points high.
    final = _gate_conditional_transfers(final, excerpt)

    def _clean_ambiguity_item(v):
        """The AI can report an ambiguity as a rich dict ({'topic':..,
        'description':..}) or a plain string. Keep dicts as dicts so the
        template can render them properly -- str()-ing a dict here would
        permanently bake Python's raw repr ("{'topic': 'X', ...}") into
        storage, which is unreadable and can never be cleaned up downstream.
        """
        if isinstance(v, dict):
            desc = v.get('description') or v.get('message') or v.get('detail')
            topic = v.get('topic') or v.get('title') or ''
            if desc:
                return {'topic': str(topic), 'description': str(desc)}
            parts = [str(x) for x in v.values() if x]
            joined = ' — '.join(parts)
            return joined.strip() or None
        text = str(v).strip()
        return text or None
    ambiguities = []
    for key in (
        "missing_facts",
        "unsupported_claims",
        "incorrect_weights",
        "missed_conditions",
        "ambiguities",
    ):
        vals = audit.get(key) if isinstance(audit, dict) else []
        if isinstance(vals, list):
            for v in vals:
                cleaned = _clean_ambiguity_item(v)
                if cleaned:
                    ambiguities.append(cleaned)
    ambiguities.extend(deterministic)
    if uncorroborated:
        ambiguities.append(
            "This outline does not state the weight of each assessment -- it says the "
            "weighting will be announced separately. Nexora has not guessed them. Add "
            "each weight yourself once your instructor gives them, and the grade "
            "calculator will work normally."
        )
    # The model chain falls back to flash tiers when a Pro model is not
    # available on this key. That silently lowers reasoning quality on the one
    # task where it matters most, so say so rather than hiding it.
    small_model_used = bool(models_used) and not any(
        "pro" in str(m).lower() for m in models_used)
    if small_model_used:
        # The operator half of this -- which model, which variable to set -- goes
        # to the log and /admin/health. A student cannot act on an environment
        # variable, and "needs your review" is a list of facts about their own
        # outline, not a place to file someone else's configuration.
        app.logger.warning(
            "CONFIG: outline analysed with %s because no Pro-tier Gemini model was available "
            "for this key. Accuracy on complex grading schemes is lower than usual; set "
            "GEMINI_REASONING_MODEL to a Pro model to restore it.", models_used[0])
        ambiguities.append(
            "This outline was read by a smaller model than usual, so the weights and rules "
            "below are worth checking more carefully than normal before you confirm them."
        )
    for v in (facts.get("missing_or_ambiguous_information") or []):
        cleaned = _clean_ambiguity_item(v)
        if cleaned:
            ambiguities.append(cleaned)
    # Dedupe even though some items are unhashable dicts.
    _seen_ambiguity_sigs = set()
    _deduped_ambiguities = []
    for item in ambiguities:
        sig = json.dumps(item, sort_keys=True) if isinstance(item, dict) else item
        if sig in _seen_ambiguity_sigs:
            continue
        _seen_ambiguity_sigs.add(sig)
        _deduped_ambiguities.append(item)
    final["ambiguities"] = _deduped_ambiguities
    try:
        score = float(audit.get("confidence_score") or 0)
    except Exception:
        score = 0
    # The audit prompt's schema example just shows `"confidence_score": 0`
    # with no unit specified, so the model sometimes returns a 0-1 fraction
    # (e.g. 0.96) instead of a 0-100 percentage. A fraction silently survives
    # the old max(0, min(100, score)) clamp unchanged, then gets displayed as
    # "1.0%" instead of "96%". Detect the fraction case and rescale it.
    if 0 < score <= 1:
        score = score * 100
    # ONE STATEMENT ABOUT TRUST. "Confidence 100% (high)" was printed directly
    # above "this outline was read by a smaller model than usual, so the
    # weights below are worth checking more carefully" -- two claims about the
    # same reading, contradicting each other, and the loud one was the wrong
    # one. Confidence is capped by the caveats rather than computed beside
    # them, so the badge can never out-rank the warning next to it.
    caveats = []
    if uncorroborated:
        # A refused scheme is not a confident reading, whatever the auditor
        # scored: nothing in the outline corroborated a single weight.
        caveats.append(("no stated weight could be corroborated", 40))
    if deterministic:
        # 89, not lower: a deterministic issue is a real discrepancy worth
        # reading, and it already read "medium" before this. Dropping it to
        # "low" would make the loudest badge the commonest one, which is how a
        # warning stops being read.
        caveats.append(("Nexora's own checks found something to review", 89))
    if small_model_used:
        caveats.append(("a smaller model than usual read it", 85))
    for _reason, cap in caveats:
        score = min(score, cap)
    final["confidence_score"] = max(0, min(100, score))
    final["confidence"] = (
        "high" if score >= 90 and not caveats else "medium" if score >= 70 else "low"
    )
    # So a page can say WHY the figure is what it is instead of printing a
    # number with nothing behind it.
    final["confidence_caveats"] = [reason for reason, _cap in caveats]
    final["verification"] = {
        "passes": 3,
        "auditor_approved": bool(audit.get("approved")) if isinstance(audit, dict) else False,
        "deterministic_issues": deterministic,
        "evidence_count": len(facts.get("evidence") or []) if isinstance(facts, dict) else 0,
    }
    final["accuracy_notice"] = (
        "AI interpretation cannot be guaranteed 100% accurate. Nexora used independent "
        "fact extraction, policy compilation, adversarial verification, and deterministic "
        "checks. Review and confirm every rule before relying on it."
    )
    return final


def _record_analysis_provenance(parsed, used_fallback, local_fast_path):
    """Say which checks actually ran for THIS policy, and never more.

    `course_workspace.html` printed one sentence unconditionally under every
    grading policy: "Nexora ran independent fact extraction, policy
    compilation, adversarial verification, and mathematical checks." It is
    true of the three-stage pipeline and of nothing else. The same sentence
    appeared over a policy produced by `_local_outline_analysis` -- the
    deterministic parser, with no model involved at all -- and over one the
    pipeline produced and then lost to the parser on the plausibility check.

    That is rule 3 at the sharpest point in the product. The policy panel is
    the one screen that asks a student to sign off on how their grade will be
    calculated, and a specific, confident, false claim about how carefully it
    was read is exactly what makes someone stop reading the rules underneath.

    `used_fallback` is the whole decision: whatever ran beforehand, it is True
    when the model the student is looking at came out of the deterministic
    parser. The pipeline sets its own `verification` and `accuracy_notice`
    (see `_high_accuracy_outline_analysis`), which were already correct and
    simply never rendered.
    """
    if not isinstance(parsed, dict):
        return parsed
    if not used_fallback:
        # The pipeline's own record. Only fill it in if it is somehow absent,
        # so this can never overwrite a truer answer with a vaguer one.
        parsed.setdefault("verification", {}).setdefault("method", "pipeline")
        parsed.setdefault("accuracy_notice", (
            "AI interpretation cannot be guaranteed 100% accurate. Nexora used "
            "independent fact extraction, policy compilation, adversarial "
            "verification, and deterministic checks. Review and confirm every "
            "rule before relying on it."))
        return parsed
    if local_fast_path:
        # The parser was confident enough that no Gemini call was made. Saying
        # so is worth more than it looks: this is the FAST path, taken for a
        # clean table, and a student told "no AI read this" and given a
        # correct scheme learns something true about when to check hardest.
        method, notice = "deterministic", (
            "Nexora read this outline with its built-in parser, which handles a "
            "clearly laid-out grading table. No AI model was involved. Check "
            "every component and rule below against your outline before "
            "confirming.")
    else:
        # Either the pipeline failed, or it answered and its components did not
        # look like a complete scheme, so the parser's answer was kept instead.
        # Both end in the same place for the student: what is on screen below
        # did not come from the verification passes.
        method, notice = "deterministic_fallback", (
            "The multi-pass AI verification did not produce a usable reading of "
            "this outline, so Nexora's built-in parser read it instead. The "
            "scheme below has had no AI cross-checking. Go through every "
            "component and rule carefully before confirming.")
    parsed["verification"] = {"passes": 0, "auditor_approved": False,
                              "method": method,
                              "deterministic_issues": [], "evidence_count": 0}
    parsed["accuracy_notice"] = notice
    return parsed


def _scheme_is_uncorroborated(model, source_text):
    """True when not one extracted weight appears as a number in the outline.

    The case this exists for: an outline that says the weighting "will be
    announced in class during the first week". The three-stage pipeline read
    the four assessment names, gave them plausible weights, and scored itself
    high confidence -- a fabricated grading scheme presented as fact. A student
    plans a term around that and never finds out it was invented.

    No prompt rule can be trusted to prevent this, because the failure is the
    model being confident. This is arithmetic instead: a real outline always
    states at least one of its weights verbatim.

    All-or-nothing on purpose. A single weight can legitimately be derived and
    never appear -- "4 assignments at 6% each" is a 24% component and the
    outline never writes 24 -- so dropping components individually would delete
    real ones. Only a scheme with no numeric support anywhere is refused.
    """
    components = [c for c in (model.get("components") or []) if isinstance(c, dict)]
    for option in (model.get("grading_options") or []):
        if isinstance(option, dict):
            components += [c for c in (option.get("components") or []) if isinstance(c, dict)]
    weights = []
    for comp in components:
        try:
            weight = float(comp.get("weight") or 0)
        except (TypeError, ValueError):
            continue
        if weight > 0:
            weights.append(weight)
    if not weights:
        return False
    tokens = re.findall(r"\d+(?:\.\d+)?", source_text or "")
    stated = {t for t in tokens}
    stated |= {t.rstrip("0").rstrip(".") for t in tokens if "." in t}
    values = []
    for t in tokens[:120]:            # bounded: outlines carry dates and room numbers too
        try:
            value = float(t)
        except ValueError:
            continue
        if value > 0 and value not in values:
            values.append(value)
    for weight in weights:
        token = str(int(weight)) if float(weight).is_integer() else str(weight)
        if token in stated:
            return False
        # A syllabus priced in points never writes the percentage: "homework
        # 100 points out of 500" is a 20% component and 20 appears nowhere.
        # Converting it is correct, so the arithmetic has to be allowed for or
        # this guard would blank a scheme that was read perfectly.
        for part in values:
            for whole in values:
                if whole > 0 and abs(part / whole * 100 - weight) < 0.05:
                    return False
    return True


def _outline_extraction_rules():
    """The extraction rules, shared by the single-call prompt and the pipeline.

    These were written into the analyze route and then never sent: the route
    built its prompt and discarded it, so only the bare schema reached
    _high_accuracy_outline_analysis. Every instruction here -- exclude bonus
    marks, keep alternative schemes separate, distinguish a prerequisite
    letter rule from a course-fail one, never invent missing values -- was
    dead text on the path that actually runs for a course workspace. The
    visible symptom was a bonus component surviving into a scheme, so its
    weights totalled 104%.
    """
    return """IMPORTANT — read the whole outline before extracting anything:
1. Some outlines define ONE fixed grading scheme (a single components list). If so, leave grading_options empty and put everything in components; weights should total 100.
2. Some outlines define MULTIPLE ALTERNATIVE grading schemes (e.g. "Option 1: Final exam 100%", "Option 2: best test 15% + tutorials 5% + final 80%") where the student's final grade is whichever option gives them the best result. If you see this pattern, put EACH option as its own entry in grading_options (each with its own components list summing to 100), and set the top-level `components` to the option that asks the student for the most separate marks -- the one with the most components, and if several tie, the one listed LAST, since outlines almost always order options from the simplest to the most complete. Choose it by that rule every time rather than by judgement: the top-level list is the card set the student is shown by default, and it must not change between two analyses of the same outline. Promoting the fullest option also means the student enters every mark, so every other option can be calculated for them. Add a rule noting that alternate options exist and the best one is applied automatically.
3. Bonus and extra-credit marks are ADDITIVE. They sit on top of a scheme whose other components already total 100%, so a student who earns them finishes above 100% -- that is correct and expected, not an error. Record a bonus that appears in the grading table with its stated weight as an ordinary component, and make it identifiable by keeping the word "bonus" in its name or setting its category to "bonus", so the rest of the app can separate it from the base scheme. Never fold a bonus into the base 100%, and never drop one: dropping it silently under-reports the grade of every student who earned it. Record a bonus wherever it is described -- a row in the grading table or a sentence of prose -- whenever the outline states how much it is worth. Only when no amount is given ("bonus marks may be awarded at the instructor's discretion") is there nothing to record as a component; note that in rules instead.
4. Only extract an item as a component if it is a genuine named grading category from a grading breakdown/table (e.g. "Midterm", "Labs", "Assignments", "Final Exam", "Tutorial attendance", "Term Tests") — never a sentence fragment.
5. Detect every special pass/fail rule (minimum score on the final exam, labs, midterms, tutorial attendance requirements, overall minimum grade) and put numeric thresholds in component_minimums. Never invent missing values.
6. Grading tables may be headed Assessment Breakdown, Assessment Distribution, Grade Distribution, Evaluation, Marking Scheme, Basis of Grade, or similar. Treat all of these as equivalent.
7. Ignore explanatory dates/descriptions between an assessment name and its weight. Example: 'Midterm Exam I Closed book (Weekend of Jan 31) 20%' means Midterm 1 = 20%.
8. If there are several alternative options, never add their weights together. Return each option separately.
9. Detect letter-grade rules such as "C- or better". Put them in letter_requirements. Distinguish scope: use "course_pass" only if the outline says the student fails the course below that letter; use "prerequisite" when it only controls prerequisite eligibility. Never turn a prerequisite requirement into a course FAIL rule.
10. Detect best/drop/replacement policies such as best 1 of 2 midterms, best 2 of 3 assignments, drop the lowest quiz, or final replaces a missed test. Put executable rules in selection_rules.
11. Detect aggregate requirements such as "theory component (quiz + tutorial + final) must be at least 50%". Put them in derived_components and in pass_rules using type aggregate_minimum with the included component names.
12. Detect conditional scheme logic. Example: Scheme 2 is used only if Scheme 1 is C- or higher. Put this in scheme_policies; do not treat an ineligible scheme as the winning result.
13. Interpret every letter threshold using the student's saved university grading scale, never a hardcoded university scale.
14. If wording is ambiguous or pages appear missing, list the uncertainty in ambiguities and lower confidence. Never invent missing rules. AI interpretation is not guaranteed to be 100% accurate and the student must confirm the result.
15. Some outlines move weight between components according to how the student performs, e.g. "if your final exam percentage is higher than your midterm, the midterm weight transfers to the final". Arithmetically that is the same as two alternative schemes with the better result applied, and it must always be expressed that way: put the stated weighting and the transferred weighting in grading_options, keep the top-level components as the stated weighting, and record the triggering condition in rules. Do not invent a separate rule type for it, and never merge the transferred weight into components as though it always applies.
16. An alternative scheme is sometimes open only to students who actually sat some number of a group of assessments, e.g. "options 3 and 4 require that you have written at least two and three of the written tests respectively". Record that on the option itself as eligibility, naming the group in from_components using the same component names you used elsewhere, the count in requires_completed, and a plain-language message. Leave eligibility off an option that every student can use. This is about whether an option is available at all, which is not the same as a minimum mark inside it -- a mark floor belongs in component_minimums.
17. Every name inside a derived_components entry must be one of the components you listed above, spelled the same way. Never name one derived component inside another, and never create a derived component for the course as a whole -- a requirement to pass the course overall is pass_mark, not a group.
18. Fill instructor, instructor_email, office_hours and office_location from the outline, copying each value exactly as written. Use the person teaching the course, never a teaching assistant or a departmental address. Leave a field empty rather than guessing it."""


def _outline_schema():
    """The extraction schema, shared by the prompt builder and the audit pipeline.

    It lived inside _outline_analysis_prompt for one commit, which put it out
    of scope for the caller that passes it to _high_accuracy_outline_analysis.
    That raised NameError on every analysis, and the broad except around the
    pipeline reported it as "the AI pipeline was unavailable" and fell back to
    the deterministic parser, so a crash looked like a service outage.
    """
    return {
        "course_title": "",
        # Who teaches it and how to reach them. Every outline states this and
        # it was thrown away, so a student went back to Brightspace to find
        # their professor's address. Verified against the source afterwards by
        # `_verify_contacts` -- a fabricated address is worse than none.
        "instructor": "",
        "instructor_email": "",
        "office_hours": "",
        "office_location": "",
        "pass_mark": 50,
        "final_minimum": None,
        "components": [
            {"name": "Assignments", "weight": 20, "category": "assignments", "notes": ""}
        ],
        "component_minimums": [
            {"name": "Final Exam", "minimum": 50, "consequence": "Must pass final to pass course"}
        ],
        "rules": [""],
        "grading_options": [
            {
                "option_name": "Option 1",
                "components": [
                    {"name": "Final Exam", "weight": 100, "category": "final", "notes": ""}
                ],
                "eligibility": {
                    "requires_completed": 2,
                    "from_components": ["Test 1", "Test 2", "Test 3"],
                    "message": "Requires at least two written tests to have been sat.",
                },
            }
        ],
        "important_dates": [],
        "letter_requirements": [
            {
                "minimum_letter": "C-",
                "scope": "prerequisite",
                "message": "C- or better required to use this course as a prerequisite",
            }
        ],
        "selection_rules": [
            {"type":"best_n_of_m","components":["Midterm 1","Midterm 2"],"keep":1,"output_component":"Midterm"}
        ],
        "derived_components": [
            {"name":"Theory component","components":["Quizzes","Tutorials","Final Exam"],"minimum_percent":50}
        ],
        "scheme_policies": [
            {"type":"scheme_gate","source_option":"Scheme 1","target_option":"Scheme 2","minimum_letter":"C-","message":"Scheme 2 is considered only if Scheme 1 is C- or higher."}
        ],
        "ambiguities": [],
        "confidence": "high|medium|low",
    }


def _outline_analysis_prompt(text_value, course=''):
    """Build the outline-extraction prompt shared by every analysis entry point.

    Both the course-workspace analyzer and the standalone grade-calculator
    analyzer used to carry their own copy of this schema. They drifted: the
    standalone one shrank to four lines and a components-only schema, so the
    same outline produced markedly worse results depending on which page the
    student happened to use. One definition keeps every improvement here from
    having to be made twice.
    """
    outline_schema = _outline_schema()
    prompt = (
        f"Analyze this university course outline for {course}. Return strict JSON matching this schema:\n"
        + json.dumps(outline_schema, ensure_ascii=False, indent=2)
        + """

""" + _outline_extraction_rules() + """

OUTLINE:
"""
        + _sanitize_extracted_text(text_value)[:120000]
    )
    return prompt


def _outline_analysis_target(user_id, course, source_uid='', auto=False):
    """Which document to read, and every answer that costs nothing to give.

    Returns `(row, guessed, refusal)`, where `refusal` is a ready
    `(payload, status)` pair when there is nothing to analyse and None when
    there is. The split is what lets the analysis itself move off the request:
    these answers are a couple of queries, and the work behind them is forty
    seconds of waiting on Google. A student with no outline on file, or one
    whose outline still has to be fetched from Brightspace, has to hear so at
    once rather than after a minute of watching a spinner.
    """
    row = (CourseContent.query.filter_by(user_id=user_id, course_full=course,
                                         source_uid=source_uid).first()
           if source_uid else None)
    # A document the STUDENT named is never second-guessed; they can see the
    # title and Nexora cannot. Only when they named none does the finder
    # choose, and then the answer says what it chose.
    #
    # **`auto` makes it a guess whatever uid came with it**, and that was
    # found by driving the page rather than reading it. The course workspace's
    # automatic analysis sends the uid of the leading candidate -- so every
    # unasked analysis arrived looking like a document the student had picked,
    # the confirmation never ran, and the whole "ask when unsure" branch was
    # unreachable from the one path it exists for. `auto` is the caller saying
    # nobody chose; a uid beside it is the PAGE's choice, made from this same
    # ranking, and a page choosing is not a student choosing. Stated here for
    # the reason the entered-marks check below is: a caller that gets this
    # wrong must get the safe answer by default.
    guessed = bool(auto and row is not None)
    if not row:
        row, _confident = _best_outline_row(user_id, course)
        guessed = row is not None
    # Asked BEFORE the entered-marks check below, which reads `row.title`: an
    # auto-analysis whose row has gone -- deleted, or re-imported under
    # another uid between the page rendering and the call -- used to reach
    # that line with `row` None and 500 rather than saying there is no
    # outline.
    if not row:
        return None, False, ({"error": "Nexora could not find a course outline in this "
                                       "course's material. Upload it or paste it below "
                                       "and it will be read directly."}, 404)
    # An analysis the student did not ask for must not replace a calculator
    # they built by hand. The analysis's own last act is to delete every
    # GradeEntry for the course -- correct for an analysis someone PRESSED,
    # since a new outline replaces the old scheme, and not something to do to
    # marks that exist nowhere else. The workspace analyses a detected outline
    # unprompted, and a student can enter assessments by hand with no outline
    # profile at all, so the two together could silently destroy entered
    # marks. Checked here rather than in the page, because a caller that
    # forgets the flag must get the safe answer by default.
    if auto:
        scored = (GradeEntry.query.filter_by(user_id=user_id, course_full=course)
                  .filter(GradeEntry.score.isnot(None)).count())
        if scored:
            return row, guessed, ({
                "skipped": "entered_marks",
                "source_title": row.title or "",
                "error": (f"Nexora found what looks like this course's outline "
                          f"(“{row.title or 'an outline'}”) but did not read it, "
                          f"because you have already entered {scored} mark"
                          f"{'s' if scored != 1 else ''} here. Analyzing it rebuilds the "
                          f"assessment list, so press Analyze grading when you want that."),
            }, 409)
    if len((row.content_text or '').strip()) < 200:
        return row, guessed, ({"needs_content": True, "content_request": _outline_request(row),
                               "source_title": row.title or "", "source_guessed": guessed,
                               "answer": "Reading the course outline from Brightspace…"}, 409)
    return row, guessed, None


_MAP_PROPOSE_MAX = 25


def _model_maps_gradebook_items(items, components, course):
    """Ask a fast model where the leftover grade items belong.

    Returns `{item_uid: (component_name, sure)}`, and only the items the model
    actually placed. Everything else -- no key, a 429, a shrug, an index out
    of range -- comes back absent, so a self-hosted install with no Gemini key
    behaves exactly as this did before the tier existed.

    **The model may only ever choose from the list the SERVER built.** It is
    handed numbered components and answers with a NUMBER, the
    `_model_confirms_the_outline` and `_resolve_known_course` rule: a
    component it invents has nothing to travel on, and a mark filed under a
    component the scheme does not have is a mark nothing can read.

    **`sure` is the whole point, and it never writes anything by itself.**
    This is reached only for items three string rules have already refused, so
    the model is reasoning about names like `Mid_MCQ` against a component
    called `Midterm` -- right far more often than not, and not something to
    put a grade on unasked. `sure` is the caller's licence to APPLY; anything
    else is a proposal with a yes and a no beside it.
    """
    pairs = [(uid, name) for uid, name in (items or []) if str(name or "").strip()]
    pairs = pairs[:_MAP_PROPOSE_MAX]
    names = [str(c or "").strip() for c in (components or []) if str(c or "").strip()]
    if not pairs or not names:
        return {}
    listing = "\n".join("[%d] %s" % (i + 1, n) for i, n in enumerate(names))
    asked = "\n".join("(%d) %s" % (i + 1, n) for i, (_uid, n) in enumerate(pairs))
    system = ("You match grade book items to the assessments a course outline "
              "states, for the course %s. The outline's assessments are "
              "numbered below. For each item, answer with the NUMBER of the "
              "assessment it is part of, or 0 if none of them is. Reply "
              '{\"map\":[{\"item\":<n>,\"component\":<n or 0>,\"sure\":true|false,'
              '\"why\":\"<a few words>\"}]}. Set \"sure\" true only when the '
              "item is plainly a piece of that assessment -- an abbreviation "
              "of its name, a numbered instance of it, or one of its parts. "
              "Set it false when it is a reasonable guess you would want "
              "checked. Use 0, not a guess, for orientation, academic "
              "integrity, plagiarism, safety or training items, and for "
              "anything a student would not call part of their grade."
              % (course or "this course"))
    user = ("The outline's assessments:\n%s\n\nGrade book items to place:\n%s"
            % (listing, asked))
    try:
        reply = _gemini_json(system, user, max_tokens=900, mode="fast")
    except Exception:                                            # noqa: BLE001
        return {}
    if isinstance(reply, list) and len(reply) == 1:
        # flash-lite wraps its object in a one-element list often enough that
        # reading it as "nothing matched" would be the commonest failure.
        reply = reply[0]
    rows = (reply or {}).get("map") if isinstance(reply, dict) else None
    out = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            which = int(row.get("item"))
            where = int(row.get("component"))
        except (TypeError, ValueError):
            continue
        if not (1 <= which <= len(pairs)):
            continue
        if where == 0:
            out[pairs[which - 1][0]] = ("", True)
            continue
        if not (1 <= where <= len(names)):
            # An index outside the list is refused rather than clamped: the
            # nearest component is not a reading of anything.
            continue
        out[pairs[which - 1][0]] = (names[where - 1], bool(row.get("sure")))
    return out


_OUTLINE_CONFIRM_EXCERPT = 1200
_OUTLINE_CONFIRM_MAX = 6


def _model_confirms_the_outline(candidates, course):
    """Ask a fast model which of these documents is the course outline.

    Returns `(uid, why)` -- `uid` None when the model could not say, which
    includes every way the call can fail. The deterministic finder's answer
    stands in that case, so no Gemini key, a 429 and a model that shrugs all
    behave exactly as this did before the confirmation existed.

    **The model may only ever choose from the list the SERVER built.** It is
    handed numbered candidates and answers with a number, so a hallucinated
    title can never become the document a grading policy is written from --
    the `_resolve_known_course` rule, and the `_build_course_brief` rule where
    anything outside the list it was given is dropped.

    It is NOT asked whether the scheme is right or what the weights are. It is
    asked one question it is good at and the regexes are bad at: which of
    these is the course outline. The reading itself is the pipeline's job, and
    mixing the two would put the choice of document inside the call that is
    already the most expensive thing Nexora does.
    """
    if not candidates:
        return None, ""
    # A SINGLE candidate is still asked about, and that is deliberate. The
    # caller only reaches this when the deterministic finder was not confident
    # -- so the one document on offer is a row whose title merely suggests the
    # outline and whose body did not parse as a scheme. "It is the only thing
    # here" is not evidence that it IS the outline, and an unasked analysis
    # writes a grading policy. The question is the same one either way: is
    # this the course outline.
    shortlist = candidates[:_OUTLINE_CONFIRM_MAX]
    lines = []
    for i, cand in enumerate(shortlist, 1):
        crow = cand["row"]
        body = re.sub(r"\s+", " ", str(getattr(crow, "content_text", "") or "")).strip()
        lines.append("[%d] TITLE: %s\nFILED AS: %s\nFIRST WORDS: %s" % (
            i, str(getattr(crow, "title", "") or "")[:200],
            str(getattr(crow, "content_type", "") or "") or "unknown",
            body[:_OUTLINE_CONFIRM_EXCERPT] or "(nothing on file yet)"))
    system = (
        "You identify which document is a university course outline (also "
        "called a syllabus, green sheet or course information sheet). The "
        "course outline is the document that states the GRADING SCHEME for "
        "the whole course and the rules for passing it.\n"
        "It is NOT: a single assignment, lab or quiz; a rubric; a lecture; a "
        "notice about one assessment; a policy page that merely quotes the "
        "outline.\n"
        'Answer only {"pick": <number or null>, "why": "<one short sentence>"}. '
        "Use null when none of them is the course outline, or when two of them "
        "are equally likely and you would be guessing. Saying you cannot tell "
        "is a correct answer and is better than picking the wrong document.")
    user = "Course %s.\n\n%s" % (course, "\n\n".join(lines))
    try:
        reply = _gemini_json(system, user, max_tokens=512, mode="fast")
    except Exception as exc:  # no key, quota, overload, malformed reply
        app.logger.info("outline confirmation unavailable: %s", exc)
        return None, ""
    if isinstance(reply, list):
        # flash-lite occasionally wraps its object in a one-element list --
        # the `_outline_amendment_edits` trap. Reading that as "no answer"
        # is the one wrong answer that looks like the feature not working.
        reply = reply[0] if reply and isinstance(reply[0], dict) else {}
    if not isinstance(reply, dict):
        return None, ""
    raw = reply.get("pick")
    try:
        index = int(raw)
    except (TypeError, ValueError):
        return None, ""
    if not 1 <= index <= len(shortlist):
        return None, ""
    why = str(reply.get("why") or "").strip()[:160]
    return str(getattr(shortlist[index - 1]["row"], "source_uid", "") or ""), why


def _analyze_outline_row(user_id, course, row, guessed, auto=False):
    """Read one outline into this course's grading policy.

    `(payload, status)` rather than a response, because there are two callers
    now: the request that asked for it, and the worker thread that
    `/outline/analyze/start` hands it to. **Nothing in here may touch
    `current_user` or `request`** -- the login proxy is only valid for the
    life of a request, and this work outlives one.
    """
    # No longer a gate. This used to refuse with a 428 until the student had
    # saved a grading scale in Settings -- which is every new account, and the
    # error surfaced three cards below the button, so the owner of the app
    # uploaded his outline four times and reported the button as broken. The
    # scale is only needed to turn a LETTER rule ("C- or better") into a
    # number, and `_letter_requirement_result` already returns `passed: None`
    # when it cannot -- pending, never failing. So: analyze with the scale on
    # file (the default when none is saved), and if the outline actually
    # contains a letter rule, say so in the response and let the page point at
    # Settings. A student whose outline is all percentages never hears of it.
    # A document the STUDENT named is never second-guessed -- they can see the
    # title and Nexora cannot -- so this only ever runs on a pick Nexora made.
    # The regexes are good at "this title names an outline" and bad at telling
    # two plausible documents apart, which is exactly the question a model
    # answers well, so it is asked that and nothing else.
    confirmed_by = ""
    confirm_why = ""
    candidates = _outline_candidates(user_id, course) if guessed else []
    # A CLEAR WINNER is never put to a model. `confident` means the document's
    # own title says what it is, or its contents parse as a grading scheme --
    # a measurement, not a guess -- and asking anyway would spend quota on
    # every workspace render to re-decide something already settled, on the
    # one path the student did not ask for. Identity, not position: the row
    # being read is not always `candidates[0]`, because `_best_outline_row`
    # walks past candidates with no text yet. The `_pick_final_row` rule.
    reading_uid = str(getattr(row, "source_uid", "") or "")
    settled = any(c["confident"] and str(getattr(c["row"], "source_uid", "") or "") == reading_uid
                  for c in candidates)
    if guessed and not settled:
        picked_uid, confirm_why = _model_confirms_the_outline(candidates, course)
        if picked_uid and picked_uid != getattr(row, "source_uid", ""):
            for cand in candidates:
                if getattr(cand["row"], "source_uid", "") == picked_uid:
                    row = cand["row"]
                    confirmed_by = "model_changed"
                    break
        elif picked_uid:
            confirmed_by = "model"
        elif candidates:
            # Nothing could vouch for the document. The deterministic pick
            # still stands for an analysis the student PRESSED -- refusing
            # outright would leave them with an outline on file and no scheme
            # -- but the page has to SAY so, because a wrong reading confirmed
            # by a student who was never told it was a guess is the failure
            # this whole mechanism exists to avoid. `confirmed: False` is
            # still the real guarantee; this is what makes it mean something
            # to a reader.
            confirmed_by = "unconfirmed"
            if auto:
                # Nobody asked for this. A pressed analysis may proceed on the
                # best available guess, because the student is watching and
                # the result names the document it read -- but an unasked one
                # writes a grading policy, and a policy read off the wrong
                # document is confidently wrong on the one screen that decides
                # whether someone is passing. So it asks, which is the whole
                # of "asks only when unsure", and it asks BEFORE the pipeline
                # so no quota is spent producing something that may have to be
                # thrown away.
                shown = candidates[:_OUTLINE_CONFIRM_MAX]
                return {
                    "needs_pick": True,
                    "source_title": row.title or "",
                    "candidates": [{"source_uid": str(getattr(c["row"], "source_uid", "") or ""),
                                    "title": str(getattr(c["row"], "title", "") or ""),
                                    "why": c["why"]}
                                   for c in shown],
                    # Said differently for one document and for several,
                    # because "pick the right one" is not an instruction
                    # anybody can follow when there is only one on offer.
                    "error": (("Nexora found more than one document that could be this "
                               "course's outline and could not tell which. Pick the right "
                               "one and it will read that.") if len(shown) > 1 else
                              ("Nexora is not sure this is the course outline, so it has "
                               "not read a grading scheme out of it. Press Analyze grading "
                               "to read it anyway, or upload the real outline.")),
                }, 409
    scale_profile = _get_user_grading_scale(user_id)
    # No prompt is built here on purpose. This route hands the outline to
    # _high_accuracy_outline_analysis, which assembles its own three stages and
    # gets the shared rules through _outline_extraction_rules(). A prompt was
    # built and discarded on this line for as long as the pipeline has existed,
    # which is how sixteen extraction rules came to be written and never sent.
    used_fallback=False
    # The deterministic parser is free (no network round-trip) and, by the same
    # override rule applied below, its result wins outright whenever it already
    # looks like a complete grading scheme (high confidence, or it found explicit
    # alternative grading options). Previously that was only discovered *after*
    # paying for the full 3-call Gemini pipeline (facts -> compile -> audit,
    # roughly 45-60s), whose output was then thrown away. Checking it first
    # skips that wasted latency for any outline the deterministic parser can
    # already handle confidently -- this is not specific to one course, it
    # applies to every outline with a clear grading breakdown or an explicit
    # "Option 1 / Option 2 / ..." structure. The full AI pipeline still runs,
    # unchanged, for messier or ambiguous outlines where the extra accuracy
    # pass is actually needed.
    local_parsed = _local_outline_analysis(row.content_text, course)
    local_components = local_parsed.get('components') or []
    local_total = sum(float(c.get('weight') or 0) for c in local_components if isinstance(c, dict))
    local_plausible = bool(local_components) and 90 <= local_total <= 110
    local_fast_path = local_parsed.get('confidence') == 'high' or bool(local_parsed.get('grading_options'))
    if local_fast_path:
        parsed = local_parsed
        used_fallback = True
    else:
        try:
            parsed = _high_accuracy_outline_analysis(course, row.content_text, scale_profile, _outline_schema())
            if not isinstance(parsed,dict): raise ValueError('Invalid outline response')
        except Exception as exc:
            app.logger.exception('High-accuracy outline analysis failed; using deterministic parser: %s', exc)
            # The fallback is a genuine safety net for outlines with a clear
            # table, but on prose-heavy ones it returns almost nothing. Offering
            # that as a grading policy with a Confirm button under it is the
            # worst behaviour available: a student can accept a near-empty model
            # believing Nexora read their outline, and every grade they see
            # afterwards is computed from it. Refuse rather than mislead.
            if not _fallback_is_usable(local_parsed):
                detail = 'quota' if _looks_like_quota_error(exc) else 'error'
                message = (
                    "Nexora's AI has hit its usage limit for now, so it could not read this "
                    "outline. Please try again later."
                    if detail == 'quota' else
                    "Nexora could not analyze this outline right now. Please try again in a few minutes."
                )
                return {
                    "error": message,
                    "retryable": True,
                    "reason": detail,
                }, 503
            parsed=local_parsed
            parsed.setdefault('ambiguities',[]).append('The multi-pass AI verification pipeline was unavailable; a simpler parser read the outline instead. Check every component and rule below especially carefully.')
            parsed['confidence']='low'
            parsed['confidence_score']=35
            used_fallback=True
    parsed=_normalize_advanced_grading_model(parsed)
    if local_fast_path:
        clean = local_components; total = local_total
    else:
        components = parsed.get('components') if isinstance(parsed,dict) else []
        if not isinstance(components,list): components=[]
        clean=[]; total=0.0
        for comp in components:
            if not isinstance(comp,dict): continue
            try: weight=float(comp.get('weight',0))
            except Exception: continue
            if weight <= 0 or weight > 100: continue
            clean.append({"name":str(comp.get('name') or 'Assessment')[:120],"weight":round(weight,2),"category":str(comp.get('category') or 'assessment')[:50],"notes":str(comp.get('notes') or '')[:500]})
            total += weight
        # Validate AI extraction against the deterministic parser. Prefer the result that looks like a complete grading scheme.
        ai_plausible = bool(clean) and 90 <= total <= 110
        if (not ai_plausible and local_plausible) or (not clean and local_components):
            parsed = local_parsed
            clean = local_components
            total = local_total
            used_fallback = True
    # Preserve explicit letter-grade requirements even when the AI misses them.
    letter_requirements=parsed.get('letter_requirements') if isinstance(parsed.get('letter_requirements'),list) else []
    text_for_rules=row.content_text or ''
    # Both word orders. "A grade of C- or better is required to proceed" is
    # the commonest way a prerequisite is written and the first pattern -- verb
    # first, letter after -- never saw it, so the fallback dropped the one rule
    # that decides whether a student can take next year's course.
    # A letter grade is one of A-F with an optional sign, standing alone. Not
    # `\b([ABCDF][+-]?)\b`: the closing \b cannot sit between "-" and a space
    # (both non-word), so a signed letter never matched and "C- or better"
    # was read as no rule at all -- the sign is the whole difference between
    # C- and C, and it was the case that was silently dropped.
    LETTER=r'(?<![A-Za-z0-9])([ABCDF][+-]?)(?![A-Za-z0-9+-])'
    letter_patterns=[
        r'(?:required|must|need(?:ed)?)\s+(?:to\s+)?(?:achieve|obtain|earn)?[^.\n]{0,90}?'+LETTER+r'\s+or\s+(?:better|higher|above)',
        LETTER+r'\s+or\s+(?:better|higher|above)[^.\n]{0,40}?(?:is\s+|are\s+)?(?:required|needed|necessary|mandatory)',
        r'(?:minimum|at\s+least)\s+(?:a\s+|an\s+|of\s+)?(?:grade\s+of\s+)?'+LETTER,
    ]
    seen_spans=[]
    for pat in letter_patterns:
        for match in re.finditer(pat,text_for_rules,re.I):
            if any(a<=match.start()<b for a,b in seen_spans): continue
            seen_spans.append((match.start(),match.end()))
            letter=match.group(1).upper()
            sentence=re.split(r'[\n.]',text_for_rules[match.start():match.start()+240])[0].strip()
            nearby=text_for_rules[max(0,match.start()-100):match.start()+240].lower()
            scope='prerequisite' if re.search(r'prerequisite|proceed|continue|advance|next|admission|enter',nearby) else 'course_pass'
            if not any(str(x.get('minimum_letter','')).upper()==letter and x.get('scope')==scope for x in letter_requirements if isinstance(x,dict)):
                letter_requirements.append({'minimum_letter':letter,'scope':scope,'message':sentence or f'{letter} or better required'})
    parsed['letter_requirements']=letter_requirements
    if not parsed.get('input_components'): parsed['input_components']=clean
    parsed['components']=clean; parsed['total_weight']=round(float(parsed.get('total_weight') or total or 100),2)
    # Bind after the component list is settled: the pipeline's list and the
    # deterministic parser's differ, and a rule can only be matched against the
    # one that will actually be shown.
    parsed=_compile_pass_rules(parsed)
    # Both paths converge here, so this is where the contacts are settled. The
    # pipeline verifies its own answer already, but the DETERMINISTIC fallback
    # produces no contacts at all -- and a student whose analysis fell back
    # because the free key was out of quota still has a professor to email.
    # Verification is idempotent, so running it twice on the pipeline's result
    # costs nothing and missing the fallback would cost the whole feature on
    # the path that runs when Gemini is unavailable.
    parsed=_verify_contacts(parsed, row.content_text or '')
    parsed=_gate_conditional_transfers(parsed, row.content_text or '')
    parsed=_record_analysis_provenance(parsed, used_fallback, local_fast_path)
    parsed['confirmed']=False
    profile = CourseOutlineProfile.query.filter_by(user_id=user_id, course_full=course).first()
    if not profile:
        profile=CourseOutlineProfile(id=uuid4().hex,user_id=user_id,course_full=course)
        db.session.add(profile)
    profile.source_uid=row.source_uid; profile.outline_title=row.title; profile.grading_json=json.dumps(parsed,ensure_ascii=False)
    try: profile.pass_mark=float(parsed.get('pass_mark') or 50)
    except Exception: profile.pass_mark=50.0
    try: profile.final_minimum=None if parsed.get('final_minimum') in (None,'') else float(parsed.get('final_minimum'))
    except Exception: profile.final_minimum=None
    profile.analysis_notes='; '.join(str(x) for x in (parsed.get('rules') or []))[:4000]
    profile.updated_at=datetime.utcnow()
    # A confirmed new outline fully replaces the previous calculator. Never mix two courses/outlines.
    GradeEntry.query.filter_by(user_id=user_id,course_full=course).delete(synchronize_session=False)
    sync_components=list(parsed.get('input_components') or clean)
    existing_keys={re.sub(r'[^a-z0-9]+',' ',str(c.get('name') or '').lower()).strip() for c in sync_components}

    # The default component list can legitimately give a component 0% weight
    # (e.g. Scheme 1 gives Assignments/Labs 0% while only Scheme 2 weighs them,
    # or a component's real weight only exists per-scheme in grading_options).
    # Such components would otherwise never get an enterable card even though
    # pass rules or selection rules depend on them. Pull in anything referenced
    # by a real grading_option, a selection_rule, or a component_minimum that
    # isn't already covered.
    def _register(name, weight=0.0, category=None, notes=''):
        key=re.sub(r'[^a-z0-9]+',' ',str(name or '').lower()).strip()
        if not key:
            return
        # A rule or option often refers to a component by a shorter or looser
        # name than the one it was actually extracted under -- a pass rule
        # saying "Labs" when the real component is "Labs (all 5 count)".
        # Exact-key membership missed that and created a duplicate,
        # zero-weight "Labs" card next to the real one. Match the same way
        # _find_grade_row/_group_percent already do everywhere else in this
        # file: containment in either direction counts as the same component.
        if key in existing_keys or any(_component_keys_match(key, k) for k in existing_keys):
            return
        existing_keys.add(key)
        sync_components.append({
            "name": str(name)[:255],
            "weight": max(0.0,float(weight or 0)),
            "category": str(category or _component_category(name))[:80],
            "notes": str(notes or '')[:255],
        })

    for option in (parsed.get('grading_options') or []):
        if not isinstance(option,dict): continue
        for comp in (option.get('components') or []):
            if not isinstance(comp,dict): continue
            _register(comp.get('name'), comp.get('weight'), comp.get('category'),
                       notes=f"Weight varies by grading option (e.g. {option.get('option_name') or 'an alternate scheme'}).")

    for rule in (parsed.get('selection_rules') or []):
        if not isinstance(rule,dict): continue
        members=rule.get('components') or []
        keep=rule.get('keep'); rtype=str(rule.get('type') or '').lower()
        output_name=rule.get('output_component') or (members[0] if members else 'this group')
        if rtype=='drop_lowest':
            drop=rule.get('drop')
            note=f"Counts toward {output_name} — the lowest {drop or ''} of {len(members)} is dropped.".replace('  ',' ')
        elif rtype in ('best_n_of_m','select_best'):
            note=f"Counts toward {output_name} — best {keep or ''} of {len(members)} counts.".replace('  ',' ')
        else:
            note=f"Counts toward {output_name}."
        for member_name in members:
            _register(member_name, 0.0, None, notes=note)

    for minimum in (parsed.get('component_minimums') or []):
        if isinstance(minimum,dict):
            _register(minimum.get('name'), 0.0, None, notes='Required minimum applies to this component.')

    for comp in sync_components:
        row_entry=GradeEntry(
            id=uuid4().hex,user_id=user_id,course_full=course,
            name=str(comp.get('name') or 'Assessment')[:255],
            weight=float(comp.get('weight') or 0),score=None,
            max_score=float(comp.get('default_max') or 100),
            category=str(comp.get('category') or _component_category(comp.get('name')))[:80],
            notes=str(comp.get('notes') or '')[:255],
        )
        db.session.add(row_entry)
    # Keep only the outline that produced the active profile when this was a manual upload.
    if str(row.source_uid or '').startswith('manual-outline:'):
        stale=CourseContent.query.filter_by(user_id=user_id,course_full=course,content_type='outline').filter(CourseContent.id!=row.id).all()
        for old_outline in stale: db.session.delete(old_outline)
    db.session.commit()
    scale_note = ""
    if not scale_profile.get("configured") and (parsed.get("letter_requirements") or []):
        letters = ", ".join(sorted({str(x.get("minimum_letter") or "") for x in parsed["letter_requirements"] if isinstance(x, dict) and x.get("minimum_letter")}))
        scale_note = (f"This outline has a letter-grade rule ({letters}). Nexora is using a standard "
                      "scale for now; save your university's own in Settings so it is read exactly.")
    return {"ok":True,"fallback":used_fallback,"analysis":parsed,"pass_mark":profile.pass_mark,
            "final_minimum":profile.final_minimum,
            # Which document this scheme came out of. A student about to press
            # Confirm has to be able to see that it was their outline and not
            # the lab manual.
            "source_title":profile.outline_title or "","source_guessed":guessed,
            # How sure Nexora is that it read the right DOCUMENT, which is a
            # different question from whether it read the scheme correctly.
            # "" = the student named it, or there was only one candidate and
            # nothing to decide; "model"/"model_changed" = a model confirmed
            # it; "unconfirmed" = two plausible documents and nothing able to
            # separate them, which the page must say out loud.
            "source_confirmed":confirmed_by,"source_confirm_why":confirm_why,
            "scale_configured":bool(scale_profile.get("configured")),"scale_note":scale_note}, 200


# ------------------------------------------------------------- analysis jobs
#
# How long a job may sit `running` before it is read as LOST rather than slow.
# An analysis is 37-60 seconds of sequential Gemini calls and gunicorn's
# worker timeout is 300s, so past that the thread is not working: it was
# killed by a deploy, a restart or a worker recycle and no `except` ever ran.
# Reported as stopped, never as failed -- "it could not be done" and "your
# outline could not be read" are different facts, and only one of them is
# about the student's document.
ANALYSIS_JOB_TIMEOUT_SECONDS = int(os.environ.get("ANALYSIS_JOB_TIMEOUT_SECONDS", "420"))
# Finished jobs this many per (student, course) are kept, so a reload finds
# the result and the table still grows with analyses rather than with page
# views -- the `academic_update` lesson, applied before it costs anything.
ANALYSIS_JOB_KEEP = int(os.environ.get("ANALYSIS_JOB_KEEP", "3"))
# How many analyses may be in flight at once, across everyone.
#
# Running inside the request used to bound this for free: gunicorn serves
# 2 x 8 threads, so sixteen was the most that could ever be waiting on Google
# at the same time. Spawning a thread per analysis removes that bound, and
# each one holds a database connection for the minute it runs -- so without a
# cap a busy evening is an exhausted connection pool, which breaks every page
# rather than slowing one. Deliberately below the thread total, since the
# workers still have ordinary requests to serve.
ANALYSIS_JOB_MAX_RUNNING = int(os.environ.get("ANALYSIS_JOB_MAX_RUNNING", "12"))
# Off for the test suite, which has no event loop to wait on a thread and
# would race its own assertions against one. The job table and both routes
# are exercised either way; only the dispatch is inline.
app.config["NEXORA_ANALYSIS_BACKGROUND"] = True


def _job_is_lost(job):
    """A `running` row whose worker cannot still be working.

    Measured from `started_at` rather than from `created_at` because they are
    the same instant today and need not stay so -- a queue in front of the
    worker would make the wait start later than the ask.
    """
    if not job or job.state != 'running':
        return False
    started = job.started_at or job.created_at
    if not started:
        return True
    return (datetime.utcnow() - started).total_seconds() > ANALYSIS_JOB_TIMEOUT_SECONDS


def _run_analysis_job(job_id):
    """The worker. Runs with no request and no signed-in user.

    Every identity it needs was written onto the row before the thread
    started, because `current_user` is a request-scoped proxy and this
    outlives the request -- the whole reason `_analyze_outline_row` takes a
    `user_id`.
    """
    with app.app_context():
        job = AnalysisJob.query.get(job_id)
        if not job or job.state != 'running':
            return
        user_id, course, content_id = job.user_id, job.course_full, job.content_id
        guessed, auto = bool(job.guessed), bool(job.auto)
        try:
            row = CourseContent.query.get(content_id)
            if not row:
                # The document went away mid-analysis. Said plainly: a student
                # who deleted it, or whose sync replaced it, must not be told
                # their outline could not be read.
                payload, status = {"error": "The document Nexora was reading is no longer in "
                                            "this course. Upload the outline again and it "
                                            "will be read directly."}, 404
            else:
                payload, status = _analyze_outline_row(user_id, course, row, guessed, auto=auto)
        except Exception as exc:
            # The session may be inside a failed transaction, and on Postgres
            # every later statement in it fails too -- including the one that
            # records what went wrong, which is the only thing anybody can
            # learn from afterwards.
            db.session.rollback()
            app.logger.exception('Background outline analysis failed: %s', exc)
            payload, status = {"error": "Nexora could not analyze this outline right now. "
                                        "Please try again in a few minutes.",
                               "retryable": True, "reason": "error"}, 500
        # Re-read: `_analyze_outline_row` commits, so the instance fetched
        # above may be detached or stale by now.
        job = AnalysisJob.query.get(job_id)
        if not job:
            return
        job.state = 'done' if status < 400 else 'failed'
        job.http_status = int(status)
        job.error = str(payload.get('error') or '')[:2000]
        job.result_json = json.dumps(payload, ensure_ascii=False)
        job.finished_at = datetime.utcnow()
        db.session.commit()


def _dispatch_analysis_job(job_id):
    if not app.config.get("NEXORA_ANALYSIS_BACKGROUND", True):
        _run_analysis_job(job_id)
        # It ran inside its own app context and therefore its own session, so
        # ours still holds the row from before it started -- SQLAlchemy's
        # identity map does not expire on another session's commit. Without
        # this the caller reads back a finished job and is told it is running.
        db.session.expire_all()
        return False
    threading.Thread(target=_run_analysis_job, args=(job_id,),
                     name=f"outline-analysis-{job_id[:8]}", daemon=True).start()
    return True


def _prune_analysis_jobs(user_id, course):
    keep = [j.id for j in (AnalysisJob.query
                           .filter(AnalysisJob.user_id == user_id,
                                   AnalysisJob.course_full == course,
                                   AnalysisJob.state != 'running')
                           .order_by(AnalysisJob.created_at.desc())
                           .limit(max(1, ANALYSIS_JOB_KEEP)).all())]
    query = AnalysisJob.query.filter(AnalysisJob.user_id == user_id,
                                     AnalysisJob.course_full == course,
                                     AnalysisJob.state != 'running')
    if keep:
        query = query.filter(~AnalysisJob.id.in_(keep))
    query.delete(synchronize_session=False)


def _analysis_job_payload(job):
    """What the browser is told about a job, in the shape the page expects.

    `state` and the HTTP status the work produced are kept apart. A
    `needs_content` 409 is Nexora asking the extension for a file, not a
    failure, and folding the two together would have the page show an error
    for the commonest first-sync path there is.
    """
    out = {"state": job.state, "job_id": job.id, "kind": job.kind or "outline",
           "source_title": job.source_title or "", "source_guessed": bool(job.guessed),
           "started_at": (job.started_at or job.created_at).isoformat() + "Z"
                         if (job.started_at or job.created_at) else ""}
    started = job.started_at or job.created_at
    out["waited_seconds"] = round((datetime.utcnow() - started).total_seconds(), 1) if started else 0
    if job.state in ('done', 'failed'):
        out["status"] = int(job.http_status or 200)
        out["unseen"] = not bool(job.seen)
        try:
            out["result"] = json.loads(job.result_json or '{}')
        except ValueError:
            # A row whose result cannot be read is not a result. Saying so
            # beats handing the page half an analysis.
            out["state"] = 'failed'
            out["status"] = 500
            out["result"] = {"error": "Nexora could not read back the finished analysis. "
                                      "Please run it again.", "retryable": True}
    return out


def _mark_analysis_job_lost(job):
    """Stamp a lost job as finished, because nothing else ever will.

    Left alone it claims to be running for ever and the page spins for ever.
    The outcome is written the way `reminder_state` is: "could not be done"
    recorded as itself, so the next visit reads a stopped job rather than an
    endless one.
    """
    job.state = 'failed'
    job.http_status = 503
    job.error = 'lost'
    job.result_json = json.dumps({
        "error": ("Nexora stopped reading this outline before it finished — the server "
                  "restarted while it was working. Nothing was saved. Press Analyze grading "
                  "to run it again."),
        "retryable": True, "reason": "lost",
    }, ensure_ascii=False)
    job.finished_at = datetime.utcnow()
    db.session.commit()


@app.route("/api/course/<course_code>/outline/analyze", methods=["POST"])
@ai_limit
@login_required
@requires_active
def analyze_course_outline(course_code):
    """The synchronous analysis, kept because three callers rely on it.

    The grade calculator's two-call intake and the course workspace's own
    upload both expect the finished analysis back from one request, and so
    does every test. `/outline/analyze/start` is the same work moved off the
    request for the page that has to survive a refresh; both roads run
    `_analyze_outline_row` exactly once, so they cannot disagree about an
    outline.
    """
    course = _normalize_course_code(course_code)
    user_id = current_user.id
    data = request.get_json(silent=True) or {}
    auto = bool(data.get('auto'))
    row, guessed, refusal = _outline_analysis_target(
        user_id, course, str(data.get('source_uid') or ''), auto)
    if refusal:
        payload, status = refusal
        return jsonify(payload), status
    payload, status = _analyze_outline_row(user_id, course, row, guessed, auto=auto)
    return jsonify(payload), status


@app.route("/api/course/<course_code>/outline/analyze/start", methods=["POST"])
@ai_limit
@login_required
@requires_active
def start_outline_analysis(course_code):
    """Begin an analysis and hand back something to come back to.

    `ai_limit` is on THIS route and deliberately not on the status route
    below: starting an analysis is what spends the shared Gemini quota, and
    charging a student for asking whether their own analysis has finished
    would make the allowance run out faster the longer Google took.
    """
    course = _normalize_course_code(course_code)
    user_id = current_user.id
    data = request.get_json(silent=True) or {}
    auto = bool(data.get('auto'))
    row, guessed, refusal = _outline_analysis_target(
        user_id, course, str(data.get('source_uid') or ''), auto)
    if refusal:
        payload, status = refusal
        return jsonify(payload), status
    # One analysis per course at a time. Two clicks, or two open tabs, would
    # otherwise spend the quota twice and have both threads write the same
    # profile -- and whichever finished second would win, which is the kind of
    # race nobody can see afterwards. The second ask joins the first.
    live = (AnalysisJob.query
            .filter_by(user_id=user_id, course_full=course, kind='outline', state='running')
            .order_by(AnalysisJob.created_at.desc()).first())
    if live and not _job_is_lost(live):
        return jsonify(dict(_analysis_job_payload(live), joined=True)), 202
    if live:
        _mark_analysis_job_lost(live)
    # Counted from `started_at` so a row the worker never finished cannot hold
    # a slot for ever -- the same reason `_job_is_lost` exists, applied to the
    # cap rather than to the page.
    floor = datetime.utcnow() - timedelta(seconds=ANALYSIS_JOB_TIMEOUT_SECONDS)
    busy = AnalysisJob.query.filter(AnalysisJob.state == 'running',
                                    AnalysisJob.started_at >= floor).count()
    if busy >= ANALYSIS_JOB_MAX_RUNNING:
        # Said plainly, and retryable: nothing has been spent and nothing is
        # wrong with their outline. Queueing it instead would mean telling a
        # student their analysis had started when it had not.
        return jsonify({"error": "Nexora is reading several outlines at once right now. "
                                 "Press Analyze grading again in a minute and it will "
                                 "start.", "retryable": True, "reason": "busy"}), 503
    _prune_analysis_jobs(user_id, course)
    job = AnalysisJob(id=uuid4().hex, user_id=user_id, course_full=course, kind='outline',
                      content_id=row.id, source_uid=row.source_uid or '',
                      source_title=(row.title or '')[:500], guessed=bool(guessed),
                      auto=auto, state='running', started_at=datetime.utcnow())
    db.session.add(job)
    # Committed before the thread is started, or the worker's own session
    # cannot see the row it was handed.
    db.session.commit()
    job_id = job.id
    _dispatch_analysis_job(job_id)
    fresh = AnalysisJob.query.get(job_id)
    return jsonify(_analysis_job_payload(fresh)), 202


@app.get("/api/course/<course_code>/outline/analyze/status")
@login_required
def outline_analysis_status(course_code):
    """Where an analysis got to. Reads; creates nothing.

    A GET on purpose, and safe as one for the reason `/api/calendar/feed`'s
    GET was not: that one minted a credential. This one answers about work
    that already exists, and **with no job id at all it answers about the
    newest job for the course** -- which is what makes a refresh survivable.
    The page that comes back has no memory of the id it was given, and the row
    is the only thing that remembers.
    """
    course = _normalize_course_code(course_code)
    user_id = current_user.id
    job_id = str(request.args.get('job') or '')
    job = (AnalysisJob.query.filter_by(id=job_id, user_id=user_id).first() if job_id else
           AnalysisJob.query.filter_by(user_id=user_id, course_full=course, kind='outline')
           .order_by(AnalysisJob.created_at.desc()).first())
    if not job:
        return jsonify({"state": "idle"})
    if _job_is_lost(job):
        _mark_analysis_job_lost(job)
    return jsonify(_analysis_job_payload(job))


@app.route("/api/course/<course_code>/outline/analyze/seen", methods=["POST"])
@login_required
def acknowledge_outline_analysis(course_code):
    """The page saying it has shown the student the outcome.

    A POST, and its own route, rather than a stamp on the status GET. Writing
    it there was the shorter version and it is the exact pattern this codebase
    has twice paid to remove -- `/logout` and `/api/calendar/feed` were both
    state-changing GETs, and SameSite deliberately allows a cross-site
    top-level one. The harm here is small (an `<img>` tag could silence one
    message a student should have seen) and the lesson is not: a GET reports,
    and anything that writes says so in its method.

    Silence is the failure it exists to prevent, so it is only ever an
    acknowledgement of something already rendered. The outcome itself is never
    deleted -- `seen` only stops it being repeated on every visit for the rest
    of term, which is how a real error comes to be ignored.
    """
    course = _normalize_course_code(course_code)
    data = request.get_json(silent=True) or {}
    job_id = str(data.get('job') or '')
    if not job_id:
        return jsonify({"error": "No analysis named."}), 400
    job = AnalysisJob.query.filter_by(id=job_id, user_id=current_user.id,
                                      course_full=course).first()
    if not job:
        return jsonify({"error": "That analysis is not on file."}), 404
    if job.state in ('done', 'failed') and not job.seen:
        job.seen = True
        db.session.commit()
    return jsonify({"ok": True})


def _scheme_groups(analysis, components):
    """The derived components of a scheme with the weight each one carries --
    the sum of its real members, since a group has no weight of its own."""
    out=[]
    for group in (analysis.get('derived_components') or []) if isinstance(analysis,dict) else []:
        if not isinstance(group,dict) or not group.get('name'): continue
        members=_expand_group_members(analysis,group.get('components') or group.get('includes') or [])
        total=0.0
        for member in members:
            key=_grade_key(member)
            row=next((c for c in components if isinstance(c,dict) and _component_keys_match(key,_grade_key(c.get('name')))),None)
            if row: total+=float(row.get('weight') or 0)
        out.append({"name":str(group.get('name')),"components":[str(m) for m in members],"weight":round(total,2)})
    return out


def _scheme_part_weight(analysis, components, name):
    """(name, weight of the course) for the part of the scheme `name` denotes:
    a derived group if one matches, else a single component, else (name, 0)."""
    key=_grade_key(name)
    for group in _scheme_groups(analysis,components):
        if _component_keys_match(key,_grade_key(group['name'])) and group['weight']>0:
            return group['name'],group['weight']
    row=next((c for c in components if isinstance(c,dict) and c.get('name')
              and _component_keys_match(key,_grade_key(c.get('name')))),None)
    if row and float(row.get('weight') or 0)>0:
        return str(row.get('name')),float(row.get('weight'))
    return str(name),0.0


def _apply_outline_edits(user_id, course, profile, analysis, data):
    """Apply a set of structured edits to a saved grading policy and keep the
    grade rows in step: weights, renames, removals, additions, pass rules.
    Returns the list of changes made (empty when nothing in `data` applied),
    committing only when there was something to commit.

    The body of the correction route, factored out so an amendment read from
    an announcement takes exactly the same road as a student's own edit --
    including the part that never deletes an entered mark."""
    component_edits=data.get('components') if isinstance(data.get('components'),dict) else {}
    pass_rule_edits=data.get('pass_rules') if isinstance(data.get('pass_rules'),list) else []
    pass_mark_edit=data.get('pass_mark')
    remove_names=[str(n) for n in (data.get('remove_components') or []) if str(n).strip()] if isinstance(data.get('remove_components'),list) else []
    add_components=data.get('add_components') if isinstance(data.get('add_components'),list) else []
    rename_components=data.get('rename_components') if isinstance(data.get('rename_components'),dict) else {}
    remove_pass_rule_indices=data.get('remove_pass_rules') if isinstance(data.get('remove_pass_rules'),list) else []
    add_pass_rules=data.get('add_pass_rules') if isinstance(data.get('add_pass_rules'),list) else []

    def _norm_key(name):
        return re.sub(r'[^a-z0-9]+',' ',str(name or '').lower()).strip()

    changed=[]
    components=analysis.get('components') if isinstance(analysis.get('components'),list) else []

    # Removals first, so a removed name can't also match an edit below.
    remove_keys={_norm_key(n) for n in remove_names}
    if remove_keys:
        kept=[c for c in components if isinstance(c,dict) and _norm_key(c.get('name')) not in remove_keys]
        removed_names=[c.get('name') for c in components if isinstance(c,dict) and _norm_key(c.get('name')) in remove_keys]
        if removed_names:
            changed.append(f"Removed: {', '.join(str(n) for n in removed_names)}")
        components=kept
        # Strip dangling references so the grading engine never tries to
        # evaluate a rule against a component that no longer exists.
        for rule in analysis.get('selection_rules') or []:
            if isinstance(rule,dict) and isinstance(rule.get('components'),list):
                rule['components']=[m for m in rule['components'] if _norm_key(m) not in remove_keys]
        for option in analysis.get('grading_options') or []:
            if isinstance(option,dict) and isinstance(option.get('components'),list):
                option['components']=[c for c in option['components'] if isinstance(c,dict) and _norm_key(c.get('name')) not in remove_keys]

    # Additions.
    existing_keys={_norm_key(c.get('name')) for c in components if isinstance(c,dict)}
    for item in add_components:
        if not isinstance(item,dict): continue
        name=str(item.get('name') or '').strip()
        if not name: continue
        key=_norm_key(name)
        if not key or key in existing_keys:
            continue
        try:
            weight=max(0.0,min(100.0,float(item.get('weight') or 0)))
        except (TypeError,ValueError):
            weight=0.0
        # A weight stated against a part of the course -- "a bonus 1% is added
        # to your final lab grade", where the lab is 40% of the course -- is
        # converted HERE. The model that read the sentence names the component
        # it applies to; the server does the sum, and the note shows it.
        raw_basis=item.get('weight_of')
        bases=[str(b).strip() for b in (raw_basis if isinstance(raw_basis,list) else [raw_basis]) if str(b or '').strip()]
        bases=[b for b in bases if _norm_key(b) not in ('course','final grade','course grade','final course grade')]
        basis_note=''
        if bases:
            # A group first: "your final lab grade" in a 60/40 course is the
            # whole lab component (reports + lab exam), not its largest row.
            # A part the scheme never named as a group arrives as a list of
            # the rows that make it up, and is summed here.
            parts=[_scheme_part_weight(analysis,components,b) for b in bases]
            parts=[(n,w) for n,w in parts if w>0]
            parent_weight=round(sum(w for _,w in parts),2)
            if parent_weight>0:
                parent_name=' + '.join(n for n,_ in parts)
                course_weight=round(weight*parent_weight/100.0,2)
                basis_note=f"{weight:g}% of {parent_name} ({parent_weight:g}% of the course) = {course_weight:g}% of the course grade."
                weight=course_weight
        category=str(item.get('category') or _component_category(name))[:80]
        if re.search(r'bonus|extra credit',f'{name} {category}',re.I): category='bonus'
        notes=(str(item.get('notes') or '').strip()+(' '+basis_note if basis_note else '')).strip()[:255]
        components.append({"name":name[:255],"weight":weight,"category":category,"notes":notes})
        existing_keys.add(key)
        changed.append(f"Added: {name} ({weight:g}%)"+(f" — {basis_note}" if basis_note else ''))

    # Weight edits on whatever components remain.
    for comp in components:
        if not isinstance(comp,dict): continue
        name=str(comp.get('name') or '')
        key=_norm_key(name)
        for edit_name,edit_weight in component_edits.items():
            if _norm_key(edit_name)==key:
                try:
                    new_weight=max(0.0,min(100.0,float(edit_weight)))
                except (TypeError,ValueError):
                    continue
                old_weight=float(comp.get('weight') or 0)
                if round(new_weight,2)!=round(old_weight,2):
                    changed.append(f"{name}: {comp.get('weight')}% → {new_weight}%")
                comp['weight']=new_weight
                # An option carries its OWN copy of each weight, and leaving
                # those behind is how the scheme on screen stopped being the
                # scheme the grade came from: after a change here, the page
                # showed 92.23% from the edited component list while
                # `_compute_official_result` read the stale option and said
                # **68** -- two numbers for one student, which is the failure
                # this whole file keeps paying for.
                #
                # Only a copy that still holds the OLD value is updated. An
                # option that deliberately weighs this component differently
                # is the entire point of having options, and must not be
                # flattened into the new number.
                for option in (analysis.get('grading_options') or []):
                    if not isinstance(option,dict): continue
                    for member in (option.get('components') or []):
                        if not isinstance(member,dict): continue
                        if _norm_key(_component_source_name(member))!=key: continue
                        if round(float(member.get('weight') or 0),2)==round(old_weight,2):
                            member['weight']=new_weight

    # Renames: fix a garbled or wrong extracted label (e.g. "out of 12)"
    # instead of the real "Quiz Average") without losing the component's
    # identity. Keyed by the ORIGINAL name so this can't collide with the
    # weight edits above, which are also keyed by original name and must run
    # first, before any name in `components` actually changes.
    renamed_from={}  # new normalized key -> old normalized key, for the GradeEntry sync below
    if rename_components:
        for comp in components:
            if not isinstance(comp,dict): continue
            old_name=str(comp.get('name') or '')
            old_key=_norm_key(old_name)
            new_name=None
            for edit_name,candidate in rename_components.items():
                if _norm_key(edit_name)==old_key:
                    new_name=str(candidate or '').strip()
                    break
            if not new_name or new_name==old_name:
                continue
            changed.append(f"Renamed: {old_name} → {new_name}")
            comp['name']=new_name[:255]
            renamed_from[_norm_key(new_name)]=old_key

        def _apply_rename(ref_name):
            key=_norm_key(ref_name)
            for new_key,old_key in renamed_from.items():
                if old_key==key:
                    for c in components:
                        if isinstance(c,dict) and _norm_key(c.get('name'))==new_key:
                            return c.get('name')
            return ref_name

        # Keep every other reference to this component (per-option weights,
        # best/drop selection groups, pass-rule targets) pointing at the same
        # real assessment under its new name, so nothing silently stops
        # resolving after the rename.
        for option in (analysis.get('grading_options') or []):
            if not isinstance(option,dict): continue
            for c in (option.get('components') or []):
                if not isinstance(c,dict): continue
                if c.get('source'): c['source']=_apply_rename(c['source'])
                if isinstance(c.get('source_group'),list):
                    c['source_group']=[_apply_rename(x) for x in c['source_group']]
        for rule in (analysis.get('selection_rules') or []):
            if isinstance(rule,dict) and isinstance(rule.get('components'),list):
                rule['components']=[_apply_rename(x) for x in rule['components']]

    analysis['components']=components

    pass_rules=analysis.get('pass_rules') if isinstance(analysis.get('pass_rules'),list) else []
    for edit in pass_rule_edits:
        if not isinstance(edit,dict): continue
        try: idx=int(edit.get('index'))
        except (TypeError,ValueError): continue
        if not (0<=idx<len(pass_rules)) or not isinstance(pass_rules[idx],dict):
            continue
        new_min=edit.get('minimum_percent')
        if new_min is None: continue
        try:
            new_min=max(0.0,min(100.0,float(new_min)))
        except (TypeError,ValueError):
            continue
        old_min=pass_rules[idx].get('minimum_percent')
        if old_min is not None and round(float(old_min),2)!=round(new_min,2):
            changed.append(f"{pass_rules[idx].get('message') or 'pass rule'}: {old_min}% → {new_min}%")
        pass_rules[idx]['minimum_percent']=new_min

    # Pass-rule renames follow the same component identity fix above, so a
    # rule referencing the old garbled name still targets the right component.
    if rename_components:
        for rule in pass_rules:
            if not isinstance(rule,dict): continue
            if rule.get('component'): rule['component']=_apply_rename(rule['component'])
            if isinstance(rule.get('components'),list):
                rule['components']=[_apply_rename(x) for x in rule['components']]

    # Pass-rule removals, by index into the array as it stood before this
    # request touched it (edits above only change values in place, so indices
    # are still valid here).
    remove_rule_indices=set()
    for raw_idx in remove_pass_rule_indices:
        try: idx=int(raw_idx)
        except (TypeError,ValueError): continue
        if 0<=idx<len(pass_rules): remove_rule_indices.add(idx)
    if remove_rule_indices:
        removed_msgs=[pass_rules[i].get('message') or f'Pass rule {i+1}' for i in sorted(remove_rule_indices) if isinstance(pass_rules[i],dict)]
        pass_rules=[r for i,r in enumerate(pass_rules) if i not in remove_rule_indices]
        if removed_msgs:
            changed.append(f"Removed pass rule(s): {', '.join(removed_msgs)}")

    # Pass-rule additions. A rule tied to zero components is a plain overall
    # threshold; one component is a direct minimum on it; more than one is
    # treated as a combined/aggregate minimum across all of them together
    # (e.g. "quizzes + tutorials + final combined must be at least 50%").
    for item in add_pass_rules:
        if not isinstance(item,dict): continue
        try:
            minimum=max(0.0,min(100.0,float(item.get('minimum_percent'))))
        except (TypeError,ValueError):
            continue
        message=str(item.get('message') or '').strip()[:500]
        members=[str(x).strip() for x in (item.get('components') or []) if str(x).strip()]
        if not members:
            rule={'type':'overall_minimum','minimum_percent':minimum,
                  'message':message or f'Total course grade must be at least {minimum:g}%.'}
        elif len(members)==1:
            rule={'type':'component_minimum','component':members[0],'minimum_percent':minimum,
                  'message':message or f'{members[0]} must be at least {minimum:g}% to pass.'}
        else:
            rule={'type':'aggregate_minimum','components':members,'minimum_percent':minimum,
                  'message':message or f'{" + ".join(members)} combined must be at least {minimum:g}% to pass.'}
        pass_rules.append(rule)
        changed.append(f"Added pass rule: {rule['message']}")

    analysis['pass_rules']=pass_rules

    # A condition with no number in it -- "quizzes are open for two weeks",
    # "the survey opens late November" -- is still part of the policy and is
    # kept in the outline's own words, next to the rules the analysis found.
    rules=[str(r) for r in (analysis.get('rules') or []) if str(r).strip()] if isinstance(analysis.get('rules'),list) else []
    for sentence in (data.get('rules') if isinstance(data.get('rules'),list) else []):
        sentence=str(sentence or '').strip()[:500]
        if sentence and sentence not in rules:
            rules.append(sentence); changed.append(f"Noted: {sentence}")
    analysis['rules']=rules

    if pass_mark_edit is not None:
        try:
            new_pass_mark=max(0.0,min(100.0,float(pass_mark_edit)))
            if round(new_pass_mark,2)!=round(float(analysis.get('pass_mark') or 50),2):
                changed.append(f"Overall pass mark: {analysis.get('pass_mark')}% → {new_pass_mark}%")
            analysis['pass_mark']=new_pass_mark
        except (TypeError,ValueError):
            pass

    if not changed:
        return []

    analysis=_normalize_advanced_grading_model(analysis)
    analysis['ambiguities']=_outline_model_validation(analysis)
    analysis['manually_corrected']=True
    analysis['correction_log']=(analysis.get('correction_log') or [])+[{
        'at':datetime.utcnow().isoformat()+'Z','changes':changed,
    }]
    profile.grading_json=json.dumps(analysis,ensure_ascii=False)
    try: profile.pass_mark=float(analysis.get('pass_mark') or 50)
    except Exception: pass
    profile.updated_at=datetime.utcnow()

    # Sync GradeEntry rows to match: update weights, delete removed
    # components' rows (only if that mark was never actually entered, to
    # avoid silently destroying a real recorded grade), rename in place
    # (never delete+recreate) so a rename never loses an already-entered
    # mark, and create rows for newly added components.
    rows=GradeEntry.query.filter_by(user_id=user_id,course_full=course).all()
    row_map={_norm_key(r.name):r for r in rows}
    for key in remove_keys:
        row=row_map.get(key)
        if row is None:
            continue
        if row.score is None:
            db.session.delete(row)
        elif float(row.weight or 0) != 0.0:
            # The mark is kept -- it is the student's and nothing here may
            # destroy it -- but it must stop COUNTING, and it was not. The
            # row kept its old weight, so every total that divides by the
            # weights still divided by it: a removed 30% midterm left the
            # grade calculator reporting 92.23% (119.9 out of 130) for a
            # student whose scheme now totals 100. Zeroing the weight is what
            # the removal already promises the student in so many words --
            # "Nexora keeps the mark, but it will no longer count toward your
            # grade".
            row.weight=0.0
    for comp in components:
        if not isinstance(comp,dict): continue
        new_name=str(comp.get('name') or 'Assessment')
        key=_norm_key(new_name)
        lookup_key=renamed_from.get(key,key)
        row=row_map.get(lookup_key)
        if row is not None:
            row.weight=float(comp.get('weight') or 0)
            if lookup_key!=key or row.name!=new_name[:255]:
                row.name=new_name[:255]
        else:
            db.session.add(GradeEntry(id=uuid4().hex,user_id=user_id,course_full=course,
                                       name=new_name[:255],
                                       weight=float(comp.get('weight') or 0),score=None,max_score=100.0,
                                       category=str(comp.get('category') or 'assessment')[:80],
                                       notes=str(comp.get('notes') or '')[:255]))
    db.session.commit()
    return changed


@app.route("/api/course/<course_code>/outline/correct", methods=["POST"])
@ai_limit
@login_required
def correct_course_outline_policy(course_code):
    """Let a student fix a specific detected value, or a wrongly-extracted
    component, without re-uploading the whole outline: adjust a weight or
    pass-rule threshold, remove a component that shouldn't exist (e.g. a
    duplicate created by a degenerate 1-item selection rule), or add one
    that's genuinely missing (e.g. a second midterm the AI missed). A wrong
    structure that's more than a component or two still needs a fresh
    upload, which the outline-replacement flow already covers.
    """
    course=_normalize_course_code(course_code)
    profile=CourseOutlineProfile.query.filter_by(user_id=current_user.id,course_full=course).first()
    if not profile:
        return jsonify({'error':'Analyze a course outline first.'}),404
    try: analysis=json.loads(profile.grading_json or '{}')
    except Exception: analysis={}
    if analysis.get('confirmed'):
        return jsonify({'error':'This grading policy is already confirmed. Upload a new outline to replace it instead.'}),409
    data=request.get_json(silent=True) or {}
    changed=_apply_outline_edits(current_user.id,course,profile,analysis,data)
    if not changed:
        return jsonify({'error':'No valid corrections were provided.'}),400
    return jsonify({'ok':True,'changed':changed})


# ---- Adding to an outline that is already on file ---------------------------
#
# A grading policy changes after the outline is read: a bonus announced on
# Brightspace, an email moving weight from a cancelled quiz onto the final, a
# minimum stated in a lab manual. The student's move is to paste it and say
# "add this to the outline" -- and the tutor answered that it had no access
# to edit the outline, which is the app refusing the one thing it is for.
#
# The model reads the addition and returns the EDITS it makes, as structured
# data; the server applies them through the same code as a student's own
# correction, so an entered mark is never lost, and any amount stated against
# a part of the course is converted here rather than by the model.

_AMEND_INTENT = re.compile(
    r"\b(add|put|include|record|apply|save|update|attach)\b[^.?!\n]{0,60}\b(outline|syllabus|grading|grade (?:scheme|policy|calculator)|course policy|my grades?)\b"
    r"|\b(outline|syllabus)\b[^.?!\n]{0,40}\b(add|update|include|record)\b", re.I)


def _wants_outline_amendment(prompt):
    return bool(_AMEND_INTENT.search(prompt or ""))


def _outline_amendment_edits(course, analysis, text):
    """Ask the model what a piece of text changes about the scheme on file --
    only what it states, in the correction route's own shape."""
    components = [{"name": c.get("name"), "weight": c.get("weight"), "category": c.get("category")}
                  for c in (analysis.get("components") or []) if isinstance(c, dict)]
    system = (
        "You read a short addition to a university course's grading policy -- an announcement, an email, "
        "a Brightspace page -- and return ONLY the edits it makes to the grading scheme Nexora already holds, "
        "as strict JSON in the return_shape given.\n"
        "1. Record only what the text states. Never invent a weight, a threshold or a component.\n"
        "2. A bonus with a stated amount is a component with category \"bonus\". Two bonuses are two components.\n"
        "3. Weights are percent of the FINAL COURSE GRADE. If the text states an amount against a part of the "
        "course instead (\"1% added to your final lab grade\"), give that number as weight and put the EXACT "
        "existing component OR group (see current_groups -- a whole lab or theory component) it applies to in "
        "weight_of; Nexora converts it. If that part is not one component or group -- \"the lab grade\" when "
        "the scheme has In-Lab Assignments and Final Lab Exam -- make weight_of a list of every existing "
        "component that makes it up. Otherwise weight_of is \"course\".\n"
        "4. A stated change to an existing component's weight goes in components, keyed by its exact existing name.\n"
        "5. A stated minimum (\"must score at least 50% on the final\") goes in add_pass_rules.\n"
        "6. A condition that has no number, or that only says when something is available, goes in rules, "
        "one short sentence each, in the text's own words. Do not repeat what the scheme already holds.\n"
        "7. notes on a component is the condition for earning it, in the text's own words.\n"
        "8. summary is one plain sentence to the student saying what changed -- or that nothing in the text "
        "changes the grading scheme, if so. Return empty lists rather than guessing.\n"
        "9. The same marks must never count twice. If the scheme already holds a general entry for what the "
        "text spells out (\"Bonus Opportunities 2%\" when the text describes two 1% bonuses), put that general "
        "entry's exact name in remove_components and add the specific ones. If the text only repeats what the "
        "scheme already holds, return empty lists."
    )
    shape = {
        "add_components": [{"name": "string", "weight": 0, "weight_of": "course | an existing component or group name | [several component names]",
                            "category": "bonus | assignment | quiz | lab | exam | other", "notes": "string"}],
        "components": {"existing component name": 0},
        "add_pass_rules": [{"components": ["existing component name"], "minimum_percent": 0, "message": "string"}],
        "remove_components": ["existing component name the text replaces with more specific ones"],
        "rules": ["string"],
        "summary": "string",
    }
    user = json.dumps({"course": course, "current_components": components,
                       "current_groups": _scheme_groups(analysis, analysis.get("components") or []),
                       "current_rules": (analysis.get("rules") or [])[:30],
                       "pass_mark": analysis.get("pass_mark"),
                       "text_to_add": text[:12000], "return_shape": shape}, ensure_ascii=False)
    parsed = _gemini_json(system, user, 2500, 0.1, mode="fast")
    # flash-lite now and then wraps the object in a one-element list. Read
    # through that rather than treating it as "nothing changes", which is
    # the one answer here that would look like the feature not working.
    if isinstance(parsed, list):
        parsed = next((x for x in parsed if isinstance(x, dict)), None)
    if not isinstance(parsed, dict):
        raise ValueError("amendment reply was not an object")
    return parsed


def _amend_course_outline(user_id, course, text, label="Added by the student"):
    """Add `text` to a course's outline on file and apply what it changes.
    Returns {"changed": [...], "summary": str}. Raises ValueError with a
    sentence for the student when it cannot."""
    course = _normalize_course_code(course)
    text = _sanitize_extracted_text(text or "").strip()
    if len(text) < 20:
        raise ValueError("Paste the text you want added to the outline -- the announcement or the sentence -- and say what course it is for.")
    profile = CourseOutlineProfile.query.filter_by(user_id=user_id, course_full=course).first()
    if not profile:
        raise ValueError(f"{course} has no outline on file yet. Add the outline first (grade calculator → add the course outline), then add this to it.")
    try:
        analysis = json.loads(profile.grading_json or "{}")
    except Exception:
        analysis = {}
    if not isinstance(analysis, dict):
        analysis = {}
    try:
        edits = _outline_amendment_edits(course, analysis, text)
    except Exception as exc:
        app.logger.warning("Outline amendment read failed for %s: %s", course, exc)
        if _looks_like_quota_error(exc):
            raise ValueError("Nexora's AI has hit its usage limit for now, so it could not read this. Please try again later.")
        raise ValueError("Nexora could not read that just now. Please try again in a minute.")
    # The addendum itself is kept, in the student's words, on the policy and
    # on the outline text -- so Ask can quote it and a later re-analysis of
    # the outline still sees it.
    stamp = datetime.utcnow().isoformat(timespec="seconds") + "Z"
    addenda = analysis.get("addenda") if isinstance(analysis.get("addenda"), list) else []
    addenda.append({"at": stamp, "label": label, "text": text[:6000]})
    analysis["addenda"] = addenda[-20:]
    row = _outline_row_for(user_id, course, profile)
    if row is not None:
        marker = f"\n\n===== {label.upper()} ({stamp[:10]}) =====\n"
        if text not in (row.content_text or ""):
            row.content_text = (row.content_text or "") + marker + text
            row.updated_at = datetime.utcnow()
    data = {
        "add_components": edits.get("add_components") if isinstance(edits.get("add_components"), list) else [],
        "components": edits.get("components") if isinstance(edits.get("components"), dict) else {},
        "add_pass_rules": edits.get("add_pass_rules") if isinstance(edits.get("add_pass_rules"), list) else [],
        "remove_components": edits.get("remove_components") if isinstance(edits.get("remove_components"), list) else [],
        "rules": edits.get("rules") if isinstance(edits.get("rules"), list) else [],
    }
    # A row the amendment replaces keeps its grade row if a mark was entered
    # on it (the correction code never destroys a mark). The calculator reads
    # rows, so the student is told rather than left with two entries.
    kept = []
    for name in data["remove_components"]:
        row = next((r for r in GradeEntry.query.filter_by(user_id=user_id, course_full=course).all()
                    if _grade_key(r.name) == _grade_key(name)), None)
        if row is not None and row.score is not None:
            kept.append(f"{row.name} still carries the mark you entered ({row.score:g}/{row.max_score:g}); "
                        f"remove it in the course workspace if the new entries now cover it")
    changed = _apply_outline_edits(user_id, course, profile, analysis, data)
    if changed:
        changed.extend(kept)
    if not changed:
        # Nothing structural, but the words are on file: save that much.
        profile.grading_json = json.dumps(analysis, ensure_ascii=False)
        profile.updated_at = datetime.utcnow()
        db.session.commit()
    summary = str(edits.get("summary") or "").strip()[:400]
    return {"changed": changed, "summary": summary}


def _outline_revision_edits(course, analysis, instruction):
    """Turn a student's sentence into edits in `_apply_outline_edits`'s shape.

    Deliberately the same shape as the correction route and the amendment
    reader: one applier, so a change made by talking takes exactly the road a
    change made by typing in the form does -- including the part that never
    deletes an entered mark.
    """
    components = [{"name": c.get("name"), "weight": c.get("weight"),
                   "category": c.get("category")}
                  for c in (analysis.get("components") or []) if isinstance(c, dict)]
    system = (
        "A university student is telling you what is wrong with the grading scheme Nexora "
        "extracted from their course outline. Return ONLY the edits they are asking for, as "
        "strict JSON in the return_shape given.\n"
        "1. Do what they asked and nothing else. Never add, remove or reweight anything they "
        "did not mention.\n"
        "2. Use the EXACT existing component names in components, remove_components and "
        "rename_components. Never invent a name that is not in current_components.\n"
        "3. \"Remove X\" means put X in remove_components. \"Rename X to Y\" means "
        "rename_components {X: Y}. \"X is worth N\" means components {X: N}.\n"
        "4. If they ask for something you cannot express as these edits, leave the lists empty "
        "and say so in summary. Never approximate.\n"
        "5. If they ask to remove a whole group (\"drop all the labs\"), list every matching "
        "existing component by name in remove_components.\n"
        "6. understood is one sentence repeating back what you think they asked for, in their "
        "own terms. summary is one plain sentence describing the edits you returned."
    )
    shape = {
        "components": {"existing component name": 0},
        "add_components": [{"name": "string", "weight": 0, "category": "string", "notes": "string"}],
        "remove_components": ["existing component name"],
        "rename_components": {"existing component name": "new name"},
        "add_pass_rules": [{"components": ["existing component name"], "minimum_percent": 0,
                            "message": "string"}],
        "pass_mark": 0,
        "rules": ["string"],
        "understood": "string",
        "summary": "string",
    }
    user = json.dumps({"course": course, "current_components": components,
                       "current_rules": (analysis.get("rules") or [])[:30],
                       "pass_mark": analysis.get("pass_mark"),
                       "request": str(instruction or "")[:4000],
                       "return_shape": shape}, ensure_ascii=False)
    parsed = _gemini_json(system, user, 2000, 0.1, mode="quick")
    # flash-lite wraps its object in a one-element list now and then. Reading
    # through that rather than treating it as "nothing changes" -- the one
    # wrong answer that looks exactly like the feature not working.
    if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
        parsed = parsed[0]
    return parsed if isinstance(parsed, dict) else {}


def _revision_edits_against_scheme(analysis, edits):
    """Keep only the edits that name something this scheme actually has.

    The apply call makes a round trip through the browser, so what comes back
    is checked rather than trusted -- the `recourse` rule. A name that is not
    in the scheme is dropped rather than created, because the student
    confirmed a change to a component they could SEE, and silently inventing a
    new one is not what they agreed to.
    """
    known = {_assessment_key(c.get("name")): str(c.get("name"))
             for c in (analysis.get("components") or []) if isinstance(c, dict) and c.get("name")}
    clean, dropped = {}, []

    def _resolve(name):
        return known.get(_assessment_key(name))

    weights = edits.get("components") if isinstance(edits.get("components"), dict) else {}
    out_weights = {}
    for name, value in weights.items():
        real = _resolve(name)
        try:
            number = float(value)
        except (TypeError, ValueError):
            dropped.append(str(name)); continue
        if real is None or not (0 <= number <= 100):
            dropped.append(str(name)); continue
        out_weights[real] = number
    if out_weights:
        clean["components"] = out_weights

    removes = [r for r in (edits.get("remove_components") or []) if str(r).strip()]
    out_removes = []
    for name in removes:
        real = _resolve(name)
        (out_removes.append(real) if real else dropped.append(str(name)))
    if out_removes:
        clean["remove_components"] = out_removes

    renames = edits.get("rename_components") if isinstance(edits.get("rename_components"), dict) else {}
    out_renames = {}
    for name, new in renames.items():
        real = _resolve(name)
        if real and str(new).strip():
            out_renames[real] = str(new).strip()[:255]
        else:
            dropped.append(str(name))
    if out_renames:
        clean["rename_components"] = out_renames

    for key in ("add_components", "add_pass_rules", "rules"):
        value = edits.get(key)
        if isinstance(value, list) and value:
            clean[key] = value
    if edits.get("pass_mark") not in (None, ""):
        try:
            mark = float(edits["pass_mark"])
            if 0 <= mark <= 100:
                clean["pass_mark"] = mark
        except (TypeError, ValueError):
            pass
    return clean, dropped


def _outline_states_weight(source_text, name, weight):
    """The outline's own line about `name`, when it states a DIFFERENT weight.

    This is "confirm with the schema first". A student setting the midterm to
    0 when their outline says 30 is usually right -- outlines are amended,
    sections are cancelled -- but they should see the sentence they are
    overruling before Nexora overrules it for them.
    """
    body = re.sub(r"[ \t]+", " ", str(source_text or ""))
    if not body.strip() or not str(name or "").strip():
        return ""
    words = [w for w in re.split(r"[^A-Za-z0-9]+", str(name)) if len(w) > 2][:3]
    if not words:
        return ""
    pattern = r"[^\n]*" + r"[^\n]{0,40}?".join(re.escape(w) for w in words) + r"[^\n]*"
    for line in re.finditer(pattern, body, re.I):
        text = line.group(0).strip()
        # A line about a THRESHOLD is not a line about a weight. Quoting
        # "students must get at least 50% on the final examination" as
        # evidence that the final is worth 50% is confidently wrong in exactly
        # the way this codebase keeps paying for -- it reads as the outline
        # stating a weight when it states a pass mark. Caught in the browser.
        if re.search(r"\b(at\s+least|minimum|min\b|no\s+less|must\s+(get|score|obtain|achieve)"
                     r"|to\s+pass|or\s+higher|or\s+better)\b", text, re.I):
            continue
        stated = re.findall(r"(\d{1,3}(?:\.\d+)?)\s*%|\b(\d{1,3}(?:\.\d+)?)\s*$", text)
        numbers = [float(a or b) for a, b in stated if (a or b)]
        if not numbers:
            continue
        if any(abs(n - float(weight)) < 0.01 for n in numbers):
            return ""       # the outline already agrees; nothing to warn about
        return text[:200]
    return ""


def _outline_revision_warnings(user_id, course, analysis, edits, source_text=""):
    """What the student should know BEFORE this is applied.

    Every one of these is computed from facts the server holds. None is asked
    of the model: a warning that depends on the model noticing is not a
    warning, it is a hope.
    """
    warnings = []
    components = [c for c in (analysis.get("components") or []) if isinstance(c, dict)]
    rows = {_assessment_key(r.name): r for r in GradeEntry.query.filter_by(
        user_id=user_id, course_full=course).all()}

    removes = [str(n) for n in (edits.get("remove_components") or [])]
    for name in removes:
        row = rows.get(_assessment_key(name))
        if row is not None and row.score is not None:
            warnings.append(
                "%s has a mark you entered (%g/%g). Nexora keeps the mark, but it will no "
                "longer count toward your grade." % (name, row.score, row.max_score or 100))

    # Anything else that names a component about to disappear. A rule left
    # pointing at nothing is how a scheme starts failing a student for a
    # requirement nobody can evaluate -- `_evaluate_pass_rules` again.
    remove_keys = {_assessment_key(n) for n in removes}
    if remove_keys:
        referring = set()
        for rule in (analysis.get("selection_rules") or []) + (analysis.get("derived_components") or []):
            if isinstance(rule, dict):
                for member in (rule.get("components") or []):
                    if _assessment_key(member) in remove_keys:
                        referring.add(str(rule.get("name") or rule.get("output_component")
                                           or "a grading rule"))
        for option in (analysis.get("grading_options") or []):
            if not isinstance(option, dict):
                continue
            for comp in (option.get("components") or []):
                if isinstance(comp, dict) and _assessment_key(_component_source_name(comp)) in remove_keys:
                    referring.add(str(option.get("option_name") or "an alternative scheme"))
        for where in sorted(referring):
            warnings.append('"%s" refers to something you are removing; it will be updated to '
                            "leave it out." % where)

    # Does the scheme still add up? The one error nobody sees until a grade is
    # wrong. Bonus weight is excluded, the way `_check_total` already does it.
    after = {}
    for comp in components:
        after[_assessment_key(comp.get("name"))] = (str(comp.get("name")), float(comp.get("weight") or 0),
                                                    str(comp.get("category") or ""))
    for name, weight in (edits.get("components") or {}).items():
        key = _assessment_key(name)
        if key in after:
            after[key] = (after[key][0], float(weight), after[key][2])
    for name in removes:
        after.pop(_assessment_key(name), None)
    for comp in (edits.get("add_components") or []):
        if isinstance(comp, dict) and comp.get("name"):
            after[_assessment_key(comp.get("name"))] = (
                str(comp.get("name")), float(comp.get("weight") or 0), str(comp.get("category") or ""))
    total = sum(w for _n, w, cat in after.values()
                if not re.search(r"bonus|extra\s*credit", cat or "", re.I))
    if after and abs(total - 100.0) > 0.5:
        warnings.append("After this change the weights add up to %g%%, not 100%%." % round(total, 2))

    # And the part that gives the feature its name: show them the sentence
    # they are overruling.
    for name, weight in (edits.get("components") or {}).items():
        quote = _outline_states_weight(source_text, name, weight)
        if quote:
            warnings.append('Your outline says: "%s" -- you are setting %s to %g%%.'
                            % (quote, name, float(weight)))
    return warnings


def _outline_revision_preview(analysis, edits):
    """The component list as it would be afterwards, for the student to read."""
    rows = []
    removes = {_assessment_key(n) for n in (edits.get("remove_components") or [])}
    renames = {_assessment_key(k): v for k, v in (edits.get("rename_components") or {}).items()}
    weights = {_assessment_key(k): v for k, v in (edits.get("components") or {}).items()}
    for comp in (analysis.get("components") or []):
        if not isinstance(comp, dict):
            continue
        key = _assessment_key(comp.get("name"))
        if key in removes:
            rows.append({"name": str(comp.get("name")), "weight": float(comp.get("weight") or 0),
                         "state": "removed"})
            continue
        name = renames.get(key) or str(comp.get("name"))
        weight = float(weights[key]) if key in weights else float(comp.get("weight") or 0)
        state = "changed" if (key in weights or key in renames) else "kept"
        rows.append({"name": name, "weight": weight, "state": state})
    for comp in (edits.get("add_components") or []):
        if isinstance(comp, dict) and comp.get("name"):
            rows.append({"name": str(comp.get("name")), "weight": float(comp.get("weight") or 0),
                         "state": "added"})
    return rows


@app.route("/api/course/<course_code>/outline/revise", methods=["POST"])
@ai_limit
@login_required
@requires_active
def revise_course_outline(course_code):
    """Change the grading scheme by describing the change.

    Previews by default and WRITES NOTHING. The student sends it back with
    `apply` once they have read the warnings -- the calendar assistant's
    split, and the reason it is safe to let a sentence rewrite the thing that
    decides someone's grade.
    """
    course = _normalize_course_code(course_code)
    user_id = current_user.id
    body = request.get_json(silent=True) or {}
    instruction = str(body.get("instruction") or "").strip()
    profile = CourseOutlineProfile.query.filter_by(user_id=user_id, course_full=course).first()
    if not profile:
        return jsonify({"error": "There is no grading scheme on file for this course yet."}), 404
    try:
        analysis = json.loads(profile.grading_json or "{}")
    except (ValueError, TypeError):
        analysis = {}
    if not isinstance(analysis, dict) or not analysis.get("components"):
        return jsonify({"error": "There is no grading scheme on file for this course yet."}), 404

    row = _outline_row_for(user_id, course, profile)
    source_text = (row.content_text or "") if row is not None else ""

    if body.get("apply"):
        # Apply exactly what was previewed, re-checked against the scheme --
        # the round trip through the browser is not trusted.
        raw = body.get("edits") if isinstance(body.get("edits"), dict) else {}
        edits, dropped = _revision_edits_against_scheme(analysis, raw)
        if not edits:
            return jsonify({"error": "Nothing in that change could be applied to this scheme."}), 422
        changed = _apply_outline_edits(user_id, course, profile, analysis, edits)
        return jsonify({"ok": True, "applied": True, "changed": changed,
                        "dropped": dropped, "analysis": analysis})

    if not instruction:
        return jsonify({"error": "Describe what you want changed."}), 400
    try:
        edits = _outline_revision_edits(course, analysis, instruction)
    except Exception as exc:
        app.logger.warning("Outline revision read failed for %s: %s", course, exc)
        if _looks_like_quota_error(exc):
            return jsonify({"error": "Nexora's AI has hit its usage limit for now. "
                                     "Please try again later."}), 429
        return jsonify({"error": "Nexora could not read that just now. "
                                 "Please try again in a minute."}), 503
    clean, dropped = _revision_edits_against_scheme(analysis, edits)
    return jsonify({
        "ok": True,
        "applied": False,
        # Shown on the page. A misread instruction reshapes the thing that
        # decides a grade and would look completely authoritative doing it --
        # the same reason `/api/study-plan/ask` returns `understood`.
        "understood": str(edits.get("understood") or "")[:400],
        "summary": str(edits.get("summary") or "")[:400],
        "edits": clean,
        "dropped": dropped,
        "warnings": _outline_revision_warnings(user_id, course, analysis, clean, source_text),
        "preview": _outline_revision_preview(analysis, clean),
    })


@app.route("/api/course/<course_code>/outline/amend", methods=["POST"])
@ai_limit
@login_required
@requires_active
def amend_course_outline(course_code):
    """Add a piece of text -- an announcement, an email -- to the outline on
    file and apply whatever it changes about the grading scheme."""
    course = _normalize_course_code(course_code)
    body = request.get_json(silent=True) or {}
    try:
        result = _amend_course_outline(current_user.id, course, str(body.get("text") or ""))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 422
    profile = CourseOutlineProfile.query.filter_by(user_id=current_user.id, course_full=course).first()
    try:
        analysis = json.loads(profile.grading_json or "{}") if profile else {}
    except Exception:
        analysis = {}
    return jsonify({"ok": True, "changed": result["changed"], "summary": result["summary"], "analysis": analysis})


@app.route("/api/course/<course_code>/outline/confirm", methods=["POST"])
@login_required
def confirm_course_outline_policy(course_code):
    course=_normalize_course_code(course_code)
    profile=CourseOutlineProfile.query.filter_by(user_id=current_user.id,course_full=course).first()
    if not profile:
        return jsonify({'error':'Analyze a course outline first.'}),404
    try: analysis=json.loads(profile.grading_json or '{}')
    except Exception: analysis={}
    analysis['confirmed']=True
    analysis['confirmed_at']=datetime.utcnow().isoformat()+'Z'
    profile.grading_json=json.dumps(analysis,ensure_ascii=False)
    profile.updated_at=datetime.utcnow()
    db.session.commit()
    return jsonify({'ok':True})


_STUDY_TOOL_BRIEFS = {
    "summary": (
        "Write the summary a strong teaching assistant would hand a student the night before a test. "
        "Follow the material's own order. For each key concept: name it the way the lecture does, explain it in "
        "plain words as if to a student meeting it for the first time, say why it matters or where it is used, and "
        "give the material's own example when there is one. Define every technical term the first time it appears. "
        "Keep the slide or page reference the material gives. The overview is three or four sentences that say what "
        "the lecture was about and how its parts connect. Takeaways are the six to ten things most likely to be "
        "examined, each one sentence, each something a student could be asked."
    ),
    "flashcards": (
        "Write flashcards a student would actually drill with. One idea per card. The front is a question or a term, "
        "never a heading; the back is the answer in one to three sentences, in plain words, with the material's own "
        "example where it helps. Cover every concept in the material, not only the first half. Include cards for "
        "definitions, for 'why' and 'when' questions, and for the distinctions the lecture draws between similar "
        "things -- those are what tests ask. Keep the slide or page reference on each card."
    ),
    "quiz": (
        "Write a quiz that tests understanding, not recall of phrasing. Four options each, exactly one correct, and "
        "the wrong options must be plausible -- the mistakes a student would actually make. Mix the kinds of question: "
        "define, apply to a small scenario, pick the exception, predict what happens. Cover the whole material. The "
        "explanation says why the right answer is right AND why the tempting wrong one is wrong, in plain words. "
        "Keep the slide or page reference."
    ),
    "study_guide": (
        "Write a study guide a student can revise from without the slides. Sections follow the material's order; each "
        "one explains its topic in plain words, with definitions, the material's own examples, and how it connects to "
        "the sections around it. Key takeaways are the ideas to know cold. Practice prompts are questions a student "
        "should be able to answer from memory before an exam -- write ones that need understanding, not lookup."
    ),
}


def _study_tool_prompt(artifact_type, schema, course, title):
    """The system prompt for one study tool.

    It was one sentence -- "create a high-quality summary" -- and the output
    read like one: a list of headings with a clause each. A good summary,
    flashcard set or quiz is a specific thing, and the model has to be told
    what it is. The rules that hold for all four: every item grounded in the
    material, nothing invented, plain words, the student's level, and the
    material's own slide or page references kept so a card can be checked
    against the source.
    """
    brief = _STUDY_TOOL_BRIEFS.get(artifact_type, _STUDY_TOOL_BRIEFS["summary"])
    return (
        f"You are a strong university teaching assistant for {course}. The material is titled \"{title}\". "
        f"{brief} "
        "Write for a student who attended the lecture but is not yet confident with it: plain words, no filler, "
        "no praise of the material, and never a fact that is not in it. If the material is a slide deck, use its "
        "slide numbers; if a document, its section or page. "
        f"Return strict JSON matching exactly this shape and nothing else: {schema}"
    )


@app.route("/api/course/<course_code>/study-tools/generate", methods=["POST"])
@ai_limit
@login_required
@requires_active
def generate_study_tool(course_code):
    course=_normalize_course_code(course_code)
    data=request.get_json(silent=True) or {}
    source_uid=str(data.get('source_uid') or '')
    artifact_type=str(data.get('artifact_type') or 'flashcards').lower()
    if artifact_type not in {'flashcards','quiz','study_guide','summary'}:
        return jsonify({"error":"Unsupported study tool."}),400
    row=CourseContent.query.filter_by(user_id=current_user.id,course_full=course,source_uid=source_uid).first()
    if not row:
        return jsonify({"error":"Choose a synced lecture or resource first."}),404
    if len((row.content_text or '').strip()) < 120:
        # Canvas can be read here and now. Only Brightspace needs the browser.
        if not _canvas_fill_content(current_user, row):
            return jsonify({"needs_content":True,"content_request":_outline_request(row),"answer":f"Reading {row.title} from Brightspace…"}),409
    schemas={
      'flashcards':'{"title":"","cards":[{"front":"","back":"","source":"Slide 1"}]}',
      'quiz':'{"title":"","questions":[{"question":"","options":["A","B","C","D"],"answer":0,"explanation":"","source":"Slide 1"}]}',
      'study_guide':'{"title":"","sections":[{"heading":"","content":"","source":"Slide 1"}],"key_takeaways":[],"practice_prompts":[]}',
      'summary':'{"title":"","overview":"","key_concepts":[{"concept":"","explanation":"","source":"Slide 1"}],"takeaways":[]}'
    }
    instruction=_study_tool_prompt(artifact_type, schemas[artifact_type], course, row.title)
    used_fallback = False
    try:
        # "fast": flash-lite first. A summary does not need a thinking model,
        # and the default chain was measured at 46.8s for one lecture.
        parsed=_gemini_json(instruction, _sanitize_extracted_text(row.content_text)[:120000], 5000, 0.35, mode="fast")
        if not isinstance(parsed, dict):
            raise ValueError('Invalid study-tool response')
    except Exception as exc:
        app.logger.warning('Gemini study tool generation failed; using deterministic fallback: %s', exc)
        parsed=_local_study_artifact(artifact_type, row.title, row.content_text)
        used_fallback = True
    existing=StudyArtifact.query.filter_by(user_id=current_user.id,course_full=course,source_uid=row.source_uid,artifact_type=artifact_type).first()
    if not existing:
        existing=StudyArtifact(id=uuid4().hex,user_id=current_user.id,course_full=course,source_uid=row.source_uid,artifact_type=artifact_type)
        db.session.add(existing)
    existing.source_title=row.title; existing.title=str(parsed.get('title') or f"{row.title} {artifact_type}")[:500]; existing.data_json=json.dumps(parsed,ensure_ascii=False); existing.updated_at=datetime.utcnow()
    db.session.commit()
    return jsonify({"ok":True,"fallback":used_fallback,"artifact":{"id":existing.id,"type":artifact_type,"title":existing.title,"data":parsed}})


@app.route("/api/course/<course_code>/study-tools", methods=["GET"])
@login_required
def list_study_tools(course_code):
    course=_normalize_course_code(course_code)
    rows=StudyArtifact.query.filter_by(user_id=current_user.id,course_full=course).order_by(StudyArtifact.updated_at.desc()).all()
    out=[]
    for r in rows:
        try: payload=json.loads(r.data_json or '{}')
        except Exception: payload={}
        out.append({"id":r.id,"type":r.artifact_type,"title":r.title,"source_title":r.source_title,"data":payload})
    return jsonify({"artifacts":out})


@app.route("/api/sync/extension-key", methods=["GET", "POST"])
@login_required
def extension_key():
    if request.method == "POST" or not current_user.extension_token:
        current_user.extension_token = secrets.token_urlsafe(32)
        db.session.commit()
    return jsonify({"token": current_user.extension_token})


@app.route("/api/course/<course_code>/visibility", methods=["POST"])
@login_required
def course_visibility(course_code):
    """Remove a course and all of its Nexora data, while keeping a tombstone so sync cannot re-add it."""
    course = _normalize_course_code(course_code)
    data = request.get_json(silent=True) or {}
    action = str(data.get("action") or "hide").lower()

    if action == "restore":
        HiddenCourse.query.filter_by(user_id=current_user.id, course_code=course).delete(synchronize_session=False)
        rows = SyncedCourse.query.filter_by(user_id=current_user.id, course_code=course).all()
        for row in rows:
            row.is_hidden = False
        db.session.commit()
        return jsonify({"ok": True, "hidden": False, "course": course})

    tombstone = HiddenCourse.query.filter_by(user_id=current_user.id, course_code=course).first()
    if not tombstone:
        db.session.add(HiddenCourse(id=uuid4().hex, user_id=current_user.id, course_code=course))

    deleted = {}
    for model, name, field in [
        (SyncedCourse, "courses", SyncedCourse.course_code),
        (CourseContent, "content", CourseContent.course_full),
        (AcademicUpdate, "updates", AcademicUpdate.course_full),
        (GradeEntry, "grades", GradeEntry.course_full),
        (CourseOutlineProfile, "outline_profiles", CourseOutlineProfile.course_full),
        (StudyArtifact, "study_artifacts", StudyArtifact.course_full),
        (SyncedFile, "files", SyncedFile.course_full),
        (Task, "tasks", Task.course_full),
    ]:
        deleted[name] = model.query.filter(model.user_id == current_user.id, field == course).delete(synchronize_session=False)

    db.session.commit()
    return jsonify({"ok": True, "hidden": True, "course": course, "deleted": deleted})


@app.route("/api/sync/courses", methods=["POST"])
@csrf_exempt   # bearer token, no cookie -- see `csrf_exempt`
def sync_courses():
    user = _extension_user_from_request()
    if not user:
        return jsonify({"error": "Invalid or missing extension token."}), 401
    access = _entitlement(user)
    if not access["active"]:
        # This is the read-only state, seen from the extension's side: what is
        # already imported stays, and nothing new arrives.
        return jsonify({"error": access["message"], "subscription_required": True}), 402

    payload = request.get_json(silent=True) or {}
    courses = payload.get("courses") or []
    if not isinstance(courses, list):
        return jsonify({"error": "courses must be a list."}), 400

    result = _import_courses(user, courses)
    # A discovery run reports everything the student asked Nexora to hold, so
    # it is authoritative -- but only for the LMS it came from, and only when
    # the extension could read the enrolments API. See _prune_courses.
    if payload.get("replace") and payload.get("complete") and courses:
        result.update(_prune_courses(user, courses, payload.get("origin")))
    return jsonify({"ok": True, **result})


def _prune_courses(user, courses, origin):
    """Make an import authoritative for the LMS it came from.

    Importing only added and updated, so choosing "only Fall 2026" left every
    course a previous sync had stored -- a student who asked for one term kept
    four years of courses and could not tell the choice had been honoured at
    all. Worse, the content sync then walked all of them, because it reads the
    course list back from the server rather than from what was just discovered.

    Scoped by origin so a Brightspace sync never deletes a Canvas course, and
    gated on `complete` by the caller so the DOM fallback -- which can only see
    one term -- can never delete the rest.

    GradeEntry and CourseOutlineProfile are deliberately left alone. Those are
    the student's own marks and the policy they confirmed; re-importing the
    term reattaches them. Only LMS-derived rows go.
    """
    origin = str(origin or "").rstrip("/")
    if not origin:
        return {"removed": 0}
    keep = {str(c.get("source_uid") or "") for c in courses if isinstance(c, dict)}
    doomed = []
    for row in SyncedCourse.query.filter_by(user_id=user.id).all():
        url = str(row.brightspace_url or "")
        if url != origin and not url.startswith(origin + "/"):
            continue
        if str(row.source_uid or "") in keep:
            continue
        doomed.append(row)
    if not doomed:
        return {"removed": 0}
    codes = {row.course_code for row in doomed}
    for row in doomed:
        db.session.delete(row)
    db.session.flush()
    # A code can be shared by two org units (a merged section); only clear the
    # material once nothing still holds that code.
    for code in codes:
        if SyncedCourse.query.filter_by(user_id=user.id, course_code=code).first():
            continue
        CourseContent.query.filter_by(user_id=user.id, course_full=code).delete(synchronize_session=False)
        AcademicUpdate.query.filter_by(user_id=user.id, course_full=code).delete(synchronize_session=False)
    db.session.commit()
    return {"removed": len(doomed)}


def _import_courses(user, courses):
    """Upsert a list of courses for one student.

    Also where a referral is paid out: the friend has now imported their
    courses, which is the first thing that proves the account is a person
    rather than an address someone typed to farm free months.

    Called by the extension's sync route and by the Canvas sync, so a course
    imported from either LMS is stored identically.
    """
    counts = {"added": 0, "updated": 0, "unchanged": 0}
    imported = []
    if courses:
        _credit_referrer(user)
    for item in courses[:COURSE_IMPORT_MAX]:
        url = str(item.get("brightspace_url") or item.get("url") or "").strip()[:4000]
        raw_code = str(item.get("course_code") or item.get("code") or item.get("title") or "OTHER")
        code = _normalize_course_code(raw_code)
        if HiddenCourse.query.filter_by(user_id=user.id, course_code=code).first():
            counts["unchanged"] += 1
            continue
        name = str(item.get("course_name") or item.get("name") or item.get("title") or code).strip()[:1000]
        # Defensive cleanup for raw Brightspace cross-list/section metadata.
        name = re.sub(r"^\s*(Merge|Crosslist)\s+", "", name, flags=re.I)
        name = re.sub(r"\[[\d:\s,]+\]", " ", name)
        name = re.sub(r"\bXLS[A-Z0-9_-]+\b", " ", name, flags=re.I)
        name = re.sub(r"\bSP[_-]?\d+\b", " ", name, flags=re.I)
        name = re.sub(r"\b(Fall|Winter|Summer|Spring)\s+20\d{2}\b", " ", name, flags=re.I)
        name = re.sub(r"\((LEC|LAB|TUT|SEM|DIS|PRA)(?:\s+[^)]*)?\)", " ", name, flags=re.I)
        name = re.sub(r"^[\s,._-]+|[\s,._-]+$", "", re.sub(r"\s+", " ", name)).strip() or code
        source_uid = str(item.get("source_uid") or url or f"{code}|{name}")[:255]
        incoming_image = str(item.get("image_url") or "")[:4000]
        data = {
            "course_code": code,
            "course_name": name,
            "term": str(item.get("term") or "")[:120],
            "instructor": str(item.get("instructor") or "")[:255],
            "image_url": incoming_image,
            "brightspace_url": url,
        }
        # An org unit is the identity; a course CODE is not. Matching on the
        # code as a fallback meant every offering of the same code collapsed
        # into ONE row -- a student with 37 enrolments kept 11, and whichever
        # offering happened to be imported last won the name and the term. It
        # was silent, and it cost the content sync too, because that walks the
        # course list read back from the server: a course with no row is never
        # scraped, so its outline, materials and announcements never arrive.
        #
        # `_prune_courses` already assumed this ("a code can be shared by two
        # org units"), and every consumer groups by code anyway, so two
        # offerings still show as one card on the dashboard.
        existing = SyncedCourse.query.filter_by(user_id=user.id, source_uid=source_uid).first()
        if existing and not incoming_image:
            data["image_url"] = existing.image_url or ""
        fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        if existing:
            if existing.source_hash == fingerprint:
                counts["unchanged"] += 1
            else:
                existing.source_uid = source_uid
                existing.course_code = code
                existing.course_name = name
                existing.term = data["term"]
                existing.instructor = data["instructor"]
                existing.image_url = data["image_url"]
                existing.brightspace_url = url
                existing.source_hash = fingerprint
                existing.updated_at = datetime.utcnow()
                counts["updated"] += 1
        else:
            # A training or service shell is stored, not dropped: it keeps its
            # name, its term and its Brightspace link, so the dashboard can
            # list it under "Filed as non-academic" with a Restore button and
            # a wrong guess costs one click. A `HiddenCourse` tombstone would
            # mean no row at all, and with no row there is nothing for the
            # student to restore -- which was the whole reason this is allowed
            # to guess. Set on CREATION only, so a restore survives every
            # later sync.
            db.session.add(SyncedCourse(
                id=uuid4().hex, user_id=user.id, source_uid=source_uid,
                course_code=code, course_name=name, term=data["term"],
                instructor=data["instructor"], image_url=data["image_url"],
                brightspace_url=url, source_hash=fingerprint,
                is_hidden=_looks_non_academic(code, name),
            ))
            counts["added"] += 1
            db.session.add(AcademicUpdate(
                id=uuid4().hex, user_id=user.id, course_full=code,
                update_type="new_course", title=f"Course imported: {code}",
                detail=name, related_uid=source_uid,
            ))
        imported.append({"course_code": code, "course_name": name, "brightspace_url": url})

    db.session.commit()

    # What the extension reported as "62 imported" was the number it discovered,
    # while the dashboard showed the rows that exist -- fewer whenever two org
    # units normalise to one code, or a course carries a removal tombstone. Both
    # were true and they answered different questions, so the count the student
    # will see on their dashboard is returned here and reported instead.
    hidden = {h.course_code for h in HiddenCourse.query.filter_by(user_id=user.id).all()}
    stored = sum(1 for c in SyncedCourse.query.filter_by(user_id=user.id).all()
                 if not bool(getattr(c, "is_hidden", False)) and c.course_code not in hidden)

    # `found` is what the LMS offered, `stored` is what Nexora now holds. They
    # are allowed to differ -- a hidden course, a tombstone -- but a student
    # pressing sync must be able to SEE that they differ. Reporting only one of
    # them is how "37 courses" sat in the extension for weeks beside a
    # dashboard showing 11.
    result = {**counts, "courses": imported, "found": len(courses or []),
              "stored": stored}
    # Silence is what made the last one expensive. If a payload was too large to
    # take whole, the answer says so instead of letting the student wonder why a
    # course they can see in Brightspace is not in Nexora.
    if len(courses or []) > COURSE_IMPORT_MAX:
        result["truncated"] = len(courses) - COURSE_IMPORT_MAX
    return result


@app.route("/api/sync/status")
def extension_sync_status():
    user = _extension_user_from_request()
    if not user:
        return jsonify({"error": "Invalid or missing extension token."}), 401
    access = _entitlement(user)
    if not access["active"]:
        # This is the read-only state, seen from the extension's side: what is
        # already imported stays, and nothing new arrives.
        return jsonify({"error": access["message"], "subscription_required": True}), 402
    hidden_codes = {h.course_code for h in HiddenCourse.query.filter_by(user_id=user.id).all()}
    courses = [c for c in SyncedCourse.query.filter_by(user_id=user.id).order_by(SyncedCourse.updated_at.desc()).all() if c.course_code not in hidden_codes]
    content_total = CourseContent.query.filter_by(user_id=user.id).filter(~CourseContent.course_full.in_(hidden_codes) if hidden_codes else True).count()
    return jsonify({
        "ok": True,
        "course_count": len(courses),
        "content_count": content_total,
        "courses": [{
            "code": c.course_code, "name": c.course_name, "image_url": c.image_url,
            "source_uid": c.source_uid, "url": c.brightspace_url, "updated_at": c.updated_at.isoformat() if c.updated_at else ""
        } for c in courses]
    })


@app.route("/api/sync/content", methods=["POST"])
@csrf_exempt   # bearer token, no cookie
def sync_course_content():
    user = _extension_user_from_request()
    if not user:
        return jsonify({"error": "Invalid or missing extension token."}), 401
    access = _entitlement(user)
    if not access["active"]:
        # This is the read-only state, seen from the extension's side: what is
        # already imported stays, and nothing new arrives.
        return jsonify({"error": access["message"], "subscription_required": True}), 402

    payload = request.get_json(silent=True) or {}
    if not isinstance(payload.get("items") or [], list):
        return jsonify({"error": "items must be a list."}), 400

    try:
        return jsonify({"ok": True, **_import_content(user, payload)})
    except Exception as exc:                                   # noqa: BLE001
        # S6: the failure has to be recorded OUTSIDE the transaction that
        # failed. `_import_content` commits once at the end, so an exception on
        # item 900 of 1,200 rolled back all 900 -- including the rows that
        # would have said the sync failed. The course simply stopped updating,
        # with no explanation anywhere. Same split `last_sync_attempt` already
        # uses for the calendar feed, and for the same reason.
        db.session.rollback()
        app.logger.exception("Content sync failed for user %s", user.id)
        _record_sync_failure(user, payload, exc)
        return jsonify({"error": "Nexora could not store this sync. It has been "
                                 "recorded; try again from the extension."}), 500


@app.route("/api/sync/grades", methods=["POST"])
@csrf_exempt   # bearer token, no cookie
def sync_grades():
    """The three D2L grades endpoints, as the extension read them.

    It sends what Brightspace returned and nothing else -- every line that
    interprets a grades payload lives on the server, once, the same rule the
    Canvas path follows. So a correction to the category-weight arithmetic or
    to the mapping tiers reaches every student on the next page load rather
    than waiting on a Web Store review.
    """
    user = _extension_user_from_request()
    if not user:
        return jsonify({"error": "Invalid or missing extension token."}), 401
    access = _entitlement(user)
    if not access["active"]:
        return jsonify({"error": access["message"], "subscription_required": True}), 402

    payload = request.get_json(silent=True) or {}
    course = _normalize_course_code(payload.get("course") or "")
    if not course or course == "OTHER":
        # Unlike content, a grade with no course cannot be filed under OTHER
        # and sorted out later: it would join to no outline, no component and
        # no scheme, so it is a mark nothing can ever read.
        return jsonify({"error": "A course code is required."}), 400
    definitions = payload.get("definitions") or []
    values = payload.get("values") or []
    categories = payload.get("categories") or []
    for name, value in (("definitions", definitions), ("values", values),
                        ("categories", categories)):
        if not isinstance(value, list):
            return jsonify({"error": "%s must be a list." % name}), 400

    try:
        rows = _brightspace_grade_rows(definitions, values, categories)
        counts = _import_grades(user, course, "brightspace", rows)
    except Exception as exc:                                     # noqa: BLE001
        db.session.rollback()
        app.logger.exception("Grade sync failed for user %s course %s: %s",
                             user.id, course, exc)
        return jsonify({"error": "Nexora could not store these grades."}), 500
    return jsonify({"ok": True, "course": course, **counts})


@app.route("/api/course/<course_code>/synced-grades", methods=["GET"])
@login_required
def synced_grades(course_code):
    return jsonify(_synced_grade_panel(current_user.id, _normalize_course_code(course_code)))


def _propose_grade_mappings(user_id, course):
    """Put the leftover grade items to a model, once each.

    Returns `(applied, proposed, asked)`. Only the items a model was SURE
    about are applied; the rest are stored as proposals with a yes and a no
    beside them, and an item nothing fits is marked so the question is never
    put twice.

    **Nothing here can reach an item the student settled, or one the string
    tiers placed.** It reads `_uncovered_gradebook_items`, so the only rows it
    can touch are the ones Nexora has already admitted it could not file.
    """
    pending = [x for x in _uncovered_gradebook_items(user_id, course) if x["unasked"]]
    if not pending:
        return 0, 0, 0
    catalogue, _analysis = _component_catalogue(user_id, course)
    names = [c["name"] for c in catalogue]
    if not names:
        return 0, 0, 0
    answers = _model_maps_gradebook_items(
        [(x["item_uid"], x["name"]) for x in pending], names, course)
    if not answers:
        return 0, 0, 0
    keys = {_grade_key(n): n for n in names}
    applied = proposed = asked = 0
    rows = {str(r.item_uid): r for r in
            SyncedGrade.query.filter_by(user_id=user_id, course_full=course).all()}
    for uid, (component, sure) in answers.items():
        row = rows.get(str(uid))
        if row is None or row.map_source in _STUDENT_DECIDED_MAP or row.mapped_to:
            continue
        asked += 1
        if not component:
            row.map_source = "nofit"
            row.suggested_to = ""
            continue
        match = keys.get(_grade_key(component))
        if not match:
            continue
        if sure:
            row.mapped_to = match[:255]
            row.map_source = "model"
            row.suggested_to = ""
            applied += 1
        else:
            row.mapped_to = ""
            row.map_source = "unsure"
            row.suggested_to = match[:255]
            proposed += 1
    db.session.commit()
    if applied:
        _apply_synced_grades(user_id, course, "brightspace", release=True)
    return applied, proposed, asked


@app.route("/api/course/<course_code>/synced-grades/propose", methods=["POST"])
@login_required
@ai_limit
def propose_synced_grade_mapping(course_code):
    """Ask a model about the items three string rules could not place.

    `ai_limit` because this reaches Gemini, and it is on THIS route rather
    than on the sync for the reason `/api/sync/auto` splits asking from
    doing: a first sync imports every course a student has ever taken, and a
    model call per course would spend the whole free key on the one path that
    must not be slow. Here the student is present, there is one course on
    screen, and a proposal they have to answer is worth the wait.

    POST, not GET: it spends quota and writes, so a prefetch must not do it.
    """
    course = _normalize_course_code(course_code)
    applied, proposed, asked = _propose_grade_mappings(current_user.id, course)
    return jsonify({"ok": True, "applied": applied, "proposed": proposed,
                    "asked": asked, **_synced_grade_panel(current_user.id, course)})


@app.route("/api/course/<course_code>/synced-grades/map", methods=["POST"])
@login_required
def map_synced_grade(course_code):
    """File a grade item the mapping tiers could not place -- once.

    `map_source = 'student'` is what makes it stick: every later sync
    recomputes the automatic tiers and leaves this one alone. Being asked the
    same question every half hour is not a feature.
    """
    course = _normalize_course_code(course_code)
    data = request.get_json(silent=True) or {}
    row = SyncedGrade.query.filter_by(user_id=current_user.id, course_full=course,
                                      item_uid=str(data.get("item_uid") or "")).first()
    if not row:
        return jsonify({"error": "That grade item is not on file."}), 404
    wanted = str(data.get("component") or "").strip()
    if not wanted:
        # "This is not part of my scheme." Remembered rather than re-asked,
        # and reversible: picking a component later overwrites it.
        row.mapped_to = ""
        row.map_source = "skip"
    else:
        catalogue, _analysis = _component_catalogue(current_user.id, course)
        match = next((c["name"] for c in catalogue
                      if _grade_key(c["name"]) == _grade_key(wanted)), "")
        if not match:
            return jsonify({"error": "There is no component called that on this course."}), 400
        row.mapped_to = match[:255]
        row.map_source = "student"
    db.session.commit()
    _apply_synced_grades(current_user.id, course, row.origin or "brightspace",
                         release=True)
    return jsonify({"ok": True, **_synced_grade_panel(current_user.id, course)})


@app.route("/api/course/<course_code>/synced-grades/resolve", methods=["POST"])
@login_required
def resolve_synced_grade(course_code):
    """The student choosing between their own mark and the LMS's.

    Two answers, and they are not symmetrical. "Use Brightspace" hands the row
    over and it tracks the LMS from now on. "Keep mine" sets
    `source = 'manual'`, which is the student having been ASKED and having
    said no -- different from the '' that means nobody ever recorded where the
    mark came from, and the reason the question is not put to them again on
    the next sync.
    """
    course = _normalize_course_code(course_code)
    data = request.get_json(silent=True) or {}
    component = str(data.get("component") or "").strip()
    choice = str(data.get("choice") or "").strip().lower()
    if choice not in ("lms", "mine"):
        return jsonify({"error": "Choose the Brightspace mark or your own."}), 400
    rows = (GradeEntry.query.filter_by(user_id=current_user.id, course_full=course)
            .all())
    entry = next((r for r in rows if _grade_key(r.name) == _grade_key(component)), None)
    if not entry:
        return jsonify({"error": "That component is not on this course."}), 404
    origin = "brightspace"
    for row in SyncedGrade.query.filter_by(user_id=current_user.id, course_full=course).all():
        if _grade_key(row.mapped_to) == _grade_key(component):
            origin = row.origin or origin
    entry.source = origin if choice == "lms" else "manual"
    entry.updated_at = datetime.utcnow()
    db.session.commit()
    _apply_synced_grades(current_user.id, course, origin, release=True)
    return jsonify({"ok": True, **_synced_grade_panel(current_user.id, course)})


def _adopt_reported_timezone(user, name):
    """Take a timezone a synced client reported, if the account has none.

    The extension and the Canvas API both know the student's zone, and both
    reach the server before the student has necessarily opened a Nexora page.
    Waiting for a page view meant the very first import -- the one that creates
    every deadline -- was dated in UTC. This is not guesswork: the browser and
    Canvas are each stating their own setting.

    An account that already has a zone is left alone. A student who has told
    Nexora where they are outranks a client reporting where it is.
    """
    valid = _valid_timezone(name)
    if not valid or (user.timezone or "").strip():
        return ""
    user.timezone = valid
    db.session.commit()
    return valid


def _import_deadlines(user, items, default_course=""):
    """Turn the due dates the extension scraped into calendar deadlines.

    The extension reads D2L's own `DueDate` for every assignment and quiz and
    sends it as `due_at`. Nothing consumed it: `CourseContent` has no column
    for a date, so it was dropped, and the only source of deadlines was the
    Brightspace *calendar feed* URL -- a separate step on the connect page that
    is easy to skip. A student who did exactly what the page told them to do
    ("install the extension, press Import my courses") got a calendar with no
    assignments or quizzes in it at all, and no indication anything was
    missing. That is the worst possible shape for this bug: an empty calendar
    looks like a calm week.

    Deliberately mirrors the feed importer rather than inventing a second
    scheme: same `group_id`, so an assignment that arrives from both the feed
    and the extension collapses into one card, and the same
    `sync_state == 'dismissed'` check, so deleting something the LMS gave you
    is not undone on the next sync.
    """
    zone = _user_zone(user)
    counts = {"added": 0, "updated": 0, "unchanged": 0}
    now_text = datetime.utcnow().isoformat()
    # Every title in THIS payload that is not itself an upload folder, so a
    # companion folds on the first sync rather than after the next one.
    payload_bases = {}
    for _it in items[:CONTENT_IMPORT_MAX]:
        _t = str(_it.get("title") or "").strip()
        if not _t or _dropbox_stem(_t):
            continue
        _c = _normalize_course_code(
            _it.get("course") or _it.get("course_full") or default_course or "OTHER")
        payload_bases.setdefault(_c, set()).add(base_title(_t))

    for item in items[:CONTENT_IMPORT_MAX]:
        kind_name = str(item.get("content_type") or "").strip().lower()
        if kind_name not in {"assignment", "quiz"}:
            continue
        title = str(item.get("title") or "").strip()
        due_iso = local_date_iso(item.get("due_at") or item.get("due_date"), zone)
        if not title or not due_iso:
            continue
        # The envelope's course is the fallback. `/api/sync/content` takes
        # `{"course": X, "items": [...]}` and the extension puts the code on
        # every item as well, but a caller that only fills the envelope used to
        # get every deadline filed under OTHER -- which silently costs the
        # outline's weights, the course standing, and the plan's ability to say
        # which course a block is for.
        course_full = _normalize_course_code(
            item.get("course") or item.get("course_full") or default_course or "OTHER")
        base = base_title(title)
        # An upload folder is not a second deadline. It takes the assignment's
        # group so the two render as one card -- and keeps its own row, so the
        # link into D2L's dropbox is not lost.
        _sibling = _sibling_base_for(_dropbox_stem(title), course_full, user.id,
                                     payload_bases.get(course_full))
        if _sibling:
            base = _sibling
        gid = make_group_id(course_full, base)
        # Stable across re-syncs and distinct from the feed's uids, so the two
        # sources update their own row instead of fighting over one.
        # The same definition the content path uses, minus the URL step --
        # see _source_uid: adding it here would re-key existing rows, which is
        # S4's job and needs a backup.
        source_uid = f"ext:{_source_uid(item, course_full, title, use_url=False)}"[:255]
        source_hash = hashlib.sha256(f"{title}|{due_iso}|{course_full}".encode("utf-8")).hexdigest()

        task = Task.query.filter_by(user_id=user.id, source_uid=source_uid).first()
        if task and task.sync_state == "dismissed":
            counts["unchanged"] += 1
            continue
        if task:
            changed = task.source_hash != source_hash
            task.group_id = gid; task.title = title; task.base_title = base
            task.course_full = course_full; task.course_prefix = course_prefix(course_full)
            task.due_raw = due_iso; task.kind = "due"; task.is_deadline = True
            task.source_due_at = str(item.get("due_at") or item.get("due_date") or "")[:40]
            task.due_time = local_time_label(task.source_due_at, zone)
            task.source_hash = source_hash; task.sync_state = "active"
            # Assigned outside the `changed` check on purpose: the link is not
            # in source_hash, so an unchanged deadline still picks one up the
            # first time a student syncs after this shipped.
            task.source_link = _lms_link(item.get("source_url"))
            task.last_seen_sync = now_text
            counts["updated" if changed else "unchanged"] += 1
        else:
            db.session.add(Task(
                id=uuid4().hex, user_id=user.id, group_id=gid, title=title,
                base_title=base, course_full=course_full,
                course_prefix=course_prefix(course_full), due_raw=due_iso,
                source_due_at=str(item.get("due_at") or item.get("due_date") or "")[:40],
                due_time=local_time_label(item.get("due_at") or item.get("due_date"), zone),
                kind="due", is_deadline=True, source="extension",
                source_link=_lms_link(item.get("source_url")),
                created_at=now_text, source_uid=source_uid,
                source_hash=source_hash, sync_state="active",
                last_seen_sync=now_text,
            ))
            counts["added"] += 1
    return counts


# How much scraped body text is worth keeping, per kind.
#
# Every cap here is set ABOVE what any feature actually reads, so the store is
# never the binding constraint -- the tutor reads 45,000 characters of a
# matched item, outline analysis excerpts at 90,000, study tools at 120,000.
# The caps exist to bound the pathological row, not to ration the useful one.
#
# Setting them below what a feature reads would be worse than it sounds: the
# only thing that makes Nexora fetch a body again from Brightspace is it being
# SHORTER THAN ~120 CHARACTERS (see the needs_content branches). A body cut to
# a few thousand is far above that, so it would never re-fetch -- it would be
# silently used truncated, which is this app's worst failure mode wearing a
# different hat. Truncation is therefore also marked, below, so whatever reads
# it can see that it is not the whole thing.
_CONTENT_TEXT_CAP = {
    "outline": 120000,     # analysed, quoted by Ask, re-read on every re-analysis
    "lecture": 120000,     # summarised, explained, turned into flashcards
    "page": 48000,         # real course material; the tutor reads 45,000 of it
    "practice": 48000,
    "resource": 48000,
    "assignment": 12000,   # a submission blurb; the deadline is the point
    "quiz": 12000,
    "announcement": 12000, # the dashboard shows the title and the date
    "": 12000,
}
_TRUNCATED_NOTE = "\n\n[Nexora stored only the first part of this item.]"


def _cap_content_text(text, kind):
    """Trim a scraped body to its kind's cap, and say so when it trims.

    The note matters: a silently shortened lecture reads as a complete one to
    every summariser and to the student, and nothing downstream can tell the
    difference.
    """
    text = str(text or "")
    cap = _CONTENT_TEXT_CAP.get(kind, _CONTENT_TEXT_CAP[""])
    if len(text) <= cap:
        return text
    return text[:cap - len(_TRUNCATED_NOTE)] + _TRUNCATED_NOTE


# A new lecture earned TWO update rows: "New lecture: Lecture 3" and, under
# it, "Review recommended: Lecture 3" -- whose detail is the same 150-character
# sentence about every lecture in the course. An outline earned two the same
# way. "Recent updates" on a course workspace shows twelve, so a course that
# imports twenty lectures in one sync spent half of its twelve saying six
# things twice, and a student scrolling it learned nothing from the second
# half of each pair.
#
# Fixed at the WRITER, not the renderer: merging two rows at display time
# leaves the table carrying both, and that table reached 786 MB and 96% of the
# database. Writing half as many rows for the commonest content type there is
# the right direction whatever the UI does with them.
#
# The pointer is still worth saying once and was never worth a row: it rides
# on the detail line, after the module name, which is the part that actually
# varies between two lectures.
_NEW_CONTENT_POINTER = {
    "lecture": "Study Tools can turn it into flashcards, a quiz or a study guide.",
    "outline": "Analyze it once to build the grading scheme and the outcome calculator.",
}


def _new_content_detail(kind, module_name):
    """The one detail line for a newly imported item."""
    pointer = _NEW_CONTENT_POINTER.get(str(kind or "").strip().lower(), "")
    module = str(module_name or "").strip()
    if module and pointer:
        return f"{module} · {pointer}"
    return module or pointer or "Imported from Brightspace."


def _source_uid(item, course, title, use_url=True):
    """The stable id for one scraped item. ONE definition, both importers.

    The pre-pass that loads what has already been announced has to derive
    exactly the id the loop will then look up, so two copies of this rule would
    silently stop matching and every item would be announced again -- the bug
    it exists to prevent. The deadline importer had its own copy anyway, with a
    shorter fallback chain, which is the drift this codebase keeps paying for:
    two sibling paths reading the same payload differently.

    `use_url` is not a style choice and is deliberately not removed yet. The
    content path has always fallen back to the URL and the deadline path never
    has, so unifying the CHAIN would re-key every existing row that used the
    short one -- the item would arrive as new, beside itself. That is finding
    S4 in SYNC_AUDIT_V1.md, it rewrites stored identities, and it needs a
    backfill and a database backup. This unifies the definition now and leaves
    the identity change to that pass, where it can be migrated honestly.
    """
    parts = [item.get("source_uid")]
    if use_url:
        parts.append(str(item.get("source_url") or "")[:4000])
    parts.append(f"{course}|{title}")
    return str(next((p for p in parts if p), ""))[:255]


def _content_source_uid(item, course, title):
    return _source_uid(item, course, title, use_url=True)


def _record_sync_failure(user, payload, exc):
    """Mark every course in a failed payload, in a transaction of its own.

    The import commits once at the end, so anything it wrote about its own
    failure is rolled back with the failure. This runs afterwards, on a clean
    session, and must never raise -- a logger that takes down the error path is
    worse than the error.
    """
    try:
        scan_course = _normalize_course_code(str(payload.get("course") or "").strip() or "OTHER")
        codes = {scan_course} if scan_course and scan_course != "OTHER" else set()
        for item in (payload.get("items") or [])[:CONTENT_IMPORT_MAX]:
            if isinstance(item, dict):
                codes.add(_normalize_course_code(
                    item.get("course") or item.get("course_full") or scan_course or "OTHER"))
        stamped = datetime.utcnow()
        for code in codes:
            row = SyncedCourse.query.filter_by(user_id=user.id, course_code=code).first()
            if not row:
                continue
            row.last_sync_at = stamped
            row.last_sync_ok = False
            row.last_sync_state = "error"
            row.last_sync_error = ("Nexora could not store the last sync for this "
                                   "course: %s" % exc)[:2000]
        db.session.commit()
    except Exception:                                          # noqa: BLE001
        db.session.rollback()
        app.logger.exception("Could not record the sync failure")


def _import_content(user, payload):
    """Upsert course content for one student, from either LMS.

    `payload` keeps the extension's shape -- items, replace_courses, scan_meta --
    so the Canvas sync builds the same dict rather than a second format.
    """
    received = len(payload.get("items") or [])
    # S3: the cap was silent. `items[:1200]` appeared three times and nothing
    # counted what fell off the end, which is the rule this codebase already
    # states -- a limit a student cannot see is indistinguishable from a bug --
    # and which `COURSE_IMPORT_MAX` already honours by returning `truncated`.
    items = (payload.get("items") or [])[:CONTENT_IMPORT_MAX]
    dropped = received - len(items)
    hidden_codes = {h.course_code for h in HiddenCourse.query.filter_by(user_id=user.id).all()}
    replace_courses = [_normalize_course_code(c) for c in (payload.get("replace_courses") or [])]
    replace_courses = [c for c in replace_courses if c not in hidden_codes]
    scan_meta = payload.get("scan_meta") if isinstance(payload.get("scan_meta"), dict) else {}
    scan_course = str(payload.get("course") or (replace_courses[0] if replace_courses else "") or "").strip()
    if scan_course:
        scan_course = _normalize_course_code(scan_course)

    # How many items this payload actually carries for each course, which is
    # the number the replace floor is judged against.
    incoming_by_course = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        code = _normalize_course_code(item.get("course") or item.get("course_full")
                                      or scan_course or "OTHER")
        incoming_by_course[code] = incoming_by_course.get(code, 0) + 1

    # S1: a partial scrape must not replace a whole course.
    #
    # The extension only asks for a replace when its scan says ok, complete,
    # authenticated and non-empty, which is the right shape and stops the empty
    # case. But `complete` is the extension's OWN opinion: if D2L returns 3 of
    # 40 topics and still answers 200, the scan looks complete, 37 items are
    # deleted and never come back, and the course page says the sync was fine.
    #
    # The server has a second opinion and was not using it -- it knows how many
    # rows that course had a moment ago. A payload carrying less than
    # REPLACE_FLOOR of what is on file is refused the delete. The items it did
    # bring are still upserted by the loop below, so this can only ever keep
    # rows, never lose them; what it costs is a stale row surviving, which is
    # recoverable, against a silent deletion, which is not.
    partial_courses = {}
    for code in list(replace_courses):
        have = CourseContent.query.filter_by(user_id=user.id, course_full=code).count()
        arriving = incoming_by_course.get(code, 0)
        if have and arriving < have * REPLACE_FLOOR:
            replace_courses.remove(code)
            partial_courses[code] = (have, arriving)
    if replace_courses:
        CourseContent.query.filter(CourseContent.user_id == user.id, CourseContent.course_full.in_(replace_courses)).delete(synchronize_session=False)
        # Smart Sync refreshes metadata only; preserve any user-requested cached files.
        db.session.flush()
    counts = {"added": 0, "updated": 0, "unchanged": 0}
    # Before any date is derived: the extension reports the browser's zone, and
    # this is usually the request that creates the student's first deadlines.
    _adopt_reported_timezone(user, payload.get("timezone"))
    # Deadlines are handled in their own pass, on purpose: the content loop
    # short-circuits an item whose hash has not changed, so a deadline attached
    # to already-imported content would never be created retroactively.
    counts["deadlines"] = _import_deadlines(user, items, scan_course)

    # What this student has already been told about, for THESE items only.
    #
    # `replace_courses` above DELETES a course's CourseContent rows before the
    # loop re-imports them, so the `existing` lookup below always misses, the
    # content_hash comparison that exists to detect "unchanged" is unreachable,
    # and every item takes the "new" branch and announces itself again. On
    # every sync. That made academic_update 2,581,147 rows across 33,795 real
    # items -- one Brightspace page had 638 byte-identical rows -- which was
    # 786 MB, 96% of the database, and why Render suspended it. The content row
    # is gone by this point; the update row is what remembers.
    #
    # Ask only about the uids in this payload. The first version of this loaded
    # every update row the student had, which on the account that caused the
    # outage is 2.9 MILLION tuples -- about half a gigabyte of Python objects,
    # on a worker that has less than that. A fix for a table that grew too big
    # must not itself need the table to be small.
    wanted = set()
    for item in items[:CONTENT_IMPORT_MAX]:
        item_title = str(item.get("title") or "").strip()
        if not item_title:
            continue
        wanted.add(_content_source_uid(item, _normalize_course_code(
            item.get("course") or item.get("course_full") or scan_course or "OTHER"), item_title))
    announced = set()
    uid_list = list(wanted)
    for start in range(0, len(uid_list), 300):       # bounded IN(), not one huge parameter list
        announced.update(
            (row[0], row[1]) for row in
            db.session.query(AcademicUpdate.related_uid, AcademicUpdate.update_type)
            .filter(AcademicUpdate.user_id == user.id,
                    AcademicUpdate.related_uid.in_(uid_list[start:start + 300])).all()
        )

    def announce(course_code, update_type, title, detail, uid):
        """Tell the student about an item once, not once per sync."""
        if (uid, update_type) in announced:
            return
        announced.add((uid, update_type))
        db.session.add(AcademicUpdate(
            id=uuid4().hex, user_id=user.id, course_full=course_code,
            update_type=update_type, title=title, detail=detail, related_uid=uid,
        ))

    for item in items[:CONTENT_IMPORT_MAX]:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        course = _normalize_course_code(
            item.get("course") or item.get("course_full") or scan_course or "OTHER")
        if course in hidden_codes:
            counts["unchanged"] += 1
            continue
        source_url = str(item.get("source_url") or "")[:4000]
        source_uid = _content_source_uid(item, course, title)
        kind = str(item.get("content_type") or "resource")[:30]
        item_data = {
            "title": title,
            "content_type": kind,
            "source_url": source_url,
            # Bounded per kind, and marked when it bounds. See _CONTENT_TEXT_CAP.
            "content_text": _cap_content_text(item.get("content_text"), kind),
            "module_name": str(item.get("module_name") or "")[:1000],
            "published_at": str(item.get("published_at") or "")[:80],
            # Sent by every extension version in the wild, including the one on
            # the Web Store, and dropped here until now.
            "file_ext": str(item.get("file_ext") or "").strip().lower()[:12],
        }
        fingerprint = _content_payload_hash(item_data)
        existing = CourseContent.query.filter_by(user_id=user.id, source_uid=source_uid).first()
        if existing:
            if existing.content_hash == fingerprint:
                counts["unchanged"] += 1
                continue
            existing.course_full = course
            existing.title = title
            existing.content_type = item_data["content_type"]
            existing.source_url = source_url
            existing.content_text = item_data["content_text"]
            existing.module_name = item_data["module_name"]
            existing.published_at = item_data["published_at"]
            existing.file_ext = item_data["file_ext"]
            existing.content_hash = fingerprint
            existing.updated_at = datetime.utcnow()
            counts["updated"] += 1
            announce(course, "content_updated", f"{title} updated",
                     f"{item_data['content_type'].title()} content changed in Brightspace.",
                     source_uid)
        else:
            db.session.add(CourseContent(
                id=uuid4().hex, user_id=user.id, course_full=course,
                title=title, content_type=item_data["content_type"],
                source_url=source_url, source_uid=source_uid,
                content_text=item_data["content_text"], module_name=item_data["module_name"],
                published_at=item_data["published_at"], file_ext=item_data["file_ext"],
                content_hash=fingerprint,
            ))
            counts["added"] += 1
            # ONE row. See _new_content_detail: the lecture's "Review
            # recommended" twin and the outline's "ready for analysis" twin
            # said nothing the title did not, and cost a slot each in a list
            # of twelve plus a row each in the biggest table in the database.
            announce(course, "new_content", f"New {item_data['content_type']}: {title}",
                     _new_content_detail(item_data["content_type"],
                                         item_data["module_name"]), source_uid)
    # AcademicUpdate gains a row for every item added or changed, on every
    # sync, and nothing reads one older than a few days -- the dashboard's
    # "Recent updates" reads the content rows instead (_recent_updates).
    # Left alone it is a table that only ever grows.
    cutoff = datetime.utcnow() - timedelta(days=ACADEMIC_UPDATE_KEEP_DAYS)
    AcademicUpdate.query.filter(AcademicUpdate.user_id == user.id,
                                AcademicUpdate.created_at < cutoff).delete(synchronize_session=False)

    # Keep course cards aware of how much content was imported.
    touched_courses = { _normalize_course_code((item or {}).get("course") or (item or {}).get("course_full") or "OTHER") for item in items if isinstance(item, dict) }
    for code in touched_courses:
        course_row = SyncedCourse.query.filter_by(user_id=user.id, course_code=code).first()
        if course_row:
            course_row.content_count = CourseContent.query.filter_by(user_id=user.id, course_full=code).count()
            course_row.updated_at = datetime.utcnow()
    # S2: stamp EVERY course this payload touched, not just the one named on
    # the envelope. `last_sync_at` was written inside `if scan_course:`, so a
    # payload carrying several courses updated `content_count` for all of them
    # and the timestamp for one -- and a payload whose envelope named no course
    # stamped nothing at all. The column existed, was populated, and was
    # rendered in no template.
    errors = scan_meta.get("diagnostics", {}).get("errors") if isinstance(scan_meta.get("diagnostics"), dict) else {}
    stamped = datetime.utcnow()
    for code in sorted(touched_courses | ({scan_course} if scan_course else set())):
        course_row = SyncedCourse.query.filter_by(user_id=user.id, course_code=code).first()
        if not course_row:
            continue
        arriving = incoming_by_course.get(code, 0)
        course_row.last_sync_at = stamped
        course_row.last_sync_items = arriving
        if code in partial_courses:
            have, got = partial_courses[code]
            course_row.last_sync_state = "partial"
            course_row.last_sync_ok = False
            course_row.last_sync_error = (
                "This sync carried %d item%s for a course that already has %d, so "
                "Nexora kept what it had rather than replacing it. Run the sync "
                "again from the extension; if it keeps happening the course may "
                "need reconnecting." % (got, "" if got == 1 else "s", have))[:2000]
            continue
        # A totally failed scan (every Brightspace call 404ing for one course
        # while the others work) has to be visible on the course page itself.
        scan_ok = bool(arriving) or (scan_meta.get("complete") is True)
        course_row.last_sync_ok = scan_ok
        course_row.last_sync_state = "ok" if scan_ok else "error"
        if not scan_ok and isinstance(errors, dict) and errors:
            parts = [f"{section}: {msg}" for section, msg in list(errors.items())[:4]]
            course_row.last_sync_error = ("Brightspace didn't return any content for this course. " + "; ".join(parts))[:2000]
        elif not scan_ok:
            course_row.last_sync_error = "Brightspace didn't return any content for this course on the last sync attempt."[:2000]
        else:
            course_row.last_sync_error = ""
    db.session.commit()
    result = {**counts, "received": received, "stored": len(items),
              "replaced_courses": replace_courses}
    if dropped:
        # Loud, the way COURSE_IMPORT_MAX already is.
        result["truncated"] = True
        result["dropped"] = dropped
    if partial_courses:
        result["partial_courses"] = {c: {"had": h, "received": g}
                                     for c, (h, g) in partial_courses.items()}
    return result


# ------------------------------------------------------------- grade sync
#
# What the LMS says a student scored, mapped onto the components their
# OUTLINE states, with a mark they typed themselves never silently replaced.
#
# Every rule here comes out of docs/BRIGHTSPACE_GRADES_AUDIT_V1.md, measured
# against 39 real Carleton courses and 556 grade items rather than read out of
# D2L's documentation. The four findings that shape it are cited at the lines
# that depend on them.

# How far from 100 a weight total may sit and still be called arithmetic.
_GRADE_WEIGHT_TOLERANCE = 5.0
# How far apart Brightspace and the outline may sit before it is worth saying.
# Tighter than the tolerance above because this one is about two statements of
# the same number, not about a sum of many.
_GRADE_MISMATCH_TOLERANCE = 2.0
_SYNCED_GRADE_MAX = 600

# A mapping the STUDENT settled, which the sync must leave alone. Both of
# these are answers they gave -- "this is my Labs component" and "this is not
# part of my scheme at all" -- and overwriting either one means asking the
# same question again on the next sync. The `sync_state='dismissed'` rule: a
# decision the student made must not be undone by the next import.
_STUDENT_DECIDED_MAP = ("student", "skip")
# What a MODEL left behind, which is a different fact and must not be folded
# in: a student's answer is final, while a model's is preserved only for as
# long as the component it named is still on the scheme. These are kept across
# a sync because re-deciding them would re-ask the model every half hour, and
# because 'unsure' and 'nofit' are the record that the question was put at all.
_MODEL_DECIDED_MAP = ("model", "unsure", "nofit")


def _map_survives_a_sync(stored, component_keys):
    """Whether this item's mapping is left alone by the sync that follows.

    The student's is, always. A model's is while the component it named still
    exists -- a re-analysed outline can rename or drop a component, and a
    proposal pointing at one that has gone is worse than no proposal, because
    the deterministic tiers would now have a different answer and never get
    to give it.
    """
    source = str(getattr(stored, "map_source", "") or "")
    if source in _STUDENT_DECIDED_MAP:
        return True
    if source not in _MODEL_DECIDED_MAP:
        return False
    named = (str(getattr(stored, "mapped_to", "") or "")
             or str(getattr(stored, "suggested_to", "") or ""))
    return not named or _grade_key(named) in component_keys

# A grade item whose type is not a number. `PassFail` has points and a
# percentage of it is meaningless; `Text` has no points at all. Measured:
# Numeric 486, PassFail 37, Text 28, Formula 5.
_DISPLAY_ONLY_GRADES = {"text", "passfail", "pass/fail"}

# The panel's own sentences name the LMS, and a Canvas student reads every one
# of them. "Brightspace says something different" on a Canvas course is a false
# claim of the ordinary kind -- true when it was written, wrong once the second
# integration landed.
_GRADE_ORIGIN_LABELS = {"brightspace": "Brightspace", "canvas": "Canvas"}


def _grade_source_label(rows):
    """What to call the LMS these marks came from, read off the rows."""
    seen = []
    for row in rows:
        origin = str(getattr(row, "origin", "") or "").strip().lower()
        if origin and origin not in seen:
            seen.append(origin)
    if len(seen) == 1:
        return _GRADE_ORIGIN_LABELS.get(seen[0], seen[0].title())
    return "your LMS"


def _lms_float(value):
    """A float, or None. An LMS sends "", null and absent for the same fact."""
    if value is None or value == "":
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None                 # NaN is not a mark


def _lms_instant(value):
    """An LMS timestamp as a naive UTC datetime, the way every column here
    stores one. See "A stored timestamp is UTC; a displayed one is the
    student's clock" -- this is the storing half."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo is None else \
            value.astimezone(timezone.utc).replace(tzinfo=None)
    if isinstance(value, (int, float)):
        try:
            return datetime.utcfromtimestamp(float(value) / 1000.0)
        except (ValueError, OSError, OverflowError):
            return None
    text = str(value).strip()
    if not text:
        return None
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        return stamp
    return stamp.astimezone(timezone.utc).replace(tzinfo=None)


def _derive_course_weights(items, categories):
    """Turn Brightspace's category-relative item weights into course weights.

    Audit finding 2. SYSC2004A's "Lab 1" carries `Weight: 8.333` and is worth
    **0.5% of the course**: the Labs category is weighted 6, and 8.333 is this
    lab's share *inside* that category. Reading `Weight` as a course weight is
    16x wrong on every lab in that course.

        course weight = category.Weight x (item.Weight / item weights in it)

    **The audit wrote that divisor as 100 and that was wrong.** It is right
    only where a category's item weights happen to sum to 100, which is the
    shape SYSC2004A has and is not the general one. Driving the API again
    (ECOR1032B, Fall 2025) found "Pre-lab Quizzes" weighted 10 holding ten
    items each weighted **1** -- an inner sum of 10. Normalising by 100 gives
    every quiz 0.1% instead of 1%, and the "is this sane" gate the audit
    proposed would have thrown away a course whose weights are perfectly
    clear. Normalising by the real sum is correct whatever the sum is, which
    is also how D2L's own interface presents weights within a category: with
    the fix ECOR1032B's twenty-six items derive to exactly **100.00**, where
    the audit's arithmetic read 102 and refused to compare.

    `WeightedDenominator`, which the student's grade values also carry, was
    checked as a shortcut and is NOT the course weight: on that same course it
    reads 11.111 for a 1% quiz -- 100/9, the item's share of its category
    AFTER the dropped quiz -- and the column sums to 367 across the course.

    What still cannot be derived is a category with no weight of its own: a
    points-based grade book (ECOR1034D has three such categories over sixteen
    items) states nothing in percent, so this records **no** weight rather
    than inventing one. A wrong weight is worse than an absent one -- the
    outline's weight is what the calculator uses either way, so the only
    thing a derived weight is ever used for is deciding whether to tell the
    student the two sources disagree, and a made-up number there would have
    Nexora arguing with an outline on evidence it does not have.

    An uncategorised item's `Weight` is already course-level and is taken as
    given; `CategoryId` is **0**, not null, for those. 13 of 28 courses have
    no categories at all.
    """
    meta = {}
    for cat in categories or []:
        if not isinstance(cat, dict):
            continue
        cid = str(cat.get("Id") or cat.get("CategoryId") or "")
        if not cid:
            continue
        meta[cid] = {
            "name": str(cat.get("Name") or "")[:120],
            "weight": _lms_float(cat.get("Weight")),
            "drop": int(_lms_float(cat.get("NumberOfLowestToDrop")) or 0),
            "excluded": bool(cat.get("ExcludeFromFinalGrade")),
        }

    inner = {}
    for item in items:
        cid = item.get("category_id") or ""
        if not cid or item.get("lms_weight") is None:
            continue
        # A bonus item is additive, so it is not part of the share the
        # category's weight is divided into. The same reasoning as
        # `_check_total` excluding bonus weight from a scheme total.
        if item.get("is_bonus"):
            continue
        inner[cid] = inner.get(cid, 0.0) + float(item["lms_weight"])

    for item in items:
        cid = item.get("category_id") or ""
        cat = meta.get(cid)
        if not cid or not cat:
            # Uncategorised: Brightspace states this one at course level.
            item["course_weight"] = item.get("lms_weight")
            continue
        item["category_name"] = cat["name"] or item.get("category_name") or ""
        item["drop_lowest"] = cat["drop"]
        if cat["excluded"]:
            item["excluded"] = True
        share = inner.get(cid) or 0.0
        own = item.get("lms_weight")
        if cat["weight"] is None or own is None or share <= 0:
            item["course_weight"] = None
            continue
        item["course_weight"] = round(float(cat["weight"]) * (float(own) / share), 4)
    return items


def _brightspace_grade_rows(definitions, values, categories):
    """The raw D2L grades payload, normalised. The extension is transport only.

    Three endpoints, all of which answered 200 on 39 of 39 courses:
    `grades/` (definitions), `grades/values/myGradeValues/` (the student's
    marks) and `grades/categories/`. Deliberately NOT
    `grades/final/values/myGradeValue` -- audit finding 4: it 404s on 34 of 39
    courses and where it answers it is wrong, returning 0/110 for a course
    with marks in it. Nexora keeps computing the grade itself through
    `_compute_official_result`.
    """
    by_id = {}
    for value in values or []:
        if not isinstance(value, dict):
            continue
        key = str(value.get("GradeObjectIdentifier") or value.get("GradeObjectId")
                  or value.get("Id") or "")
        if key:
            by_id[key] = value

    rows = []
    for item in definitions or []:
        if not isinstance(item, dict):
            continue
        gid = str(item.get("Id") or item.get("GradeObjectIdentifier") or "")
        if not gid:
            continue
        value = by_id.get(gid) or {}
        tool = item.get("AssociatedTool") if isinstance(item.get("AssociatedTool"), dict) else {}
        # `ReleasedDate` is the obvious field for "when did the student see
        # this" and it is empty on every single one of the 482 values
        # measured, in every course. `LastModified` is always set. It is the
        # last EDIT rather than the release, so a regrade moves it -- which
        # for "what has changed since we last looked" is what we want anyway.
        posted = _lms_instant(value.get("LastModified") or value.get("ReleasedDate"))
        rows.append({
            "item_uid": "bs:%s" % gid,
            "tool_item_id": str(tool.get("ToolItemId") or "")[:40],
            "name": str(item.get("Name") or item.get("ShortName") or "Grade item")[:255],
            "category_id": str(item.get("CategoryId") or "") if item.get("CategoryId") is not None else "",
            "category_name": "",
            "grade_type": str(item.get("GradeType") or "Numeric")[:20],
            "points": _lms_float(value.get("PointsNumerator")),
            "max_points": _lms_float(value.get("PointsDenominator")) or _lms_float(item.get("MaxPoints")),
            "displayed": str(value.get("DisplayedGrade") or "")[:80],
            "is_bonus": bool(item.get("IsBonus")),
            "excluded": bool(item.get("ExcludeFromFinalGradeCalculation")),
            "lms_weight": _lms_float(item.get("Weight")),
            "course_weight": None,
            "drop_lowest": 0,
            "posted_at": posted,
            "comments": _html_to_text_safe(value.get("Comments")),
        })
    return _derive_course_weights(rows, categories)


def _html_to_text_safe(value):
    """D2L wraps a comment as {Text, Html}; take the text and keep it short."""
    if isinstance(value, dict):
        value = value.get("Text") or value.get("Html") or ""
    text = re.sub(r"<[^>]+>", " ", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()[:1000]


_D2L_TOOL_ID_IN_URL = re.compile(r"[?&](?:db|qi)=(\d+)", re.I)


def _tool_item_index(user_id, course):
    """{D2L tool item id -> (source_uid, title)} out of what is already stored.

    Audit finding 1, and the most valuable thing in the audit: a grade item's
    `AssociatedTool.ToolItemId` is the same id Nexora already holds inside the
    link it scraped. The grade item "Lab 9" carries `ToolItemId: 304803`, and
    Nexora's deadline for Lab 09 links to
    `folder_submit_files.d2l?db=304803`. 278 of 556 items resolve this way,
    with no name matching and nothing asked of the student.

    What the id settles is WHICH PIECE OF WORK the mark belongs to, not which
    outline component it counts toward -- the component is still a name
    question. So this is worth having for two separate reasons: the task is
    what Phase C will name in "Lab 9 posted: 18/20", and the task's own title
    is usually cleaner than the grade item's.
    """
    index = {}
    for row in Task.query.filter_by(user_id=user_id, course_full=course).all():
        found = _D2L_TOOL_ID_IN_URL.search(str(row.source_link or ""))
        if found:
            index.setdefault(found.group(1), (str(row.source_uid or ""), str(row.title or "")))
    for row in CourseContent.query.filter_by(user_id=user_id, course_full=course).all():
        found = _D2L_TOOL_ID_IN_URL.search(str(row.source_url or ""))
        if found:
            index.setdefault(found.group(1), (str(row.source_uid or ""), str(row.title or "")))
    return index


def _component_catalogue(user_id, course):
    """The components a mark can be filed under, and what each is worth.

    The student's own sheet first, then anything the outline states that has
    no row yet -- a scheme can be confirmed before a single mark is entered,
    and a synced mark is allowed to be the thing that creates the row.
    """
    out = []
    seen = set()
    rows = (GradeEntry.query.filter_by(user_id=user_id, course_full=course)
            .order_by(GradeEntry.created_at.asc()).all())
    for row in rows:
        key = _grade_key(row.name)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append({"name": str(row.name or ""), "weight": float(row.weight or 0),
                    "category": str(row.category or "assessment"), "row": row})
    profile = CourseOutlineProfile.query.filter_by(user_id=user_id, course_full=course).first()
    try:
        analysis = json.loads(profile.grading_json or "{}") if profile else {}
    except Exception:                                            # noqa: BLE001
        analysis = {}
    for comp in (analysis.get("input_components") or analysis.get("components") or []):
        if not isinstance(comp, dict):
            continue
        name = str(comp.get("name") or comp.get("source") or "")
        key = _grade_key(name)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append({"name": name, "weight": float(_lms_float(comp.get("weight")) or 0),
                    "category": str(comp.get("category") or "assessment"), "row": None})
    return out, analysis


def _map_grade_item(row, catalogue, tool_index):
    """Which component on the student's sheet a grade item feeds.

    The order the roadmap asks for, with the audit's free exact tier in front:

      id        the tool item id matches a deadline Nexora scraped, and that
                deadline's own title is matched to a component
      name      the grade item's name, through `_assessment_stem` -- so
                "Unit 2 Test" finds "Unit tests"
      category  its Brightspace category, which is how an outline's "Labs 6%"
                meets Lab 1 through Lab 12
      none      nothing matched, and the student is asked once

    A mapping the student gave is never revisited; see `_import_grades`.
    """
    table = {c["name"]: c["name"] for c in catalogue}
    task_uid = ""
    tool_title = ""
    if row.get("tool_item_id"):
        found = tool_index.get(str(row["tool_item_id"]))
        if found:
            task_uid, tool_title = found
    for candidate, how in ((tool_title, "id"), (row.get("name"), "name"),
                           (row.get("category_name"), "category")):
        if not candidate:
            continue
        hit = _match_assessment(str(candidate), table)
        if hit:
            return hit, how, task_uid
    return "", "none", task_uid


def _grade_is_display_only(row):
    """A mark that has no percentage in it, and must never be given one.

    `Text` has no points at all; `PassFail` has points and a percentage of
    them means nothing. `DisplayedGrade` is what there is to show, the same
    way an unmarked row is not a zero.
    """
    kind = str(getattr(row, "grade_type", "") or "").strip().lower()
    if kind in _DISPLAY_ONLY_GRADES:
        return True
    return not (_lms_float(getattr(row, "max_points", None)) or 0) > 0


def _grade_is_released(row):
    """Whether this item has a mark on it, as opposed to a placeholder.

    **An unwritten assessment is published as `0 / max`.** Brightspace creates
    the value row with the grade item, so a final nobody has sat reads `0 / 25`
    and a midterm in three weeks reads `0 / 60`. Read as marks they are
    catastrophic: a student perfect on everything written so far was shown
    **42.75%** against a real 91.7%, and told they needed -0.45% on the final.

    What separates the two is the DISPLAYED grade. The LMS writes one when it
    has graded something, so a real zero arrives as `0 / 35` and a placeholder
    arrives with nothing to display. That is the only signal in the payload
    that distinguishes them, and it is the same on both courses this was
    measured against.

    A zero with nothing displayed is therefore PENDING, not a mark -- and
    because Nexora is guessing at that point rather than reading, the item is
    also listed for the student to confirm (`_grade_needs_confirming`). A
    non-zero mark is always a mark, whatever the LMS chose to display.
    """
    points = _lms_float(getattr(row, "points", None))
    if points is None:
        return False
    if GRADE_RULES_LEGACY:
        return True
    if abs(points) > 0.0001:
        return True
    return bool(str(getattr(row, "displayed", "") or "").strip())


def _grade_needs_confirming(row):
    """A zero Nexora has decided not to count, and is not certain about.

    It is read as pending above, which is the safe direction -- a placeholder
    counted as a mark destroys a grade, while a real zero left out overstates
    one and is visible on the sheet the student is reading. Either way they are
    entitled to be told which Nexora chose, because only they know whether
    they handed it in.
    """
    points = _lms_float(getattr(row, "points", None))
    return (points is not None and abs(points) <= 0.0001
            and not str(getattr(row, "displayed", "") or "").strip())


def _import_grades(user, course, origin, rows):
    """Upsert what the LMS said, re-map what has not been settled, then apply.

    Rows are only ever upserted and never deleted: see `SyncedGrade`. The
    mapping is recomputed on every sync EXCEPT where the student settled it,
    which is `_STUDENT_DECIDED_MAP` and includes "not part of my scheme". An
    answer they were asked for once has to survive, or being asked again every
    half hour is the feature. Caught by the test, not by reading: the first
    version preserved only a component they picked, so declining an item was
    undone by the very next sync.
    """
    counts = {"items": 0, "added": 0, "updated": 0, "unchanged": 0}
    if not rows:
        return counts
    catalogue, _analysis = _component_catalogue(user.id, course)
    component_keys = {_grade_key(c["name"]) for c in catalogue}
    tool_index = _tool_item_index(user.id, course)
    existing = {str(r.item_uid): r
                for r in SyncedGrade.query.filter_by(user_id=user.id, course_full=course).all()}

    for row in rows[:_SYNCED_GRADE_MAX]:
        counts["items"] += 1
        uid = str(row.get("item_uid") or "")
        if not uid:
            continue
        stored = existing.get(uid)
        fresh = stored is None
        if fresh:
            stored = SyncedGrade(id=uuid4().hex, user_id=user.id,
                                 course_full=course, origin=origin, item_uid=uid[:255])
            db.session.add(stored)
            existing[uid] = stored
        before = (stored.points, stored.max_points, stored.displayed, stored.name,
                  stored.course_weight, stored.excluded)
        stored.origin = origin
        stored.tool_item_id = str(row.get("tool_item_id") or "")[:40]
        stored.name = str(row.get("name") or "")[:255]
        stored.category_name = str(row.get("category_name") or "")[:120]
        stored.grade_type = str(row.get("grade_type") or "Numeric")[:20]
        stored.points = _lms_float(row.get("points"))
        stored.max_points = _lms_float(row.get("max_points"))
        stored.displayed = str(row.get("displayed") or "")[:80]
        stored.is_bonus = bool(row.get("is_bonus"))
        stored.excluded = bool(row.get("excluded"))
        stored.lms_weight = _lms_float(row.get("lms_weight"))
        stored.course_weight = _lms_float(row.get("course_weight"))
        stored.drop_lowest = int(row.get("drop_lowest") or 0)
        stored.posted_at = row.get("posted_at") or stored.posted_at
        stored.comments = str(row.get("comments") or "")[:1000]
        stored.seen_at = datetime.utcnow()
        if not _map_survives_a_sync(stored, component_keys):
            mapped, how, task_uid = _map_grade_item(row, catalogue, tool_index)
            stored.mapped_to = mapped[:255]
            stored.suggested_to = ""
            stored.map_source = how
            stored.task_uid = (task_uid or stored.task_uid or "")[:255]
        elif row.get("tool_item_id") and not stored.task_uid:
            found = tool_index.get(str(row["tool_item_id"]))
            if found:
                stored.task_uid = found[0][:255]
        if fresh:
            counts["added"] += 1
        elif before != (stored.points, stored.max_points, stored.displayed, stored.name,
                        stored.course_weight, stored.excluded):
            counts["updated"] += 1
        else:
            counts["unchanged"] += 1
    db.session.commit()
    counts.update(_apply_synced_grades(user.id, course, origin, announce_marks=True))
    return counts


def _grade_standing_snapshot(user_id, course):
    """What a student's position in a course is right now, or None.

    Only the handful of figures a posted mark can change, taken from
    `_compute_official_result` and never recomputed here -- the rule the
    dashboard card, the planner and Ask already follow. An event that
    described a grade using its own arithmetic would be the "97.09% beside a
    panel saying 100%" bug, arriving in a notification.

    Returns None rather than raising. An outline shape this has never met must
    not be able to fail a sync: the marks landing is the job, and the sentence
    about them is decoration next to it.
    """
    try:
        result, error = _compute_official_result(user_id, course)
    except Exception:
        app.logger.exception("grade snapshot failed for %s", course)
        return None
    if error or not result:
        return None
    failing = {str(r.get("message") or "") for r in (result.get("pass_rules") or [])
               if r.get("passed") is False}
    return {
        "official": result.get("official_grade"),
        "standing": result.get("current_on_completed"),
        "letter": result.get("letter_grade") or "",
        "status": result.get("official_status") or "",
        "required_final": result.get("required_final"),
        "needed_average": result.get("needed_average"),
        "ceiling": result.get("max_with_perfect_final"),
        "final_name": result.get("final_source") or "the final",
        "target": result.get("target"),
        "target_label": result.get("target_label") or "",
        "target_saved": bool(result.get("target_saved")),
        "failing": failing,
    }


def _mark_consequence(before, after):
    """The sentence that says what a posted mark actually changed.

    This is the whole point of announcing a mark at all. "Lab 9: 19/20" is
    something the student can already read in Brightspace; what Nexora knows
    and Brightspace does not is that it moved what they need on the final, or
    that it has just broken a pass rule.

    Three rules, and each one is a bug this file has already paid for:

    - **A target the student never set is not a goal.** With no saved target
      the figures are measured against a bare pass, so the sentence says
      "to pass" and never implies they asked for it. The
      `grading_scale_configured` distinction: Nexora guessing must be
      distinguishable from a saved answer.
    - **An unreachable target is said plainly, not as a number over 100.**
      "You need 158.33% on the final exam" was reported as the page being
      broken, and it was the right answer to the wrong question.
    - **A rule that cannot be evaluated has not been broken.**
      `_evaluate_pass_rules` is tri-state and only False fails a course, so
      only a rule that newly reads False is worth waking someone for.
    """
    if not after:
        return ""
    parts = []
    stand = after.get("standing")
    if after.get("official") is not None:
        parts.append("The course finishes at %.1f%%%s." % (
            after["official"],
            " (%s)" % after["letter"] if after["letter"] else ""))
    elif stand is not None:
        parts.append("You are at %.1f%% on the work marked so far." % stand)

    aim = after.get("target_label") or "a pass"
    goal = ("to reach %s" % aim) if after.get("target_saved") else "to pass"

    ceiling, target = after.get("ceiling"), after.get("target")
    rf, na = after.get("required_final"), after.get("needed_average")
    if (ceiling is not None and target is not None
            and ceiling + 0.05 < float(target)):
        parts.append("%s is now out of reach: even full marks on what is left "
                     "finishes at %.0f%%." % (aim[0].upper() + aim[1:], ceiling))
    elif rf is not None and rf <= 0:
        # Already done enough. "You now need 0% on the final" is arithmetically
        # right and reads as the page being broken -- the same complaint that
        # "you need 158.33%" earned at the other end of the same scale.
        parts.append("%s is already secured whatever happens on %s." % (
            aim[0].upper() + aim[1:] if after.get("target_saved") else "A pass",
            after.get("final_name") or "the final"))
    elif rf is not None:
        was = (before or {}).get("required_final")
        moved = ""
        if was is not None and abs(float(was) - float(rf)) >= 0.5:
            moved = ", down from %.0f%%" % was if float(rf) < float(was) \
                else ", up from %.0f%%" % was
        parts.append("You now need %.0f%% on %s %s%s." % (
            max(0.0, rf), after.get("final_name") or "the final", goal, moved))
    elif na is not None and na > 0:
        parts.append("You now need %.0f%% on everything left %s." % (na, goal))

    # A rule that has JUST started failing outranks every figure above it:
    # a number is a position, and this is the course.
    broke = (after.get("failing") or set()) - ((before or {}).get("failing") or set())
    if broke:
        parts.append("This now fails a requirement: %s" % sorted(broke)[0])
    return " ".join(parts)


def _announce_posted_marks(user_id, course, changes, before, after):
    """One `AcademicUpdate` per mark that really changed, and never a second.

    Keyed on the mark's VALUE, not just its identity. `announce()` exists
    because an item announced once per sync wrote 2,581,147 rows and 96% of
    the database; keying on identity alone would fix that and would also
    silence a regrade, which is real news. `grade:<course>:<component>:<score>`
    says nothing new on a re-sync and says it once when a mark is corrected,
    so the table grows with distinct marks rather than with sync count --
    the `source_hash` rule.

    The consequence sentence is computed ONCE for the course and shared by
    every event in the batch. That is not the "two rows per lecture" bug: each
    row here is a different assessment, and a student reading "Lab 9 arrived"
    wants their position on the row they are reading.
    """
    if not changes:
        return 0
    uids = [c["uid"] for c in changes]
    seen = set()
    for start in range(0, len(uids), 300):
        seen.update(row[0] for row in db.session.query(AcademicUpdate.related_uid)
                    .filter(AcademicUpdate.user_id == user_id,
                            AcademicUpdate.related_uid.in_(uids[start:start + 300])).all())
    consequence = _mark_consequence(before, after)
    written = 0
    for change in changes:
        if change["uid"] in seen:
            continue
        seen.add(change["uid"])
        mark = "%g/%g" % (change["score"], change["max_score"])
        if change["max_score"]:
            mark += " (%.0f%%)" % (change["score"] / change["max_score"] * 100)
        db.session.add(AcademicUpdate(
            id=uuid4().hex, user_id=user_id, course_full=course,
            update_type="grade_posted",
            title="New mark: %s" % change["label"][:180],
            detail=(" ".join([mark + ".", consequence]).strip())[:2000],
            related_uid=change["uid"],
        ))
        written += 1
    if written:
        db.session.commit()
    return written


def _item_record(row):
    """One gradebook item, reduced to what the arithmetic needs."""
    return {"uid": str(getattr(row, "item_uid", "") or ""),
            "name": str(getattr(row, "name", "") or ""),
            "points": _lms_float(getattr(row, "points", None)),
            "max_points": _lms_float(getattr(row, "max_points", None)) or 0.0,
            "released": _grade_is_released(row),
            "unsure": _grade_needs_confirming(row),
            # The LMS's OWN weight for the item, raw, and read for exactly one
            # thing: telling a part of an assessment (which the gradebook does
            # not price, because its total carries the weight) from an instance
            # of a group (which it does). It must never reach the average --
            # the outline says "Quizzes 20%" and not how the quizzes divide it.
            "weight": _lms_float(getattr(row, "lms_weight", None)),
            "drop": int(getattr(row, "drop_lowest", 0) or 0)}


def _split_total_from_parts(items):
    """(the total, its parts) where one item is the total of the others.

    An assessment is often published in pieces AND as a total: a midterm as
    `Mid_MCQ 57/60`, `Mid_Last_Question 30/30` and `Midterm_Total 87/90`.
    Adding all three gave 174/180 -- the same marks counted twice, which is
    exactly the right answer by accident and the wrong one the moment a part
    has not been marked yet while the total has.

    The signal is arithmetic, never a name: nothing here depends on the word
    "total", which no two universities spell the same way. Three conditions,
    and all three are needed, because the cost of being wrong is that real
    assessments stop being counted:

    1. **One item's maximum equals the sum of the others'**, with at least two
       others. One item worth as much as one other says nothing.
    2. **No part carries a weight of its own.** A part of an assessment is not
       priced by the gradebook; an instance of a group is. This is what keeps
       three quizzes out of 10, 20 and 30 -- where 10 + 20 = 30 is a
       coincidence -- from losing two of them.
    3. **The arithmetic is corroborated**: either every item is marked and the
       parts' marks sum to the total's, which is proof, or the total is marked
       while a part is not, which is the shape that cannot be anything else.

    The component's breakdown still SAYS which item it treated as the total,
    because a guess nobody is told about is what makes a wrong number a trust
    problem rather than a bug.
    """
    if GRADE_RULES_LEGACY:
        return None, items
    pool = [i for i in items if float(i["max_points"] or 0) > 0]
    if len(pool) < 3:
        return None, items
    for candidate in pool:
        cap = float(candidate["max_points"])
        others = [i for i in pool if i is not candidate]
        if len(others) < 2:
            continue
        if abs(sum(float(i["max_points"]) for i in others) - cap) >= 0.01:
            continue
        if any(float(i["weight"] or 0) > 0 for i in others):
            continue
        marked = [i for i in others if i["released"]]
        if candidate["released"] and len(marked) < len(others):
            return candidate, others
        if candidate["released"] and len(marked) == len(others) and abs(
                sum(float(i["points"]) for i in marked)
                - float(candidate["points"])) < 0.01:
            return candidate, others
    return None, items


def _aggregate_component(items, drop=0):
    """Several gradebook items -> one component's figure, and its honesty.

    The record it returns is what both the sheet and "How this was calculated"
    are built from, and what every pass rule is answered against:

        percent      the figure to show, or None when nothing is marked
        low / high   where the component can still FINISH -- 0 and 100 for
                     everything outstanding. A requirement is answered only
                     where these two agree about it.
        based_on/of  how many instances the figure rests on, out of how many
        dropped      how many the drop rule removed
        pending      no figure at all
        points/max   what to store, for a single item only; an average has no
                     natural "out of" and must never borrow the weight for one
        total_name   the item treated as the total, where one was found
        unsure       names of zeroes Nexora chose not to count

    Two rules decide the figure, and which one applies is read off the
    gradebook rather than assumed:

    **Parts of one assessment use the total.** See `_split_total_from_parts`.

    **Separate instances average their PERCENTAGES.** Summing points makes a
    quiz out of 50 count five times a quiz out of 10, which is not what "three
    quizzes, equally weighted" means: three marks of 80%, 50% and 100% are
    76.67%, and points-over-points reports 85%.

    Points-over-points survives only inside a single assessment, where it is
    the only meaning there is.
    """
    record = {"percent": None, "low": 0.0, "high": 100.0, "based_on": 0,
              "of": 0, "dropped": 0, "pending": True, "points": None,
              "max_points": None, "total_name": "", "unsure": [],
              "counted_uids": [], "method": ""}
    pool = [i for i in items if float(i["max_points"] or 0) > 0]
    if not pool:
        return record
    total, _parts = _split_total_from_parts(pool)
    if total is not None:
        record["total_name"] = total["name"]
        pool = [total]
    record["of"] = len(pool)
    record["unsure"] = [i["name"] for i in pool if i.get("unsure")]
    graded = [i for i in pool if i["released"]]
    record["based_on"] = len(graded)
    drop = max([drop] + [int(i.get("drop") or 0) for i in pool])

    def _pct(item):
        return max(0.0, min(100.0, float(item["points"]) / float(item["max_points"]) * 100))

    # The instances are averaged UNWEIGHTED, even where the gradebook prices
    # them differently -- `_item_record` carries `weight` and nothing here
    # reads it. These items are mapped into a component the OUTLINE states,
    # and the outline says "Quizzes 20%" rather than how the quizzes divide
    # that 20 between themselves. Brightspace's own item weight is its
    # scheme, not the outline's, and the only thing Nexora uses a derived
    # weight for is deciding whether to tell the student the two sources
    # disagree. Letting it shape the figure imports one scheme into the
    # other, which is the disagreement rather than a reading of it.
    def _average(values):
        """The term-end average of a full set of percentages, drop applied.

        A drop rule is only correct once every instance is marked -- dropping
        the lowest of the three labs that have happened, out of twelve,
        flatters a grade the student is about to be judged on. Inside the
        bounds below every instance HAS a value (0 or 100 for the outstanding
        ones), so the drop is right to apply there: it is what would happen if
        the term ended that way.
        """
        kept = sorted(values)[drop:] if (drop and len(values) > drop) else values
        return (sum(kept) / len(kept)) if kept else None

    if len(pool) == 1:
        item = pool[0]
        record["method"] = "total" if total is not None else "single"
        if graded:
            record["percent"] = _pct(item)
            record["low"] = record["high"] = record["percent"]
            record["points"] = round(float(item["points"]), 4)
            record["max_points"] = round(float(item["max_points"]), 4)
            record["pending"] = False
            record["counted_uids"] = [item["uid"]]
        return record

    if GRADE_RULES_LEGACY:
        # Points over points, the whole group's. See GRADE_RULES_LEGACY.
        record["method"] = "legacy_points"
        counted = graded
        if drop and len(graded) == len(pool) and len(graded) > drop:
            counted = sorted(graded, key=_pct)[drop:]
        earned = sum(float(i["points"]) for i in counted)
        out_of = sum(float(i["max_points"]) for i in counted)
        if out_of > 0:
            record["percent"] = max(0.0, min(100.0, earned / out_of * 100))
            record["low"] = record["high"] = record["percent"]
            record["points"] = round(earned, 4)
            record["max_points"] = round(out_of, 4)
            record["pending"] = False
            record["based_on"] = len(counted)
            record["dropped"] = len(graded) - len(counted)
            record["counted_uids"] = [i["uid"] for i in counted]
        return record

    record["method"] = "average"
    marks = [_pct(i) for i in graded]
    if graded:
        kept = sorted(marks)[drop:] if (drop and len(marks) == len(pool) and len(marks) > drop) else marks
        record["dropped"] = len(marks) - len(kept)
        record["percent"] = sum(kept) / len(kept)
        record["pending"] = False
        # Stored as a percentage out of 100, because an average of marks out
        # of 10, 20 and 50 has no "out of" of its own -- and borrowing the
        # component's weight for one is how a 55% component came to read
        # "0 / 55" on the sheet.
        record["points"] = round(record["percent"], 4)
        record["max_points"] = 100.0
        record["counted_uids"] = [i["uid"] for i in graded]
    outstanding = len(pool) - len(graded)
    record["low"] = _average(marks + [0.0] * outstanding) or 0.0
    high = _average(marks + [100.0] * outstanding)
    record["high"] = 100.0 if high is None else high
    return record


def _apply_synced_grades(user_id, course, origin="brightspace", release=False,
                         announce_marks=False):
    """Write the mapped marks onto the student's sheet, and nothing else.

    The ownership rule, which is the whole point of the phase: a mark the
    student typed is theirs. `GradeEntry.source` decides who may write a row,
    and a typed mark with a score in it is a CONFLICT -- recorded, surfaced,
    and left exactly as it was until the student says which one they want.
    Resolving it by writing last is how two screens come to disagree about a
    grade, one click further upstream.

    `release` clears a mark this sync put on a row that nothing feeds any
    more, and it is passed ONLY by the two routes where the student has just
    said so -- declining an item, or handing a row back. Clearing is safe
    there because the row is one Nexora itself wrote, so this is undoing our
    own edit, which is the `_d2l_repair_assignment_href` reasoning.

    **The periodic sync must never do it.** `myGradeValues` can fail while the
    definitions succeed -- which the extension deliberately still reports,
    because a grade book with no marks in it yet is the normal state in
    September -- and a sync that cleared on absence would erase a whole
    course's marks on one bad request. "Nothing arrived" and "it is not mine
    any more" are different facts.
    """
    rows = SyncedGrade.query.filter_by(user_id=user_id, course_full=course).all()
    if not rows:
        return {"applied": 0, "conflicts": 0, "unmapped": 0}
    catalogue, _analysis = _component_catalogue(user_id, course)
    by_name = {_grade_key(c["name"]): c for c in catalogue}

    groups = {}
    for row in rows:
        row.conflict = ""
        if not row.mapped_to or row.map_source == "skip":
            continue
        if _grade_is_display_only(row):
            continue
        # Brightspace saying an item does not count toward the grade is the
        # one weight-related thing it says that does not rest on its own
        # broken arithmetic -- it is a boolean, not a number. A practice quiz
        # folded into a "Quizzes" average would understate a real mark. A
        # student who maps it by hand outranks that: the outline decides what
        # counts, and they have read it.
        if row.excluded and row.map_source != "student":
            continue
        groups.setdefault(_grade_key(row.mapped_to), []).append(row)

    # The BEFORE picture, taken only where a mark could actually land. Two
    # queries per course per sync is nothing beside the 1,200 content items a
    # full sync already walks, but a course with nothing mapped should still
    # cost zero.
    before = _grade_standing_snapshot(user_id, course) if (announce_marks and groups) else None

    applied = 0
    conflicts = 0
    written = set()
    changes = []
    for key, group in groups.items():
        comp = by_name.get(key)
        if not comp:
            continue
        # A zero the LMS publishes with no grade released is a placeholder,
        # not a mark: see `_grade_is_released`. A component whose every item is
        # a placeholder has nothing to write, and writing zeroes for it is the
        # single defect that reported 42.75% to a student on 91.7%.
        marked = [r for r in group
                  if _grade_is_released(r) and (_lms_float(r.max_points) or 0) > 0]
        if not marked:
            continue
        entry = comp["row"]
        # Ownership, before any arithmetic: there is no point computing a mark
        # that may not be written.
        if entry is not None:
            if entry.source == "manual":
                for r in group:
                    r.conflict = "kept_mine"
                continue
            if entry.source not in ("", origin):
                for r in group:
                    r.conflict = "other_lms"
                conflicts += 1
                continue
            if entry.source == "" and entry.score is not None:
                for r in group:
                    r.conflict = "typed"
                conflicts += 1
                continue

        # `_aggregate_component` is the ONE place that turns several items into
        # one figure -- which rule applies, what was dropped, and what the
        # figure rests on. The sheet and the breakdown a student reads must be
        # the same arithmetic, or this is two screens disagreeing about a grade
        # with one of them stored in the database.
        record = _aggregate_component(
            [_item_record(r) for r in group],
            drop=max((int(r.drop_lowest or 0) for r in group), default=0))
        if record["pending"] or record["points"] is None:
            continue
        counted_set = set(record["counted_uids"])
        counted = [r for r in group if str(r.item_uid) in counted_set] or marked
        posted = [r.posted_at for r in counted if r.posted_at]
        uids = ",".join(sorted(str(r.item_uid) for r in counted))

        if entry is None:
            entry = GradeEntry(id=uuid4().hex, user_id=user_id, course_full=course,
                               name=str(comp["name"])[:255], weight=float(comp["weight"] or 0),
                               category=str(comp["category"] or "assessment")[:80])
            db.session.add(entry)
            comp["row"] = entry
        # The weight is NEVER taken from the LMS. The outline is the source of
        # truth for what a component is worth; see _grade_weight_disagreements
        # for the only thing a synced weight is used for.
        was = (entry.score, entry.max_score)
        entry.score = record["points"]
        entry.max_score = record["max_points"]
        if was != (entry.score, entry.max_score):
            # The label is the item's own name where one item feeds the
            # component, and the component's where several do: "Lab 9" is what
            # the student recognises, "Labs" is the only honest name for an
            # aggregate of twelve.
            label = (str(counted[0].name or comp["name"]) if len(counted) == 1
                     else str(comp["name"]))
            changes.append({
                "uid": ("grade:%s:%s:%s/%s" % (course, key[:80], entry.score,
                                               entry.max_score))[:255],
                "label": label or str(comp["name"]),
                "score": float(entry.score), "max_score": float(entry.max_score),
            })
        entry.source = origin
        entry.lms_uid = uids[:255]
        if posted:
            entry.posted_at = max(posted)
        entry.updated_at = datetime.utcnow()
        applied += 1
        written.add(key)

    if release:
        for comp in catalogue:
            entry = comp["row"]
            if entry is None or entry.source != origin:
                continue
            if _grade_key(comp["name"]) in written:
                continue
            entry.score = None
            entry.lms_uid = ""
            entry.posted_at = None
            # Back to unclaimed, not to 'manual': the student declined the
            # LMS item, they did not state a mark of their own, and typing one
            # later must not have to argue with a flag.
            entry.source = ""
            entry.updated_at = datetime.utcnow()

    db.session.commit()
    # AFTER the commit on purpose: the snapshot re-reads GradeEntry, and a
    # figure computed from uncommitted rows would be describing a state that
    # may yet roll back.
    announced = 0
    if announce_marks and changes:
        announced = _announce_posted_marks(
            user_id, course, changes, before,
            _grade_standing_snapshot(user_id, course))
    unmapped = sum(1 for r in rows
                   if r.map_source == "none" and not _grade_is_display_only(r)
                   and r.points is not None)
    return {"applied": applied, "conflicts": conflicts, "unmapped": unmapped,
            "announced": announced}


def _grade_weights_are_consistent(rows):
    """Is Brightspace's own arithmetic good enough to argue with an outline?

    Audit finding 3, re-measured with the corrected derivation above. Summing
    the course weight of every item it was willing to state, the 28 courses
    that have grade items total

        0 21 30 30 40 40 50 54 60 60 60 68 75 85 90
        99.99 100 100 100 100 100 100 100 110 110 110 130 220

    -- still only EIGHT within five points of 100. So "Brightspace weights the
    midterm 25%, your outline says 20%" may only be said on a course where
    Brightspace agrees with itself. On the other twenty it disagrees with
    itself, and a flag firing there would cry wolf on three courses in four
    until the student stopped reading any of them. `_evaluate_pass_rules`'
    rule once more: "cannot say" is not "they disagree".

    The total is summed over the weights `_derive_course_weights` was willing
    to state, so a course whose categories could not be converted fails this
    closed, which is the right direction.
    """
    total = 0.0
    for row in rows:
        if row.course_weight is None or row.is_bonus or row.excluded:
            continue
        total += float(row.course_weight)
    return abs(total - 100.0) <= _GRADE_WEIGHT_TOLERANCE, round(total, 2)


def _grade_weight_disagreements(rows, catalogue):
    """Where the LMS and the outline state different weights for one thing.

    Never resolved, only reported. Nexora picking one silently is the failure
    this is here to prevent, and the outline is what the calculator uses.
    """
    sane, total = _grade_weights_are_consistent(rows)
    if not sane:
        return [], {"compared": False, "lms_total": total}
    by_name = {_grade_key(c["name"]): c for c in catalogue}
    label = _grade_source_label(rows)
    summed = {}
    for row in rows:
        if row.course_weight is None or not row.mapped_to or row.map_source == "skip":
            continue
        key = _grade_key(row.mapped_to)
        summed[key] = summed.get(key, 0.0) + float(row.course_weight)
    out = []
    for key, lms_weight in sorted(summed.items()):
        comp = by_name.get(key)
        if not comp or not comp["weight"]:
            continue
        if abs(lms_weight - float(comp["weight"])) <= _GRADE_MISMATCH_TOLERANCE:
            continue
        out.append({
            "component": comp["name"],
            "lms_weight": round(lms_weight, 2),
            "outline_weight": round(float(comp["weight"]), 2),
            "message": ("%s weights %s at %s%%, your outline says %s%%. "
                        "Nexora is using the outline." % (
                            label, comp["name"], round(lms_weight, 2),
                            round(float(comp["weight"]), 2))),
        })
    return out, {"compared": True, "lms_total": total}


def _synced_grade_panel(user_id, course):
    """Everything the page needs to show what arrived and what is unsettled."""
    rows = (SyncedGrade.query.filter_by(user_id=user_id, course_full=course)
            .order_by(SyncedGrade.category_name.asc(), SyncedGrade.name.asc()).all())
    catalogue, _analysis = _component_catalogue(user_id, course)
    disagreements, weight_meta = _grade_weight_disagreements(rows, catalogue)
    zone = _user_zone(db.session.get(User, user_id))
    items = []
    for row in rows:
        items.append({
            "item_uid": row.item_uid,
            "name": row.name,
            "category": row.category_name,
            "points": row.points,
            "max_points": row.max_points,
            "displayed": row.displayed or "",
            "display_only": _grade_is_display_only(row),
            # Brightspace creates the value row with the grade item, so a final
            # nobody has sat arrives as `0 / 25`. `_grade_is_released` is what
            # keeps that out of the arithmetic; this carries the same fact to
            # the page, because printing `0/25` beside real marks teaches the
            # reading the arithmetic refuses.
            "released": _grade_is_released(row),
            # And the same question for an item that has no percentage in it:
            # a PassFail row nobody has graded is display-only AND has nothing
            # to display, so counting it as assessed would claim an assessment
            # had happened. `released` cannot answer that one -- it is about
            # points, and this item has none that mean anything.
            "has_mark": bool(_grade_is_released(row) or (
                _grade_is_display_only(row)
                and str(row.displayed or "").strip())),
            "mapped_to": row.mapped_to or "",
            "map_source": row.map_source or "none",
            # A model's proposal, and whether anything has ever been asked
            # about this item. `suggested` is NOT a mapping -- the figure does
            # not move until the student presses yes -- and `unasked` is how
            # the page knows whether there is a question left to put at all,
            # so a course whose one stray item is a safety quiz stops costing
            # a Gemini call on every visit.
            "suggested": row.suggested_to or "",
            "unasked": (row.map_source or "none") not in _MODEL_DECIDED_MAP,
            "conflict": row.conflict or "",
            "is_bonus": bool(row.is_bonus),
            "excluded": bool(row.excluded),
            "course_weight": row.course_weight,
            "posted": local_date_iso(row.posted_at, zone) if row.posted_at else "",
            "comment": row.comments or "",
            "link": content_href(_task_link_for_uid(user_id, row.task_uid), ""),
        })
    conflicts = []
    for row in rows:
        if row.conflict not in ("typed", "other_lms"):
            continue
        comp = next((c for c in catalogue if _grade_key(c["name"]) == _grade_key(row.mapped_to)), None)
        entry = comp["row"] if comp else None
        key = row.mapped_to
        if any(c["component"] == key for c in conflicts):
            continue
        conflicts.append({
            "component": key,
            "mine": ("%s/%s" % (_trim_number(entry.score), _trim_number(entry.max_score))
                     if entry is not None and entry.score is not None else ""),
            "theirs": "%s/%s" % (_trim_number(row.points), _trim_number(row.max_points)),
            "reason": row.conflict,
        })
    return {
        "course": course,
        "items": items,
        "components": [c["name"] for c in catalogue],
        "conflicts": conflicts,
        "disagreements": disagreements,
        "weights": weight_meta,
        "synced": sum(1 for r in rows if r.mapped_to and not r.conflict),
        "unmapped": sum(1 for r in items if r["map_source"] == "none" and not r["display_only"]),
        "source_label": _grade_source_label(rows),
        "marked": sum(1 for r in items if r["has_mark"]),
        "unmarked": sum(1 for r in items if not r["has_mark"]),
    }


def _trim_number(value):
    """16.0 reads as a typo on a grade sheet; 16 does not."""
    number = _lms_float(value)
    if number is None:
        return ""
    return str(int(number)) if abs(number - int(number)) < 1e-9 else ("%.2f" % number).rstrip("0")


def _task_link_for_uid(user_id, task_uid):
    if not task_uid:
        return ""
    row = Task.query.filter_by(user_id=user_id, source_uid=str(task_uid)).first()
    return str(row.source_link or "") if row else ""


@app.route("/api/updates")
@login_required
def academic_updates_api():
    updates = AcademicUpdate.query.filter_by(user_id=current_user.id).order_by(AcademicUpdate.created_at.desc()).limit(20).all()
    return jsonify({"updates": [{
        "id": u.id, "course": u.course_full, "type": u.update_type,
        "title": u.title, "detail": u.detail,
        "created_at": u.created_at.isoformat() if u.created_at else "",
        "is_read": bool(u.is_read),
    } for u in updates]})


@app.route("/api/course/<course_code>/ai-context")
@login_required
def course_ai_context(course_code):
    course = _normalize_course_code(course_code)
    contents = CourseContent.query.filter_by(user_id=current_user.id, course_full=course).order_by(CourseContent.updated_at.desc()).limit(20).all()
    cards = [c for c in sort_cards(build_grouped_cards(load_tasks())) if _normalize_course_code(c.get("course_full")) == course]
    return jsonify({
        "course": course,
        "content": [{"title": c.title, "type": c.content_type, "module": c.module_name, "text": (c.content_text or "")[:5000]} for c in contents],
        "assignments": [{"title": c.get("title"), "due": c.get("main_due_raw")} for c in cards],
    })


# A day cell is read top to bottom, so it has to run earliest first. The month
# grid appended in `sort_cards` order, which is the right order for the task
# QUEUE -- by urgency -- and inside a single day it put a 19:00 test above a
# 14:00 midterm. Reported from the calendar with both times on screen.
_NO_TIME_OF_DAY = 24 * 60 + 1          # sorts after every real time


def _time_of_day_key(item):
    """Minutes from midnight, or past the end of the day when none is known.

    An entry with no time is not an all-day event -- it is one whose time Nexora
    was never told -- so it cannot claim a place in the chronology and follows
    the entries that can. Python's sort is stable, so among equal times, and
    among the untimed, `sort_cards`' own ordering survives untouched.
    """
    raw = str(item.get("time") or "").strip()
    match = _TIME_RE.match(raw)
    if not match:
        return _NO_TIME_OF_DAY
    return int(match.group(1)) * 60 + int(match.group(2))


@app.route("/calendar")
@login_required
def calendar_page():
    month_raw = request.args.get("month", "")

    # The student's day, not the server's. `days_until` has always asked
    # `_today_for_request()`, so every entry's countdown was already on their
    # clock while the grid drawn around it was on UTC -- which is how this
    # survived: at 8pm in Ottawa on 31 October the page opened on November
    # with no cell marked today, and the entries inside it disagreed.
    today = _today_for_request()
    try:
        current_month = datetime.strptime(month_raw, "%Y-%m").date()
    except ValueError:
        current_month = date(today.year, today.month, 1)

    year = current_month.year
    month = current_month.month

    first_day = date(year, month, 1)
    last_day_num = calendar_module.monthrange(year, month)[1]
    last_day = date(year, month, last_day_num)

    prev_month = (first_day - timedelta(days=1)).replace(day=1)
    next_month = (last_day + timedelta(days=1)).replace(day=1)

    raw_tasks = load_tasks()
    # Completed work appears here and nowhere else in a calendar sense: the
    # dashboard's "Done recently" is a short list of the last few, and a
    # student asking "did I hand that in?" is asking about a DAY. Ticking
    # something off used to delete it from the month entirely, which reads as
    # the record being lost rather than the work being finished.
    cards = sort_cards(build_grouped_cards(raw_tasks))
    done_on_calendar = build_grouped_cards(raw_tasks, completed=True)
    for card in done_on_calendar:
        card["done"] = True
    cards = sort_cards(cards + done_on_calendar)

    # One colour per course. `cards` is every dated item the student has, not
    # just this month's, so the mapping does not change as they page through
    # the months -- a course that is green in September must be green in
    # October or the legend promises something it does not keep.
    #
    # Deliberately NOT every course they have ever enrolled in: a fourth-year
    # student has thirty, and courses with no work at all would eat the most
    # distinct colours and push the five they are actually taking onto shades
    # of each other. That was visible immediately -- SYSC2310 came out tan
    # against BIOL1103's amber because two work-free courses held green and
    # blue.
    colours = _student_course_colours(current_user.id)

    tasks_by_date = {}

    for c in cards:
        dleft = days_until(c.get("main_due_raw", ""), today=today)

        # Nothing is dropped for being old. The month grid is a record of a
        # term, and `dleft < -7` made every month before this one empty --
        # thirty-one squares drawn around work the student could see in
        # Brightspace. Past entries are MUTED instead, which is a thing the
        # page can say and an absence is not.

        due = parse_iso_date(c.get("main_due_raw", ""))

        if not due:
            continue

        if due.year == year and due.month == month:
            iso = due.isoformat()

            if iso not in tasks_by_date:
                tasks_by_date[iso] = []

            course = c.get("course_full", "") or "OTHER"
            color_index = colours.get(course, 0)
            major = _major_assessment_label(c.get("kind"), c.get("title", ""))

            task_ids = [i for i in (c.get("task_ids") or []) if i]
            tasks_by_date[iso].append({
                "title": c.get("title", "Task"),
                "course": course,
                "color_index": color_index,
                "status": "Done" if c.get("done") else status_for(c.get("main_due_raw", ""))[1],
                # Enough for the editor to open on this entry without a second
                # request. `id` is any row of the group; delete and edit resolve
                # the rest of the group from it server-side.
                "id": task_ids[0] if task_ids else "",
                "kind": c.get("kind") or "due",
                # "" for ordinary work; FINAL / MIDTERM / TEST / EXAM for the
                # three or four squares in a term that decide the grade.
                "major": major,
                "days_left": dleft,
                # What the mute reads off. `done` is a decision the student
                # made and `past` is a day that went by -- the
                # `_close_off_yesterday` split, and they are drawn
                # differently: done is struck through, past is only dimmed.
                "done": bool(c.get("done")),
                "past": dleft is not None and dleft < 0,
                "time": c.get("due_time") or "",
                "location": c.get("location") or "",
                "notes": c.get("notes") or "",
                "imported": (c.get("source") or "manual") != "manual",
                "link": content_href(c.get("source_link") or ""),
            })

    # Chronological within each day, once every entry for it is collected.
    for day_items in tasks_by_date.values():
        day_items.sort(key=_time_of_day_key)

    weeks = []
    week = []

    start_blank_days = first_day.weekday()

    for _ in range(start_blank_days):
        week.append(None)

    for day_num in range(1, last_day_num + 1):
        d = date(year, month, day_num)
        iso = d.isoformat()

        week.append({
            "day": day_num,
            "iso": iso,
            "is_today": d == today,
            "tasks": tasks_by_date.get(iso, []),
        })

        if len(week) == 7:
            weeks.append(week)
            week = []

    if week:
        while len(week) < 7:
            week.append(None)
        weeks.append(week)

    # The course list the "add an event" form offers, so a student picks rather
    # than types a code that has to match one Nexora already knows.
    known_courses = sorted({
        c.course_code for c in SyncedCourse.query.filter_by(user_id=current_user.id).all()
        if c.course_code and not bool(getattr(c, "is_hidden", False))
    } | {c.get("course_full") for c in cards if c.get("course_full") and c.get("course_full") != "OTHER"})

    # The existing feed address, if there is one; the page creates it on the
    # first press of Sync rather than on every visit.
    feed_token = _calendar_token(current_user)
    # Whether to offer the scan at all, decided WITHOUT a model: candidates are
    # plain SQL and a regex, so a calendar with nothing announced costs nothing.
    # Only when there is something new, and only once every few hours, does the
    # page spend a call on reading it.
    _scan_at = getattr(current_user, "announce_scan_at", None)
    _stale = _scan_at is None or (datetime.utcnow() - _scan_at) > timedelta(hours=ANNOUNCE_RESCAN_HOURS)
    _today = _today_for_request()
    _zone = _user_zone(current_user)
    # Outline dates are free -- already extracted, no model -- so they are worth
    # offering whenever one is pending, throttle or no throttle. Only reading
    # ANNOUNCEMENTS costs a call, and only that is rate limited.
    # Dates a confirmed outline states are ADDED, not offered: nothing about
    # them is a guess. The flag only decides whether the page bothers asking;
    # `/api/calendar/outline-dates` decides whether to do it, the same split
    # as `sync_due` and `/api/sync/auto`, so a page an hour old cannot force a
    # write and three open tabs write once between them.
    _outline_dates_pending = bool(_pending_outline_dates(current_user.id, _today, _zone))
    # What is left for the review banner: a date from an outline that has NOT
    # been confirmed. Those stay a suggestion, because an unchecked reading of
    # an outline is exactly what the student has not agreed to yet.
    _outline_pending = any(
        _today <= f["date"] <= _today + timedelta(days=ANNOUNCEMENT_HORIZON_DAYS)
        and not _already_on_the_calendar(current_user.id, f["course"], f["date"], f["title"])
        for f in _outline_dated_assessments(current_user.id, _today, _zone))
    _ann_pending = bool(_announcement_candidates(current_user.id, _today, _zone))

    return render_template(
        "calendar.html",
        # Whether a reminder can actually be EMAILED. Both halves are needed:
        # SMTP sends it, and the dispatch token is what lets a cron ask for it
        # to be sent. With either missing the entry is still made and still
        # shown -- it simply will not notify, and the sheet says so rather than
        # letting a student trust a notification that cannot arrive. The same
        # reasoning as /forgot-password refusing honestly instead of accepting
        # a request it cannot fulfil.
        reminders_deliver=bool(email_is_configured() and REMINDER_DISPATCH_TOKEN),
        announce_scan_due=bool(_outline_pending or (_ann_pending and _stale)),
        outline_dates_pending=_outline_dates_pending,
        weeks=weeks,
        calendar_feed_url=url_for("calendar_feed", token=feed_token, _external=True) if feed_token else "",
        month_title=current_month.strftime("%B %Y"),
        prev_month=prev_month.strftime("%Y-%m"),
        next_month=next_month.strftime("%Y-%m"),
        this_month=today.strftime("%Y-%m"),
        is_this_month=(year, month) == (today.year, today.month),
        today_iso=today.isoformat(),
        known_courses=known_courses,
        # The legend. A colour nobody can decode is just decoration, and he
        # asked for this by name: "so everyone knows what each color is".
        # Only courses that actually appear this month, or the legend lists a
        # first-year course against an empty grid.
        course_legend=[{"course": code, "color_index": colours.get(code, 0)}
                       for code in sorted({t["course"] for day in tasks_by_date.values() for t in day
                                           if t.get("course") and t["course"] != "OTHER"})],
        # The palette the recolour control offers, so the page cannot drift from
        # the ramp the templates actually define.
        course_colour_count=COURSE_COLOUR_COUNT,
        user=current_user,
    )


# ============================
# Calendar subscription (.ics)
# ============================
# Google Calendar cannot sign in to Nexora, so "connect my calendar" is a URL
# it polls rather than an OAuth grant. That needs no Google Cloud project and
# no verification, and it works in Apple Calendar and Outlook unchanged. The
# trade is that Google decides how often to refresh -- usually a few hours --
# and the events are read-only on their side.

ICS_WINDOW_PAST = 60      # days of finished work worth keeping visible
ICS_WINDOW_AHEAD = 400    # a full academic year plus a margin


def _ics_escape(value):
    """RFC 5545 text escaping. A comma or semicolon left raw ends the property
    early and Google silently drops the whole event."""
    return (str(value or "")
            .replace("\\", "\\\\").replace(";", "\\;")
            .replace(",", "\\,").replace("\r\n", "\\n")
            .replace("\n", "\\n").replace("\r", "\\n"))


def _ics_fold(line):
    """Lines are limited to 75 octets; longer ones continue with a leading
    space. Folding on characters would split a multi-byte one in half."""
    raw = line.encode("utf-8")
    if len(raw) <= 73:
        return line
    chunks = []
    while raw:
        head, raw = raw[:73], raw[73:]
        # never cut inside a UTF-8 sequence
        while raw and (raw[0] & 0xC0) == 0x80:
            head, raw = head + raw[:1], raw[1:]
        chunks.append(head.decode("utf-8"))
    return "\r\n ".join(chunks)


def _calendar_token(user, create=False):
    token = (user.calendar_token or "").strip()
    if not token and create:
        token = secrets.token_urlsafe(24)
        user.calendar_token = token
        db.session.commit()
    return token


def _feed_events(user, only=""):
    """Every dated, unfinished-or-recent item, as (task, date) pairs.

    `only="exams"` narrows it to the sittings that decide a grade.

    Everything was the only option, and on a real term that is unusable: a
    single September had ten items on one day -- "Lab Plagiarism Quiz",
    "Submission Folder", "Lab 1 Quiz - Available", "Modules 1 and 2 Quiz" --
    which buries the two dates a student keeps a calendar FOR. Reported with a
    screenshot of a Google Calendar month with no white space left in it.

    A personal calendar is not the same surface as Nexora's own. Nexora is
    where you go to see everything; a calendar is what you glance at, and it
    only works while a glance is worth taking.
    """
    today = date.today()
    rows = Task.query.filter_by(user_id=user.id).filter(
        (Task.sync_state.is_(None)) | (Task.sync_state != "dismissed")).all()
    seen = {}
    for row in rows:
        if (row.kind or "") == "junk":
            continue
        if only == "exams" and not _major_assessment_label(row.kind, row.title or ""):
            continue
        due = parse_iso_date(row.due_raw or "")
        if not due:
            continue
        if not (today - timedelta(days=ICS_WINDOW_PAST) <= due <= today + timedelta(days=ICS_WINDOW_AHEAD)):
            continue
        # An assignment can be three rows -- opens, due, closes. The calendar
        # shows the group once, and so should the feed.
        key = (row.group_id or row.id, due.isoformat())
        if key not in seen or (row.kind or "") == "due":
            seen[key] = (row, due)
    return list(seen.values())


# ============================
# Reminders
# ============================
# "Remind me of this at that time, and notify me that day." The storage is the
# easy half. The hard half is that nothing of Nexora's is running at that time,
# which is why REMINDER_DISPATCH_TOKEN and an external cron exist.


def _reminder_alarm_trigger(time_raw):
    """The VALARM TRIGGER for a reminder, relative to the event's own start.

    Relative, not absolute, and that is not a style choice: an absolute
    TRIGGER must be UTC and carry a Z, while every DTSTART this feed writes is
    a FLOATING local time deliberately -- the student's wall clock, which is
    the whole point of `local_date_iso`. Mixing the two would fire the alarm at
    the right number o'clock in the wrong zone.

    A timed reminder alarms at its start. One with no time is an all-day entry
    whose start is midnight, so the offset is the morning hour instead -- a
    notification at midnight is one nobody is awake for.
    """
    if _TIME_RE.match((time_raw or "").strip()):
        return "PT0S"
    return "PT%dH" % max(0, min(23, REMINDER_DEFAULT_HOUR))


def _reminder_instant_utc(due_raw, due_time, zone):
    """The UTC instant a reminder should fire, from the student's own clock.

    The day and the time are stored exactly as the student gave them -- their
    calendar day, their wall clock -- and this is the single place that turns
    the pair into an instant. Storing the instant alongside them would be a
    second copy of one fact, and two copies of a date is how this app once
    showed a deadline a day late on one screen and correctly on another.

    Returns None for a row with no readable date, which is never due.
    """
    day = parse_iso_date((due_raw or "").strip())
    if not day:
        return None
    raw = (due_time or "").strip()
    if _TIME_RE.match(raw):
        hour, minute = (int(part) for part in raw.split(":"))
    else:
        hour, minute = REMINDER_DEFAULT_HOUR, 0
    local = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def _reminder_is_sendable(row, zone, now_utc):
    """(send_now, instant, why_not).

    Bounded at both ends deliberately. Too early is obvious; too late matters
    just as much, because a dispatcher that has been down for three days must
    not deliver three days of notices at once.
    """
    instant = _reminder_instant_utc(row.due_raw, row.due_time, zone)
    if instant is None:
        return False, None, "no date"
    if (row.reminder_state or "") == "sent":
        return False, instant, "already sent"
    if row.completed or (row.sync_state or "active") == "dismissed":
        return False, instant, "done or deleted"
    if instant > now_utc:
        return False, instant, "not yet"
    if instant < now_utc - timedelta(hours=REMINDER_CATCHUP_HOURS):
        # Never stamped as sent, because it was not. It stays on the calendar
        # and reads as past, which is the truth.
        return False, instant, "too late to be useful"
    last = row.reminded_at
    if last is not None and last > now_utc - timedelta(minutes=REMINDER_RETRY_MINUTES):
        return False, instant, "tried a moment ago"
    return True, instant, ""


def _reminder_when_phrase(instant_utc, zone, now_utc):
    """"Today at 09:00" -- on the student's clock, never the server's."""
    local = instant_utc.replace(tzinfo=timezone.utc).astimezone(zone)
    today = now_utc.replace(tzinfo=timezone.utc).astimezone(zone).date()
    gap = (local.date() - today).days
    day = {0: "Today", -1: "Yesterday", 1: "Tomorrow"}.get(gap)
    if day is None:
        day = local.strftime("%A %d %B")
    return "%s at %s" % (day, local.strftime("%H:%M"))


def _reminder_email(row, zone, instant_utc, now_utc, link=""):
    """(subject, body). Plain text, because send_email sends plain text."""
    title = (row.title or "Reminder").strip()
    when = _reminder_when_phrase(instant_utc, zone, now_utc)
    lines = [title, "", when + "."]
    course = (row.course_full or "").strip()
    if course and course != "OTHER":
        lines.append("Course: " + course)
    if (row.location or "").strip():
        lines.append("Where: " + row.location.strip())
    if (row.notes or "").strip():
        lines += ["", row.notes.strip()]
    lines += ["", "--", "You set this reminder in Nexora."]
    if link:
        lines.append(link)
    return "Reminder: " + title[:120], "\n".join(lines)


def _dispatch_reminders(now_utc=None, link=""):
    """Send every reminder whose moment has come. Returns a count dict.

    Idempotent under overlapping calls, which matters because a cron that fires
    every five minutes will overlap a slow SMTP server: the attempt is stamped
    and COMMITTED before the message is sent, so a second caller arriving
    mid-send sees "tried a moment ago" and leaves it alone. The outcome is
    written afterwards, which is why `reminded_at` and `reminder_state` are two
    columns rather than one.
    """
    now_utc = now_utc or datetime.utcnow()
    counts = {"considered": 0, "sent": 0, "failed": 0, "waiting": 0,
              "blocked": 0, "too_late": 0,
              "email_configured": email_is_configured()}

    rows = (Task.query
            .filter(Task.kind == REMINDER_KIND,
                    Task.completed.is_(False),
                    db.or_(Task.reminder_state.is_(None),
                           Task.reminder_state != "sent"))
            .order_by(Task.due_raw.asc())
            .limit(500).all())

    zones, batch = {}, 0
    for row in rows:
        counts["considered"] += 1
        if row.user_id not in zones:
            zones[row.user_id] = _user_zone(db.session.get(User, row.user_id))
        zone = zones[row.user_id]
        send, instant, why = _reminder_is_sendable(row, zone, now_utc)
        if not send:
            if why == "too late to be useful":
                counts["too_late"] += 1
            elif why in ("not yet", "tried a moment ago"):
                counts["waiting"] += 1
            continue
        if batch >= REMINDER_BATCH_MAX:
            counts["waiting"] += 1
            continue
        user = db.session.get(User, row.user_id)
        if user is None or not (user.email or "").strip():
            continue
        # With no SMTP there is nothing to attempt. Claiming the row and
        # marking it failed would spend its catch-up window on a send that was
        # never tried, so a reminder would stay unsent even if SMTP were
        # configured two minutes later. Report it instead; the count is the
        # only place anyone can see this.
        if not counts["email_configured"]:
            counts["blocked"] += 1
            continue
        # Claim it first. A send that hangs and is killed must not come back
        # round and be sent twice.
        row.reminded_at = now_utc
        row.reminder_state = "failed"
        db.session.commit()
        batch += 1
        subject, body = _reminder_email(row, zone, instant, now_utc, link=link)
        if send_email(user.email, subject, body):
            row.reminder_state = "sent"
            counts["sent"] += 1
        else:
            counts["failed"] += 1
        db.session.commit()
    return counts


@app.route("/api/reminders/dispatch", methods=["POST"])
# An external cron calls this with REMINDER_DISPATCH_TOKEN and no session at
# all. Nothing it does is attributable to a signed-in student, so there is no
# cookie for a cross-site page to make the browser attach.
@csrf_exempt
@limiter.limit("240 per hour")
def reminders_dispatch():
    """Called by an external scheduler, because this app has none.

    POST, not GET, for the reason /api/tour is: a prefetch or a link preview
    must not spend it.

    With no token configured this is a 404 and so is a wrong token -- off means
    gone, and a route that answers differently to a bad credential confirms it
    exists. That is the lesson the Outlook probe taught by answering 302 to an
    anonymous caller while a nonsense path answered 404.
    """
    if not REMINDER_DISPATCH_TOKEN:
        abort(404)
    supplied = (request.headers.get("X-Nexora-Token")
                or request.args.get("token") or "").strip()
    if not supplied or not secrets.compare_digest(supplied, REMINDER_DISPATCH_TOKEN):
        abort(404)
    try:
        link = url_for("calendar_page", _external=True)
    except Exception:
        link = ""
    counts = _dispatch_reminders(link=link)
    # Said plainly, because a cron's log is the only place anyone will see it:
    # a dispatcher that runs perfectly and sends nothing because SMTP is
    # unconfigured looks identical to one that had nothing to send.
    if counts["sent"] or counts["failed"] or counts["blocked"]:
        app.logger.info("Reminder dispatch: %s", counts)
    return jsonify(counts)


def _build_ics(user, events, only=""):
    stamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    # The subscribed calendar's own name, because a student may end up with
    # both and has to be able to tell which is which in Google's sidebar --
    # and, when they want it gone, which one to unsubscribe from.
    name = "Nexora exams" if only == "exams" else "Nexora"
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0",
        "PRODID:-//Nexora//Academic calendar//EN",
        "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
        f"X-WR-CALNAME:{name}",
        "X-WR-CALDESC:" + ("Tests, midterms and finals from Nexora"
                           if only == "exams" else "Deadlines and exams imported into Nexora"),
        # A hint only: Google honours its own refresh schedule regardless.
        "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
        "X-PUBLISHED-TTL:PT6H",
    ]
    for row, due in events:
        title = row.title or "Untitled"
        course = row.course_full or ""
        summary = f"{course} - {title}" if course and course != "OTHER" else title
        lines.append("BEGIN:VEVENT")
        lines.append(f"UID:{row.id}@nexora")
        lines.append(f"DTSTAMP:{stamp}")
        time_raw = (row.due_time or "").strip()
        if _TIME_RE.match(time_raw):
            hour, minute = time_raw.split(":")
            start = f"{due.strftime('%Y%m%d')}T{hour}{minute}00"
            end_hour = (int(hour) + 1) % 24
            # A one-hour block is a guess, but a zero-length event is invisible
            # in Google's month view, which defeats the point of the feed.
            end_day = due + timedelta(days=1) if int(hour) == 23 else due
            lines.append(f"DTSTART:{start}")
            lines.append(f"DTEND:{end_day.strftime('%Y%m%d')}T{end_hour:02d}{minute}00")
        else:
            # All-day. DTEND is exclusive in iCalendar, so it is the next day.
            lines.append(f"DTSTART;VALUE=DATE:{due.strftime('%Y%m%d')}")
            lines.append(f"DTEND;VALUE=DATE:{(due + timedelta(days=1)).strftime('%Y%m%d')}")
        lines.append(f"SUMMARY:{_ics_escape(summary)}")
        if row.location:
            lines.append(f"LOCATION:{_ics_escape(row.location)}")
        detail = row.notes or ""
        if (row.kind or "") == "exam":
            detail = (detail + "\n" if detail else "") + "Exam"
        if detail:
            lines.append(f"DESCRIPTION:{_ics_escape(detail)}")
        if row.completed:
            lines.append("STATUS:CANCELLED")
        # A reminder carries an alarm, so the student's own calendar app
        # notifies them on their phone without Nexora sending anything. It is a
        # second channel and it costs nothing, but it is not a substitute for
        # the email: Google refreshes a subscribed feed on its own schedule, up
        # to once a day, so a reminder set today for tonight may never reach it
        # in time.
        if (row.kind or "") == REMINDER_KIND and not row.completed:
            lines.append("BEGIN:VALARM")
            lines.append("TRIGGER:" + _reminder_alarm_trigger(time_raw))
            lines.append("ACTION:DISPLAY")
            lines.append(f"DESCRIPTION:{_ics_escape(summary)}")
            lines.append("END:VALARM")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(_ics_fold(line) for line in lines) + "\r\n"


@app.route("/calendar/feed/<token>.ics")
@limiter.limit("60 per hour")
def calendar_feed(token):
    """Deliberately unauthenticated: the token is the credential, because the
    calendar app fetching this has no way to sign in. Nothing here is writable
    and nothing but this student's own dated items is returned."""
    token = (token or "").strip()
    if len(token) < 20:
        return Response("Not found", status=404, mimetype="text/plain")
    user = User.query.filter_by(calendar_token=token).first()
    if not user:
        return Response("Not found", status=404, mimetype="text/plain")
    # A query parameter rather than a second token: the token is the
    # credential, and minting one per scope would mean a student who changes
    # their mind has two live addresses to the same private data.
    only = "exams" if request.args.get("only", "").strip().lower() in ("exams", "exam", "major") else ""
    body = _build_ics(user, _feed_events(user, only), only)
    # content_type, not mimetype: Flask appends its own charset to a mimetype,
    # and "text/calendar; charset=utf-8; charset=utf-8" is not a header anyone
    # should have to parse.
    return Response(body, content_type="text/calendar; charset=utf-8", headers={
        "Content-Disposition": 'inline; filename="nexora.ics"',
        "Cache-Control": "private, max-age=900",
        # The URL is a secret; keeping it out of search engines is free.
        "X-Robots-Tag": "noindex, nofollow",
    })


@app.route("/api/calendar/feed", methods=["GET", "POST", "DELETE"])
@login_required
def calendar_feed_link():
    """GET reads the link, POST creates one, POST {rotate:true} replaces it,
    DELETE turns the feed off.

    **The GET used to mint the token**, which is a GET that creates a
    credential -- and the address in that URL IS the credential, which is why
    `/calendar/feed/<token>.ics` is deliberately unauthenticated. Any page
    anywhere could make a signed-in student's browser create one; the attacker
    could not read the response, so nothing leaked, but a credential coming
    into existence because somebody else asked is the wrong shape whatever the
    consequence turns out to be, and CLAUDE.md already says visiting the
    calendar must never mint one.

    Creating and rotating are kept apart on purpose. They were the same POST,
    which made "give me my link" indistinguishable from "replace my link" --
    and replacing it stops every calendar already subscribed from updating,
    silently, until the student pastes the new address in. So the create is
    idempotent: asked twice, it returns the same address.
    """
    if request.method == "DELETE":
        current_user.calendar_token = ""
        db.session.commit()
        return jsonify({"ok": True, "url": ""})

    rotate = bool((request.get_json(silent=True) or {}).get("rotate"))
    if request.method == "POST" and rotate:
        current_user.calendar_token = secrets.token_urlsafe(24)
        db.session.commit()

    token = _calendar_token(current_user, create=(request.method == "POST"))
    return jsonify({"ok": True, "rotated": rotate,
                    "url": (url_for("calendar_feed", token=token, _external=True)
                            if token else "")})


def _known_brightspace_home(user_id):
    """The origin this student's own courses came from, if any are imported.

    The page shipped with a hard link to brightspace.carleton.ca. The scraper is
    deliberately university-agnostic -- `location.origin` plus D2L's own API --
    so sending every student to one university's login page is both wrong and
    the kind of thing that makes an app look like it was built for one campus.
    With nothing imported yet there is nothing to know, and the page says so
    instead of guessing.
    """
    rows = (SyncedCourse.query.filter_by(user_id=user_id)
            .order_by(SyncedCourse.id.desc()).limit(40).all())
    for row in rows:
        url = str(row.brightspace_url or "").strip()
        m = re.match(r"(https://[^/]+)/", url + "/")
        if m:
            return m.group(1) + "/d2l/home"
    return ""


@app.route("/extension/nexora-sync.zip")
@login_required
def extension_download():
    """The packaged extension, for installing without the Chrome Web Store.

    Signed in only: it is not secret, but it is the thing that pushes a
    student's courses into an account, and an unauthenticated download link on
    a public page is a slightly different object -- one that gets indexed,
    hotlinked and served to people who never saw the instructions beside it.

    The version comes from the manifest inside the zip rather than a constant
    here, because a constant is a second place to forget.
    """
    if not EXTENSION_ZIP_AVAILABLE:
        return Response("The extension package is not available on this deploy.",
                        status=404, mimetype="text/plain")
    version = ""
    try:
        with zipfile.ZipFile(EXTENSION_ZIP) as bundle:
            version = str(json.loads(bundle.read("manifest.json")).get("version") or "")
    except Exception:
        version = ""
    name = f"nexora-sync-{version}.zip" if version else "nexora-sync.zip"
    return send_file(EXTENSION_ZIP, as_attachment=True, download_name=name,
                     mimetype="application/zip")


def _setup_state(user_id):
    """How far through setting up this account is.

    Everything a new student needs was already written on the connect pages --
    install, pin, import, calendar feed -- and nothing ever SENT them there. An
    account landed on an empty dashboard and had to find "Brightspace" in the
    rail on its own, which is the step that was being covered by Bassem telling
    people what to do in person. That does not scale past his friends.
    """
    courses = SyncedCourse.query.filter_by(user_id=user_id).count()
    deadlines = (Task.query.filter_by(user_id=user_id)
                 .filter(Task.source != "manual").count())
    return {"courses": courses, "deadlines": deadlines,
            "connected": bool(courses or deadlines)}


@app.route("/start")
@login_required
def start_here():
    """One question, then the page that answers it.

    A student who has connected something does not need this and is not shown
    it -- an onboarding screen that keeps appearing after you are set up reads
    as the app being broken.
    """
    state = _setup_state(current_user.id)
    if state["connected"]:
        return redirect(url_for("home"))
    return render_template("start.html", setup=state, extension_url=EXTENSION_URL)


@app.route("/connect-brightspace")
@login_required
def connect_brightspace():
    feed_url = load_feed_url()
    # "Where things stand" is a claim about the whole account, so it reads
    # every source rather than `User.last_sync`, which only the calendar feed
    # ever writes. A student who imported through the extension was told
    # "Not synchronized yet -- Last successful sync: Never" on the page they
    # opened to check, with their courses already in the app. Same defect as
    # the rail; see `_last_sync_seen`.
    seen = _last_sync_seen()
    last_sync = seen["at"]

    # The student's clock, not the server's. See local_stamp.
    last_sync_text = local_stamp(last_sync, "%b %d, %Y at %I:%M %p") or "Never"

    return render_template(
        "connect_brightspace.html",
        feed_url=feed_url,
        last_sync_text=last_sync_text,
        synced_courses=seen["courses"],
        sync_status=current_user.sync_status or "never",
        sync_message=current_user.sync_message or "Not synchronized yet.",
        brightspace_home=_known_brightspace_home(current_user.id),
        user=current_user,
    )


@app.post("/delete/<group_id>")
@login_required
def delete_group(group_id):
    Task.query.filter_by(user_id=current_user.id, group_id=str(group_id)).delete()
    db.session.commit()

    view = request.args.get("view", "today")
    course_filter = request.args.get("course", "all")
    deadlines_only = request.args.get("deadlines", "yes")

    return redirect(url_for("home", view=view, course=course_filter, deadlines=deadlines_only))


@app.post("/import")
@login_required
def import_ics_file():
    file = request.files.get("ics_file")

    if not file or file.filename == "":
        return redirect(url_for("home"))

    if not file.filename.lower().endswith(".ics"):
        return redirect(url_for("home"))

    raw = file.read().decode("utf-8", errors="ignore")
    try:
        counts = import_calendar_string(raw, mark_missing=False)
        save_sync_result(
            "success",
            f"Backup import complete: {counts['added']} added and {counts['updated']} updated.",
            successful=True,
        )
    except Exception as exc:
        save_sync_result("error", f"Backup import failed: {exc}")
    return redirect(url_for("connect_brightspace"))


@app.post("/save_feed")
@login_required
def save_feed():
    feed_url = (request.form.get("feed_url") or "").strip()
    if not feed_url:
        save_sync_result("error", "Paste your Brightspace calendar feed link first.")
        return redirect(url_for("connect_brightspace"))
    if not validate_feed_url(feed_url):
        save_sync_result("error", "That is not a valid Carleton Brightspace HTTPS calendar feed link.")
        return redirect(url_for("connect_brightspace"))

    save_feed_url(feed_url)
    try:
        perform_feed_sync()
    except Exception as exc:
        app.logger.warning("Initial Brightspace sync failed: %s", exc)
        save_sync_result("error", f"Link saved, but synchronization failed: {exc}")
    return redirect(url_for("connect_brightspace"))


# POST, for the reason `/api/sync/auto` and `/api/tour` are: this fetches the
# university's feed and writes deadlines, and a GET that changes something can
# be fired by a link, an <img> tag or a crawler. It was reachable as
# `<a href="/sync">`, so any page anywhere could make a signed-in student's
# browser spend a network call on Carleton and rewrite their calendar.
@app.post("/sync")
@login_required
def sync_now():
    try:
        perform_feed_sync()
    except Exception as exc:
        app.logger.warning("Manual Brightspace sync failed: %s", exc)
        save_sync_result("error", f"Synchronization failed: {exc}")
    return redirect(url_for("connect_brightspace"))


# The automatic feed sync, asked for by the dashboard once it has painted
# rather than run inside its render. POST, not GET, for the same reason
# `/api/tour` is: a prefetch or a crawler must not be able to spend it.
@app.post("/api/sync/auto")
@login_required
def sync_auto():
    """Run the due feed sync, if one really is due.

    `home()` decides whether to ASK for this, from a flag computed at render
    time; this decides whether to DO it. The two are deliberately separate,
    because the page may be a minute old by the time the fetch lands and a
    student with three tabs open fires three of these. `auto_sync_if_needed`
    re-checks `should_auto_sync` and stamps `last_sync_attempt` before the
    attempt, so the first request through here claims the slot and the rest
    return `ran: false` without touching the university.
    """
    result = auto_sync_if_needed()
    counts = result["counts"]
    changed = sum(int(counts.get(k) or 0) for k in ("added", "updated", "removed"))
    return jsonify({"ok": result["ok"], "ran": result["ran"],
                    "changed": changed, "counts": counts})


@app.route("/grade-calculator")
@login_required
def grade_calculator():
    """One page for every course's grades, rather than one page per course.

    Opening a course workspace to read a grading scheme meant a navigation per
    course, which for a full term is most of what a student does here. The
    picker puts the same thing behind a dropdown; the workspace is untouched
    and still works.
    """
    user_id = current_user.id
    profiles = {p.course_full: p for p in
                CourseOutlineProfile.query.filter_by(user_id=user_id).all()}
    synced = _newest_offering_per_code(
        c for c in SyncedCourse.query.filter_by(user_id=user_id).all()
        if c.course_code and not bool(getattr(c, "is_hidden", False)))
    graded = {row.course_full for row in
              GradeEntry.query.filter_by(user_id=user_id).with_entities(
                  GradeEntry.course_full).distinct()}

    courses = []
    for code in sorted(set(synced) | set(profiles) | graded):
        if not code or code == "OTHER":
            continue
        profile = profiles.get(code)
        confirmed = None
        if profile:
            try:
                confirmed = bool(json.loads(profile.grading_json or "{}").get("confirmed"))
            except Exception:
                confirmed = False
        courses.append({
            "code": code,
            "name": (synced.get(code).course_name if synced.get(code) else "") or code,
            "term": (synced.get(code).term if synced.get(code) else "") or "",
            "analyzed": profile is not None,
            "confirmed": confirmed,
        })

    # Grouped for the picker, newest term first, and the current term first of
    # all. A flat list of every course a student has ever taken is unusable by
    # second year -- the template renders these as <optgroup>s.
    for course in courses:
        course["term_label"] = _term_label(course["term"])
    current_label = _current_term_label()
    course_terms = sorted({c["term_label"] for c in courses},
                          key=_term_sort_key, reverse=True)
    if current_label in course_terms:
        course_terms.remove(current_label)
        course_terms.insert(0, current_label)
    course_groups = [{"label": label,
                      "courses": [c for c in courses if c["term_label"] == label]}
                     for label in course_terms]

    requested = _normalize_course_code(request.args.get("course", "") or "")
    if requested and not any(c["code"] == requested for c in courses):
        requested = ""

    # The OVERVIEW. This page was a course picker with nothing above it, so a
    # student wanting to know where their term stood had to choose a course,
    # read it, choose the next and remember the last -- five navigations to
    # answer one question, on the page the rail calls Grades.
    #
    # Scoped to ONE term, and that is the design rather than a default: the
    # overview asks `_compute_official_result` per course, which the dashboard
    # card goes to great lengths to avoid because it can face 400 of them. A
    # term is five or six. The switcher is how the rest stays reachable, and
    # the current term leads because a student looking at Grades means now.
    overview_term = str(request.args.get("term") or "").strip()
    if overview_term not in course_terms and requested:
        # Drilling into a course from an older term must not flip the overview
        # back to this one underneath it: the card the student just clicked
        # would vanish from the grid they clicked it in. An explicit `?term=`
        # still wins, because that is the student saying which term.
        overview_term = next((c["term_label"] for c in courses
                              if c["code"] == requested), "")
    if overview_term not in course_terms:
        overview_term = course_terms[0] if course_terms else ""
    overview = _grades_overview(
        user_id, [c for c in courses if c["term_label"] == overview_term])
    # Newest first within the term, by code, so the order is the student's own
    # list rather than whichever row the query happened to yield -- the
    # `_newest_offering_per_code` lesson one screen over.
    overview.sort(key=lambda c: c["code"])

    # The calculator converts a running total into a letter, so it needs the
    # student's own scale rather than a hardcoded one.
    return render_template("grade_calculator.html",
                           grading_scale=_get_user_grading_scale(user_id),
                           overview=overview, overview_term=overview_term,
                           course_terms=course_terms,
                           courses=courses, course_groups=course_groups,
                           requested_course=requested)


@app.route("/api/analyze-outline", methods=["POST"])
@ai_limit
@login_required
@requires_active
def analyze_outline_generic():
    """Analyze an uploaded or pasted course outline and return grade components."""
    text = ""
    filename = "Pasted course outline"
    uploads = request.files.getlist("files") or request.files.getlist("file")
    uploads = [u for u in uploads if u and u.filename]
    if uploads:
        if len(uploads) > 8:
            return jsonify({"success": False, "error": "Upload at most 8 screenshots/pages at once.", "components": []}), 400
        try:
            parts = []
            names = []
            for index, upload in enumerate(uploads, 1):
                item_name, extracted, _file_hash, _size = _extract_uploaded_course_file(upload)
                extracted = _sanitize_extracted_text(extracted)
                if not extracted:
                    raise ValueError(f"Nexora could not read visible text from {item_name}.")
                names.append(item_name)
                parts.append(f"\n===== UPLOAD {index}: {item_name} =====\n{extracted}")
            filename = names[0] if len(names) == 1 else f"{len(names)} outline uploads"
            text = "\n".join(parts)
        except ValueError as exc:
            app.logger.warning('Generic outline extraction failed: %s', exc)
            return jsonify({"success": False, "error": str(exc), "components": []}), 422
        except Exception:
            app.logger.exception("Generic outline upload failed")
            return jsonify({"success": False, "error": "Nexora could not read one of these outline files.", "components": []}), 422
    else:
        data = request.get_json(silent=True) or {}
        text = str(data.get("text") or "")

    text = _sanitize_extracted_text(text)
    if len(text.strip()) < 20:
        return jsonify({"success": False, "error": "The outline text is empty or too short.", "components": []}), 400

    try:
        # Was a four-line prompt with a components-only schema while the course
        # workspace analyzed the same outline against the full one. Sharing the
        # builder means selection rules, aggregate minimums and scheme gates are
        # recognised here too, and reasoning=True matches the tier that decision
        # deserves on both paths.
        prompt = _outline_analysis_prompt(text, "COURSE")
        parsed = _gemini_json(
            "You are a precise university course-outline parser. Output only valid JSON.",
            prompt,
            4000,
            0.1,
            reasoning=True,
        )
    except Exception as exc:
        app.logger.warning("Generic Gemini outline analysis failed; using local parser: %s", exc)
        parsed = _local_outline_analysis(text, "COURSE")

    if not isinstance(parsed, dict):
        parsed = {}

    # An outline that never states a weight must not come back carrying any.
    # The pipeline has the same guard; both paths analyse the same documents
    # and a student must not get a fabricated scheme from whichever one they
    # happened to use. See _scheme_is_uncorroborated.
    uncorroborated = _scheme_is_uncorroborated(parsed, text)
    if uncorroborated:
        parsed = dict(parsed, components=[], grading_options=[])
    parsed = _verify_contacts(parsed, text)
    parsed = _gate_conditional_transfers(parsed, text)

    components = []
    total = 0.0
    for comp in parsed.get("components") or []:
        if not isinstance(comp, dict):
            continue
        try:
            weight = float(comp.get("weight") or 0)
        except (TypeError, ValueError):
            continue
        name = str(comp.get("name") or "Assessment").strip()
        if not name or weight <= 0 or weight > 100:
            continue
        components.append({
            "name": name[:120],
            "weight": round(weight, 2),
            "score": "",
            "category": str(comp.get("category") or "assessment")[:50],
            "notes": str(comp.get("notes") or "")[:500],
        })
        total += weight

    if not components:
        app.logger.warning(
            "Generic outline analysis produced zero components. raw_components=%r extracted_chars=%d",
            parsed.get("components"), len(text),
        )

    return jsonify({
        "success": bool(components),
        "filename": filename,
        "components": components,
        "total_weight": round(total, 2),
        "pass_mark": parsed.get("pass_mark", 50),
        "final_minimum": parsed.get("final_minimum"),
        "component_minimums": parsed.get("component_minimums") or [],
        "rules": parsed.get("rules") or [],
        "error": ("" if components else
                  ("This outline does not say what each assessment is worth -- the weighting "
                   "is announced separately. Nexora will not guess weights nobody wrote; add "
                   "them yourself once you have them."
                   if uncorroborated else "No clear grade components were detected.")),
    })

@app.route("/api/sync/file", methods=["POST"])
@csrf_exempt   # bearer token, no cookie
def sync_course_file():
    user = _extension_user_from_request()
    if not user:
        return jsonify({"error": "Invalid or missing extension token."}), 401
    access = _entitlement(user)
    if not access["active"]:
        # This is the read-only state, seen from the extension's side: what is
        # already imported stays, and nothing new arrives.
        return jsonify({"error": access["message"], "subscription_required": True}), 402
    uploaded = request.files.get("file")
    if not uploaded:
        return jsonify({"error": "No file supplied."}), 400
    try:
        metadata = json.loads(request.form.get("metadata") or "{}")
    except Exception:
        metadata = {}
    course = _normalize_course_code(metadata.get("course") or "OTHER")
    source_uid = str(metadata.get("source_uid") or metadata.get("source_url") or uuid4().hex)[:255]
    raw_name = metadata.get("file_name") or uploaded.filename or "resource"
    filename = secure_filename(raw_name) or f"resource-{uuid4().hex[:8]}"
    data = uploaded.read()
    if len(data) > 25 * 1024 * 1024:
        return jsonify({"error": "File exceeds 25 MB limit."}), 413
    digest = hashlib.sha256(data).hexdigest()
    folder = os.path.join(app.root_path, "static", "nexora_uploads", str(user.id), course)
    os.makedirs(folder, exist_ok=True)
    stored_name = f"{digest[:14]}-{filename}"
    path = os.path.join(folder, stored_name)
    if not os.path.exists(path):
        with open(path, "wb") as f:
            f.write(data)
    stored_url = url_for("static", filename=f"nexora_uploads/{user.id}/{course}/{stored_name}")
    record = SyncedFile.query.filter_by(user_id=user.id, source_uid=source_uid).first()
    if not record:
        record = SyncedFile(id=uuid4().hex, user_id=user.id, source_uid=source_uid)
        db.session.add(record)
    record.course_full = course
    record.original_source_url = str(metadata.get("source_url") or "")[:4000]
    record.stored_url = stored_url
    record.file_name = filename
    record.mime_type = uploaded.mimetype or "application/octet-stream"
    record.file_size = len(data)
    record.content_hash = digest
    record.updated_at = datetime.utcnow()
    content = CourseContent.query.filter_by(user_id=user.id, source_uid=source_uid).first()
    if content:
        # The copy goes in its OWN field. This used to do two destructive
        # things, and neither was survivable:
        #
        #   content.source_url = stored_url
        #   content.content_text = json.dumps({...,"stored_file": True})
        #
        # The first replaced the university's link with a path under
        # `static/nexora_uploads/`, which Render wipes on every deploy -- so
        # the row ended up pointing at a file that no longer existed, where a
        # working Brightspace link used to be. The second threw away the
        # extracted text, which is the only thing the tutor, the summariser
        # and the outline analyser can actually read, and replaced it with a
        # six-word JSON stub.
        #
        # Nothing calls this route today -- the extension posts to
        # /api/sync/process-content, which extracts text and stores no file --
        # so this was a loaded gun rather than a live fire. It is unloaded now.
        content.stored_url = stored_url
        content.updated_at = datetime.utcnow()
    db.session.commit()
    return jsonify({"ok": True, "stored_url": stored_url, "file_name": filename, "size": len(data)})

# ============================
# Error handling
# ============================
# Without these, an unhandled error rendered the bare Werkzeug page to a
# student, and a rate-limited request looked like the site was broken rather
# than like a limit they had hit.

def _wants_json():
    """True when the caller is the front-end's fetch() rather than a browser nav."""
    if request.path.startswith("/api/"):
        return True
    return request.accept_mimetypes.best == "application/json"


def _error_response(code, title, message):
    if _wants_json():
        return jsonify({"error": message}), code
    return render_template("error.html", code=code, title=title, message=message), code


# ============================
# Response headers
# ============================
# There were none. For an app holding someone's grades that is worth fixing
# before it is worth charging for: without X-Frame-Options any site can put
# Nexora in an invisible iframe over its own buttons, and without a CSP an
# injected <script src> can reach any host it likes.
#
# The policy names the four origins the pages actually use. 'unsafe-inline' is
# in there because every page carries its own <style> and <script> block --
# it weakens the XSS half of CSP but keeps the part that matters most here,
# which is that script can only ever come from these hosts.
_CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' https://fonts.gstatic.com data:",
    # Course images come from whichever LMS the student uses, and that domain
    # is not known ahead of time.
    "img-src 'self' data: blob: https:",
    "connect-src 'self'",
    "frame-ancestors 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "object-src 'none'",
])


@app.after_request
def _security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Content-Security-Policy", _CSP)
    if IS_PRODUCTION:
        # Only in production: sending HSTS from a local http server would pin
        # localhost to https in the developer's browser.
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.errorhandler(404)
def handle_not_found(_exc):
    return _error_response(404, "Page not found", "That page does not exist. It may have been renamed or removed.")


@app.errorhandler(413)
def handle_too_large(_exc):
    return _error_response(
        413, "That file is too large",
        "Uploads are limited to 64 MB in total. Try fewer pages, or compress the screenshots first.",
    )


@app.errorhandler(429)
def handle_rate_limited(exc):
    """Say what ran out, in a sentence.

    Flask-Limiter's `description` is the raw rule -- "12 per 1 hour" -- and it
    was glued straight onto the sentence after it, so the calendar showed
    "12 per 1 hour This limit protects the shared AI quota every student's
    outline analysis depends on." Reported as part of a feature looking broken,
    which is fair: it reads like a stack trace.
    """
    detail = str(getattr(exc, "description", "") or "").strip()
    rule = re.match(r"^(\d+)\s+per\s+(?:1\s+)?(\w+)", detail)
    if rule:
        said = f"That is the limit of {rule.group(1)} per {rule.group(2)} for this feature. "
    else:
        said = "That is more requests than Nexora allows in a short time. "
    return _error_response(
        429, "Slow down for a moment",
        said + "It protects the Gemini quota every student's outline analysis "
               "shares. Nothing is lost, and the allowance refills on its own.",
    )


@app.errorhandler(500)
@app.errorhandler(Exception)
def handle_unexpected(exc):
    # Re-raise the HTTP errors handled above so they keep their own responses.
    from werkzeug.exceptions import HTTPException
    if isinstance(exc, HTTPException):
        return exc
    app.logger.exception("Unhandled error on %s %s", request.method, request.path)
    return _error_response(
        500, "Something went wrong",
        "Nexora hit an unexpected error. It has been logged. Try again, and if it keeps happening the problem is on our side, not yours.",
    )


@app.context_processor
def _inject_contact():
    """SUPPORT_EMAIL, everywhere. Kept out of the templates so a personal address
    can never be hardcoded onto a page the whole internet can read.

    The same reasoning applies to the trial length and the corpus size: both
    are quoted as fact on public pages, both move, and both were hardcoded.
    /signup carried "Free while you study" for one deploy after the trial went
    live -- a promise of permanent free access on the page where someone
    commits -- and it would have drifted again, because signup renders from
    five different places and only one of them passes anything.
    """
    return {"contact_email": SUPPORT_EMAIL,
            "trial_days": TRIAL_DAYS,
            # Beside `trial_days` for exactly the reason that one is here: the
            # public pages quote the trial as fact, and while billing is off
            # "Free for 30 days" is a promise that UNDERSTATES what is on
            # offer. One flag, read in the same place as the number it
            # qualifies, so the two cannot drift apart.
            "billing_enabled": BILLING_ENABLED,
            # Quoted to the student on the profile form and enforced by
            # _password_problem. Two copies of a number drift.
            "min_password_length": MIN_PASSWORD_LENGTH,
            "corpus_cases": OUTLINE_CORPUS_CASES,
            # The rail says whether this account is synced, on every page, so
            # it is read here rather than passed by each route -- which is the
            # comment at the top of app_base.html, and was why it could only
            # ever read one source. See `_last_sync_seen`.
            "sync_seen": _last_sync_seen(),
            "extension_url": EXTENSION_URL,
            "extension_zip": EXTENSION_ZIP_AVAILABLE,
            # Minted here rather than per route for exactly the reason
            # `sync_seen` is: four shells carry the meta tag that the fetch
            # shim reads, nine forms carry the hidden field, and not one of
            # their routes should have to remember to pass it. Calling
            # `_csrf_token()` on every render is also what guarantees a freshly
            # loaded page always has a token that matches the session.
            "csrf_token": _csrf_token()}


# ============================
# Canvas
# ============================
# Brightspace has no student-facing API, which is why it needs a scraping
# extension. Canvas has one, so Canvas needs no extension at all: the student
# issues a token in their own Canvas settings and the server reads through it.

CANVAS_TIMEOUT = int(os.environ.get("CANVAS_TIMEOUT", "25"))
CANVAS_MAX_PAGES = 12
# One request per page body, so this is the ceiling on how long a sync can get.
CANVAS_MAX_PAGE_BODIES = int(os.environ.get("CANVAS_MAX_PAGE_BODIES", "60"))


def _canvas_fernet():
    """Key derived from SECRET_KEY so there is no second secret to manage.

    Rotating SECRET_KEY therefore invalidates stored Canvas tokens and every
    student reconnects. That is the safer failure: a rotated secret should not
    leave old credentials readable.
    """
    from base64 import urlsafe_b64encode
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    secret = (app.config.get("SECRET_KEY") or "").encode("utf-8")
    if not secret:
        raise RuntimeError("SECRET_KEY is required before a Canvas token can be stored.")
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"nexora-canvas-v1",
               info=b"canvas-access-token").derive(secret)
    return Fernet(urlsafe_b64encode(key))


def _canvas_encrypt(token):
    return _canvas_fernet().encrypt(token.encode("utf-8")).decode("ascii")


def _canvas_decrypt(blob):
    return _canvas_fernet().decrypt(blob.encode("ascii")).decode("utf-8")


def _canvas_base_url(raw):
    """Accept whatever a student pastes and reduce it to a scheme and host."""
    value = str(raw or "").strip()
    if not value:
        return ""
    if not re.match(r"(?i)^https?://", value):
        value = "https://" + value
    try:
        parsed = urllib.parse.urlparse(value)
    except ValueError:
        return ""
    host = (parsed.hostname or "").strip().lower()
    if not host or "." not in host or parsed.scheme != "https":
        return ""
    return f"https://{host}"


def _canvas_request(base_url, token, path, params=None):
    url = f"{base_url}/api/v1/{path.lstrip('/')}"
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params, doseq=True)
    request_obj = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    })
    with urllib.request.urlopen(request_obj, timeout=CANVAS_TIMEOUT) as response:
        body = response.read().decode("utf-8", "replace")
        link = response.headers.get("Link", "") or ""
    return json.loads(body) if body.strip() else [], link


def _canvas_next_link(link_header):
    # Canvas paginates with RFC 5988 Link headers; follow rel="next" only.
    for part in (link_header or "").split(","):
        chunk = part.strip()
        if not chunk.startswith("<"):
            continue
        url, _, rest = chunk[1:].partition(">")
        if 'rel="next"' in rest:
            return url
    return ""


def _canvas_list(base_url, token, path, params=None):
    """Every list endpoint, followed to the end of its pages."""
    merged = []
    page_params = dict(params or {})
    page_params.setdefault("per_page", 100)
    url = None
    for _ in range(CANVAS_MAX_PAGES):
        if url is None:
            data, link = _canvas_request(base_url, token, path, page_params)
        else:
            request_obj = urllib.request.Request(url, headers={
                "Authorization": f"Bearer {token}", "Accept": "application/json"})
            with urllib.request.urlopen(request_obj, timeout=CANVAS_TIMEOUT) as response:
                data = json.loads(response.read().decode("utf-8", "replace") or "[]")
                link = response.headers.get("Link", "") or ""
        if isinstance(data, dict):
            data = [data]
        merged.extend(data or [])
        url = _canvas_next_link(link)
        if not url:
            break
    return merged


def _canvas_error_message(exc):
    """Turn a urllib failure into something a student can act on."""
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in (401, 403):
            return ("Canvas rejected that token. Generate a new access token in Canvas "
                    "under Account \u2192 Settings \u2192 New Access Token, and paste it again.")
        if exc.code == 404:
            return "That address does not look like a Canvas site. Check the web address you pasted."
        return f"Canvas returned an error ({exc.code})."
    if isinstance(exc, urllib.error.URLError):
        return "Could not reach that Canvas address. Check the web address and try again."
    return "Could not read from Canvas."


def _canvas_term_label(course):
    term = course.get("term") if isinstance(course.get("term"), dict) else {}
    name = str(term.get("name") or "").strip()
    # Canvas often names the default term "Default Term", which tells a student nothing.
    if name and name.lower() not in {"default term", "term", "the end of time"}:
        return name[:120]
    start = str(course.get("start_at") or term.get("start_at") or "")[:10]
    if len(start) == 10:
        month = int(start[5:7])
        season = "Winter" if month <= 4 else ("Summer" if month <= 8 else "Fall")
        return f"{season} {start[:4]}"
    return ""


def _canvas_due_date(value, zone=None):
    """Canvas sends ISO 8601 with a Z; the app stores plain YYYY-MM-DD.

    Taking `str(value)[:10]` took the UTC date, which is the day AFTER a
    late-evening local deadline -- the same defect the Brightspace paths had.
    Canvas is if anything worse for it: 11:59 PM is its default due time.
    """
    return local_date_iso(value, zone)


def canvas_sync(user, fetch_list=None, base_url=None):
    """Pull the student's Canvas into the same tables Brightspace writes to.

    `fetch_list(path, params)` is how the data arrives. By default it is an HTTP
    call carrying the student's access token. Where a university forbids students
    from issuing tokens, the extension fetches the same paths through the browser
    session and hands them over, and everything below this line is unchanged --
    the interpretation of a Canvas payload exists once, here.
    """
    canvas_zone = _user_zone(user)
    account = CanvasAccount.query.filter_by(user_id=user.id).first()

    if fetch_list is None:
        if not account:
            raise ValueError("No Canvas account is connected.")
        token = _canvas_decrypt(account.token_encrypted)
        base = account.base_url
        fetch_list = lambda path, params=None: _canvas_list(base, token, path, params)
    else:
        base = _canvas_base_url(base_url) or (account.base_url if account else "")
        if not base:
            raise ValueError("Canvas address is missing.")
        token = None

    # syllabus_body is where Canvas keeps the course outline, and it only
    # comes back if you ask for it. Without it a Canvas student had no outline
    # at all unless they found the file and uploaded it by hand -- so grade
    # intelligence, the pass rules and Ask-the-outline were all unavailable on
    # a platform that had been handing us the text the whole time.
    courses = fetch_list("courses", {
        "enrollment_state": "active",
        "include[]": ["term", "course_image", "syllabus_body"],
        "state[]": ["available"],
    })

    course_payload, content_items, task_rows, announcements = [], [], [], []
    grade_rows = []
    pages_read = 0
    seen_courses = 0

    for course in courses:
        if not isinstance(course, dict) or course.get("access_restricted_by_date"):
            continue
        cid = course.get("id")
        if not cid:
            continue
        seen_courses += 1
        raw_code = str(course.get("course_code") or course.get("name") or "OTHER")
        code = _normalize_course_code(raw_code)
        course_payload.append({
            "source_uid": f"canvas:{base}:{cid}",
            "course_code": raw_code,
            "course_name": str(course.get("name") or raw_code),
            "term": _canvas_term_label(course),
            "image_url": str(course.get("image_download_url") or ""),
            "brightspace_url": f"{base}/courses/{cid}",
        })

        # The syllabus, as an outline item. It takes the same road every other
        # outline does -- _import_content stores it, the analyzer reads it --
        # because the whole point of writing both LMSs through one importer is
        # that nothing downstream learns which one a student uses.
        syllabus = _html_to_text(str(course.get("syllabus_body") or "")).strip()
        if len(syllabus) >= 200:        # a one-line "see the PDF" is not an outline
            content_items.append({
                "course": code,
                "title": f"{raw_code} Course Syllabus",
                "content_type": "outline",
                "source_url": f"{base}/courses/{cid}/assignments/syllabus",
                "source_uid": f"canvas:{base}:{cid}:syllabus",
                "content_text": syllabus,
                "module_name": "Syllabus",
                "published_at": str(course.get("created_at") or "")[:80],
            })

        try:
            assignments = fetch_list(f"courses/{cid}/assignments",
                                     {"order_by": "due_at"})
        except Exception:
            assignments = []
        for row in assignments:
            if not isinstance(row, dict):
                continue
            title = str(row.get("name") or "").strip()
            if not title:
                continue
            uid = f"canvas:{base}:{cid}:assignment:{row.get('id')}"
            content_items.append({
                "course": code,
                "title": title,
                "content_type": "assignment",
                "source_url": str(row.get("html_url") or ""),
                "source_uid": uid,
                "content_text": _html_to_text(str(row.get("description") or "")),
                "module_name": "Assignments",
                "published_at": str(row.get("created_at") or "")[:80],
            })
            due = _canvas_due_date(row.get("due_at"), canvas_zone)
            if due:
                task_rows.append({"course": code, "title": title, "due": due,
                                  "uid": uid, "link": row.get("html_url")})

        # Canvas states the weighting outright, so unlike the Brightspace path
        # there is nothing for a model to infer.
        try:
            groups = fetch_list(f"courses/{cid}/assignment_groups",
                                {"include[]": ["assignments", "submission"]})
        except Exception:
            groups = []
        if groups:
            grade_rows.extend(_canvas_grade_rows(
                code, groups, weighted=bool(course.get("apply_assignment_group_weights"))))

        try:
            posts = fetch_list(f"courses/{cid}/discussion_topics",
                             {"only_announcements": "true"})
        except Exception:
            posts = []
        for row in posts[:25]:
            if not isinstance(row, dict):
                continue
            title = str(row.get("title") or "").strip()
            if not title:
                continue
            announcements.append({
                "course": code,
                "title": title,
                "detail": _html_to_text(str(row.get("message") or ""))[:2000],
                "uid": f"canvas:{base}:{cid}:announcement:{row.get('id')}",
            })

        try:
            pages = fetch_list(f"courses/{cid}/modules",
                             {"include[]": ["items"]})
        except Exception:
            pages = []
        for module in pages:
            if not isinstance(module, dict):
                continue
            module_name = str(module.get("name") or "")[:1000]
            for entry in (module.get("items") or [])[:80]:
                if not isinstance(entry, dict):
                    continue
                title = str(entry.get("title") or "").strip()
                kind = str(entry.get("type") or "").lower()
                if not title or kind in {"subheader", "assignment"}:
                    continue

                # A page's text is what every AI feature actually needs, and it
                # is one cheap request. Bounded per course so a big module tree
                # cannot turn one sync into hundreds of calls.
                body = ""
                page_url = str(entry.get("page_url") or "")
                if token and kind == "page" and page_url and pages_read < CANVAS_MAX_PAGE_BODIES:
                    pages_read += 1
                    try:
                        page, _ = _canvas_request(base, token, f"courses/{cid}/pages/{page_url}")
                        if isinstance(page, dict):
                            body = _html_to_text(str(page.get("body") or ""))
                    except Exception:
                        body = ""   # a page we cannot read is still worth listing

                content_items.append({
                    "course": code,
                    "title": title,
                    "content_type": "lecture" if kind in {"page", "file"} else "resource",
                    "source_url": str(entry.get("html_url") or ""),
                    "source_uid": f"canvas:{base}:{cid}:item:{entry.get('id')}",
                    "content_text": body,
                    "module_name": module_name,
                    "published_at": "",
                })

    course_counts = _import_courses(user, course_payload)
    content_counts = _import_content(user, {"items": content_items})
    task_counts = _import_canvas_tasks(user, task_rows)
    update_counts = _import_canvas_announcements(user, announcements)
    grade_counts = _import_canvas_grades(user, grade_rows)

    if account:
        account.last_sync = datetime.utcnow()
        account.last_error = ""
    db.session.commit()

    return {
        "courses": seen_courses,
        "course_counts": course_counts,
        "content": content_counts,
        "tasks": task_counts,
        "announcements": update_counts,
        "grades": grade_counts,
    }


def _canvas_grade_rows(course, groups, weighted):
    """Flatten Canvas assignment groups into `_import_grades`' own row shape.

    Canvas offers two shapes. Either the course weights its groups --
    Assignments 20%, Midterm 30% -- in which case each assignment carries a
    slice of its group's weight proportional to what it is out of. Or it does
    not, and the final mark is total points over total points possible, which
    is the same thing as every point carrying equal weight.

    These are the same fields the Brightspace scrape produces, because they go
    down the same road now: `_import_grades` stores them as `SyncedGrade`,
    maps each one to a component, and `_apply_synced_grades` writes the marks.
    Canvas used to write `GradeEntry` directly, which is why it had no
    conflict panel, no remembered mappings and no posted-mark events -- and
    why its marks double-counted against an outline. `course` and
    `group_weight` ride along for the caller; `_import_grades` ignores what it
    does not recognise.
    """
    rows = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        assignments = [a for a in (group.get("assignments") or []) if isinstance(a, dict)]
        if not assignments:
            continue
        category = str(group.get("name") or "Assignments")[:80]
        group_weight = float(group.get("group_weight") or 0) if weighted else 0.0

        # Only graded work carries weight; a zero-point survey should not dilute it.
        pool = sum(float(a.get("points_possible") or 0) for a in assignments)

        for assignment in assignments:
            points = float(assignment.get("points_possible") or 0)
            submission = assignment.get("submission")
            score = None
            posted = None
            if isinstance(submission, dict):
                if submission.get("score") is not None:
                    try:
                        score = float(submission["score"])
                    except (TypeError, ValueError):
                        score = None
                # Canvas states this, unlike Brightspace, whose ReleasedDate
                # was empty on all 482 values measured.
                posted = _lms_instant(submission.get("posted_at")
                                      or submission.get("graded_at"))

            if weighted and pool > 0:
                weight = group_weight * (points / pool)
            elif weighted:
                weight = 0.0
            else:
                weight = points   # unweighted courses are just points out of points

            rows.append({
                "course": course,
                "item_uid": f"canvas:{assignment.get('id')}",
                "name": str(assignment.get("name") or "Assessment")[:255],
                "category_name": category,
                "grade_type": "Numeric",
                "points": score,
                "max_points": points or 100.0,
                "course_weight": round(weight, 4),
                "posted_at": posted,
                # What the group is worth as a whole, so a course with no
                # outline can still be given a scheme. Not the item's weight.
                "group_weight": round(group_weight, 4) if weighted else round(pool, 4),
            })
    return rows


def _canvas_seed_components(user_id, course, rows):
    """Give a course with no scheme of its own one built from Canvas's groups.

    This is the half of the rewire that is NOT just "do what Brightspace
    does". `_apply_synced_grades` writes a mark onto a component that already
    exists, and a student who has never had an outline read has none -- so
    sending Canvas down that road unchanged would have left their sheet empty,
    which is a worse bug than the one being fixed.

    Canvas can answer this where Brightspace cannot: it states its weighting
    outright, and `_grade_weights_are_consistent` exists precisely because
    D2L's does not add up on twenty courses in twenty-eight. So the GROUP
    becomes the component -- "Assignments 20%", not A1 5% and A2 15% -- and
    the marks aggregate into it through the ordinary category tier, since
    `_map_grade_item` already matches `category_name` against a component
    name.

    One component per group is also arithmetically identical to the row per
    assignment this replaces, in both the weighted and the unweighted shape:
    points over points inside the group, times the group's weight, is the same
    number as each assignment carrying its own slice. Verified before it was
    written, because changing what a grade adds up to is not something to
    discover later.

    **An outline is a scheme; a row the student typed is not.** The first cut
    of this skipped seeding whenever the course had ANY component, and one
    hand-typed "Participation" row was then enough to leave every Canvas mark
    unmapped and the sheet empty -- found by asking what the existing
    typed-mark test actually asserted, which was only that the typed row
    survived.

    So an outline with components stops it dead: that scheme is authoritative,
    and adding a group it does not mention would inflate the weights all over
    again, which is the bug this function exists beside. Without one, Canvas
    seeds the groups that are not already on the sheet, and leaves the
    student's own rows exactly as they are. An unmatched group on a course
    that HAS an outline is not lost either -- it sits in the conflict panel
    as unmapped, which is the whole point of Canvas now having one.
    """
    profile = CourseOutlineProfile.query.filter_by(
        user_id=user_id, course_full=course).first()
    try:
        analysis = json.loads(profile.grading_json or "{}") if profile else {}
    except Exception:                                            # noqa: BLE001
        analysis = {}
    if analysis.get("input_components") or analysis.get("components"):
        return 0
    catalogue, _analysis = _component_catalogue(user_id, course)
    seen = {_grade_key(c["name"]) for c in catalogue}
    seen.discard("")
    added = 0
    for row in rows:
        name = str(row.get("category_name") or "").strip()
        if not name or _grade_key(name) in seen:
            continue
        seen.add(_grade_key(name))
        added += 1
        db.session.add(GradeEntry(
            id=uuid4().hex, user_id=user_id, course_full=course,
            name=name[:255], weight=float(row.get("group_weight") or 0),
            score=None, max_score=100.0, category="assessment",
            # Deliberately NOT 'canvas': the component is a scheme, not a
            # mark, and `_apply_synced_grades` must stay free to write the
            # mark onto it. Ownership of the SCORE is decided there.
            source=""))
    if added:
        db.session.commit()
    return added


def _canvas_clear_legacy_rows(user_id, course, rows):
    """Remove the per-assignment rows the OLD Canvas importer wrote.

    Before the rewire Canvas created one `GradeEntry` per assignment, keyed on
    `lms_uid`. Those rows carry weight, so left in place beside the components
    the marks now land on they would keep double-counting -- the very bug this
    change exists to fix, surviving the fix for everyone who had already
    synced.

    Only rows Nexora itself wrote are touched, and the `lms_uid` must be one
    of the assignment ids in the payload being imported right now. A row the
    student has claimed reads `manual` and is left alone, which is the
    `sync_state='dismissed'` rule -- a decision they made is not undone by a
    later sync. This is undoing our own edit, the
    `_d2l_repair_assignment_href` reasoning.

    **The legacy key lived in `notes`**, and that row has to be found too.
    Before Phase B the Canvas importer wrote the join key into `notes`, a
    255-character field the student reads and edits on their own grade sheet.
    Phase B moved it to `lms_uid` and migrated it on contact; this rewrite
    briefly dropped that, and a row keyed only in `notes` would then have been
    invisible here -- so it would have kept its weight beside the component
    the mark now lands on and gone on double-counting, which is the one thing
    this function exists to stop. It would also have gone on showing
    "canvas:5512" where a sentence belongs, for ever.

    `notes` holding one of OUR uids is itself the provenance record: nothing
    but Nexora's own Canvas importer ever wrote that string. So a blank
    `source` beside it is the "old enough that nobody recorded it" case rather
    than the "typed" one, and the row is ours to remove. `manual` is still
    excluded, because that is the student having insisted.
    """
    uids = {str(r.get("item_uid") or "") for r in rows}
    uids.discard("")
    if not uids:
        return 0
    stale = []
    for row in GradeEntry.query.filter_by(user_id=user_id, course_full=course).all():
        if row.source == "canvas" and str(row.lms_uid or "") in uids:
            stale.append(row)
        elif row.source in ("", "canvas") and str(row.notes or "").strip() in uids:
            stale.append(row)
    for row in stale:
        db.session.delete(row)
    if stale:
        db.session.commit()
    return len(stale)


def _import_canvas_grades(user, rows):
    """Canvas marks, down the same road Brightspace marks take.

    One `_import_grades` call per course, because that function is the thing
    that knows about mapping, conflicts, remembered choices and the
    posted-mark event, and a second copy of all of it for the other LMS is how
    two sibling paths come to disagree about the same payload. `origin` was
    already a parameter; it only ever had one caller.
    """
    counts = {"added": 0, "updated": 0, "unchanged": 0, "items": 0,
              "applied": 0, "conflicts": 0, "unmapped": 0, "announced": 0,
              "seeded": 0, "legacy_cleared": 0}
    by_course = {}
    for row in rows[:_SYNCED_GRADE_MAX]:
        by_course.setdefault(row.get("course") or "OTHER", []).append(row)
    for course, course_rows in by_course.items():
        # Order matters. The legacy rows are cleared BEFORE the catalogue is
        # read, or a course whose only components are the old per-assignment
        # rows would look like it already had a scheme and never be seeded.
        counts["legacy_cleared"] += _canvas_clear_legacy_rows(user.id, course, course_rows)
        counts["seeded"] += _canvas_seed_components(user.id, course, course_rows)
        for key, value in _import_grades(user, course, "canvas", course_rows).items():
            counts[key] = counts.get(key, 0) + value
    return counts


def _import_canvas_tasks(user, rows):
    """Assignments with a due date become the same Tasks the ICS feed creates,
    so deadlines, the calendar and the dashboard need no Canvas-specific path."""
    counts = {"added": 0, "updated": 0, "unchanged": 0}
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for row in rows[:600]:
        course = row["course"]
        base_name = base_title(row["title"])
        group_id = make_group_id(course, base_name)
        existing = Task.query.filter_by(user_id=user.id, source_uid=row["uid"]).first()
        if existing and existing.sync_state == "dismissed":
            # Deleted on purpose; a refresh must not bring it back.
            counts["unchanged"] += 1
            continue
        if existing:
            if existing.due_raw == row["due"] and existing.title == row["title"]:
                counts["unchanged"] += 1
                continue
            existing.title = row["title"]
            existing.base_title = base_name
            existing.due_raw = row["due"]
            existing.group_id = group_id
            existing.source_link = _lms_link(row.get("link"))
            counts["updated"] += 1
            continue
        db.session.add(Task(
            id=uuid4().hex, user_id=user.id, group_id=group_id,
            title=row["title"], base_title=base_name, course_full=course,
            course_prefix=course_prefix(course) if course != "OTHER" else "OTHER",
            due_raw=row["due"], kind="due", is_deadline=True, source="canvas",
            source_link=_lms_link(row.get("link")),
            created_at=stamp, source_uid=row["uid"], sync_state="active",
        ))
        counts["added"] += 1
    db.session.commit()
    return counts


def _import_canvas_announcements(user, rows):
    counts = {"added": 0, "unchanged": 0}
    for row in rows[:200]:
        if AcademicUpdate.query.filter_by(user_id=user.id, related_uid=row["uid"]).first():
            counts["unchanged"] += 1
            continue
        db.session.add(AcademicUpdate(
            id=uuid4().hex, user_id=user.id, course_full=row["course"],
            update_type="announcement", title=row["title"][:500],
            detail=row["detail"], related_uid=row["uid"],
        ))
        counts["added"] += 1
    db.session.commit()
    return counts


ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "bassemtamer2016@gmail.com").strip().lower()


def _config_report():
    """What is configured, what is not, and what each gap actually costs.

    Ordered worst first. "critical" means students are getting a degraded
    product right now; "warning" means the operator is flying blind.
    """
    findings = []

    def add(level, title, detail, effect):
        findings.append({"level": level, "title": title, "detail": detail, "effect": effect})

    # "warning", not a new "info" level: the template styles critical/warning/ok
    # and the sort order knows those three, so an invented level renders a
    # colourless dot and sorts last -- which is where something you must not
    # forget on launch day should never be.
    # A rollback switch nobody can confirm is set is a switch you do not know
    # you have. GRADE_RULES decides which engine answers "are you passing",
    # it is the thing to reach for when live data surprises us, and until now
    # the only way to tell which way it was set was to read a grade and infer
    # it. Both states are reported, because "the new engine is live" is at
    # least as important to be sure of as "the old one is".
    if GRADE_RULES_LEGACY:
        add("warning", "The grade engine is rolled back to the old rules",
            "GRADE_RULES=legacy, so every rule in the 2026-12 engine is off.",
            "Students are being shown the PREVIOUS behaviour: a placeholder zero "
            "counts as a real mark, a requirement with no data reads as satisfied, "
            "and a drop-lowest rule fires before every instance is marked. Each of "
            "those is a measured defect, so this is a position to leave "
            "deliberately and not one to forget. Unset the variable to go back.")
    else:
        add("ok", "The grade engine is on the current rules",
            "GRADE_RULES is unset.",
            "Placeholder zeroes read as pending, a requirement with no data is "
            "'not yet known' rather than passed or failed, and parts of one "
            "assessment are not added twice. Set GRADE_RULES=legacy on Render to "
            "roll all of it back without a deploy.")

    if not BILLING_ENABLED:
        add("warning", "Nexora is free for everyone",
            "BILLING_ENABLED is off, so _entitlement reports every account active.",
            "Right for an unlaunched product, and the one setting that will be easy to "
            "forget on launch day: until it is set to 1, nobody is ever asked to pay and "
            "no expiry is enforced. Trials and referrals are still being recorded, so "
            "turning it on resumes from the dates already stored.")

    gemini = (os.environ.get("GEMINI_API_KEY", "").strip()
              or os.environ.get("GOOGLE_API_KEY", "").strip())
    if not gemini:
        add("critical", "Gemini is not configured",
            "GEMINI_API_KEY is not set.",
            "Outline analysis, summaries, flashcards, quizzes and the course tutor all fall "
            "back to the deterministic parser. Students get noticeably worse results and "
            "nothing tells them why.")
    else:
        add("ok", "Gemini is configured", f"Key ending {gemini[-4:]}.",
            "AI features use the model. Watch quota: a free-tier key returns 429 for "
            "Pro-tier models and every call lands on flash.")

    if not email_is_configured():
        add("critical", "Email is not configured",
            "SMTP_HOST and SMTP_FROM are not both set.",
            "Password reset cannot send. A student who forgets their password is locked "
            "out permanently, which is a refund and a lost customer once this is paid for.")
    else:
        add("ok", "Email is configured", f"Sending through {SMTP_HOST}.",
            "Password reset works.")

    # Both halves are needed and either one missing means total silence: SMTP
    # sends the reminder, the token is what lets a cron ask for it to be sent.
    # Reported separately from email because the failure a student feels is
    # different -- they asked to be notified at a time and were not.
    if not REMINDER_DISPATCH_TOKEN:
        add("warning", "Reminders cannot fire",
            "REMINDER_DISPATCH_TOKEN is not set, so /api/reminders/dispatch is a 404.",
            "A student can still create a reminder and still see it on their calendar, "
            "and the add sheet tells them it will not notify -- but nothing will send "
            "it. Nexora has no scheduler of its own; an external cron has to call that "
            "route.")
    elif not email_is_configured():
        add("warning", "Reminders cannot be delivered",
            "The dispatch token is set but SMTP is not.",
            "The dispatcher runs and sends nothing. Its `blocked` count says how many "
            "reminders came due with no way to deliver them.")
    else:
        add("ok", "Reminders can fire",
            "Dispatch token set and SMTP configured.",
            "Whether they ACTUALLY fire depends on the external cron still calling "
            "/api/reminders/dispatch -- nothing here can detect that it stopped.")

    if not os.environ.get("SENTRY_DSN", "").strip():
        add("warning", "Error reporting is off",
            "SENTRY_DSN is not set.",
            "A crash in production is only discovered when a student bothers to report it.")
    else:
        add("ok", "Error reporting is on", "Sentry is receiving events.",
            "Crashes surface without waiting for a report. PII is deliberately not sent.")

    limiter_store = (os.environ.get("RATE_LIMIT_STORAGE_URI", "").strip()
                     or os.environ.get("REDIS_URL", "").strip())
    if not limiter_store:
        add("warning", "Rate limits are per worker",
            "Neither RATE_LIMIT_STORAGE_URI nor REDIS_URL is set.",
            "Limits are held in each worker's memory, so a limit of N is really N per "
            "worker. Enough to bound abuse, not enough to be exact.")
    else:
        add("ok", "Rate limits are shared", "Backed by the configured store.",
            "Limits are exact across workers.")

    if IS_PRODUCTION:
        add("ok", "Running in production mode", "DATABASE_URL is set.",
            "Secure cookies are on and SECRET_KEY is required.")
    else:
        add("warning", "Running in development mode",
            "DATABASE_URL is not set, so this is the SQLite fallback.",
            "Fine locally. On a real deployment it would mean data lives on a disk that "
            "does not survive a restart.")

    if not SUPPORT_EMAIL:
        add("warning", "No contact address",
            "SUPPORT_EMAIL is not set.",
            "The privacy and help pages fall back to the feedback form, which is behind a "
            "login, so a locked-out student has no way to reach anyone.")

    try:
        _canvas_fernet()
        add("ok", "Canvas tokens can be encrypted", "Key derives from SECRET_KEY.",
            "Rotating SECRET_KEY invalidates stored Canvas tokens and everyone reconnects.")
    except Exception as exc:
        add("critical", "Canvas tokens cannot be encrypted", str(exc),
            "Connecting Canvas will fail outright.")

    order = {"critical": 0, "warning": 1, "ok": 2}
    findings.sort(key=lambda f: order.get(f["level"], 3))
    return findings


def _log_config_at_startup():
    """Say it once, loudly, in the logs where a deploy can be seen going wrong."""
    for finding in _config_report():
        if finding["level"] == "critical":
            app.logger.error("CONFIG: %s - %s %s", finding["title"], finding["detail"], finding["effect"])
        elif finding["level"] == "warning":
            app.logger.warning("CONFIG: %s - %s", finding["title"], finding["detail"])


@app.route("/admin/health")
@login_required
def admin_health():
    """Operator's view of what is and is not configured.

    Same gate as the feedback inbox. It says nothing a student could use, but it
    does name which keys are missing, so it stays behind the admin check.
    """
    if (current_user.email or "").lower() != ADMIN_EMAIL:
        return redirect(url_for("home"))
    findings = _config_report()
    return render_template(
        "admin_health.html",
        findings=findings,
        critical=sum(1 for f in findings if f["level"] == "critical"),
        warnings=sum(1 for f in findings if f["level"] == "warning"),
    )


def _canvas_reference(row):
    """The Canvas coordinates for a content row, if it came from Canvas."""
    if not str(row.source_uid or "").startswith("canvas:"):
        return None
    try:
        parts = str(row.source_uid).split(":")
        # canvas:https://host:<course_id>:item:<id>  -- rebuilt rather than stored,
        # so rows imported before this existed still resolve.
        course_id = parts[-3]
        return {"course_id": course_id}
    except Exception:
        return None


def _canvas_fill_content(user, row):
    """Fetch a Canvas item's text on demand and save it.

    Brightspace has to route this through the extension because only the
    student's browser holds that session. Canvas does not -- the server has a
    token, so it reads the page directly and the student never learns that a
    round trip existed.

    Returns True when the row now has usable text.
    """
    account = CanvasAccount.query.filter_by(user_id=user.id).first()
    reference = _canvas_reference(row)
    if not account or not reference:
        return False

    try:
        token = _canvas_decrypt(account.token_encrypted)
    except Exception:
        return False

    base = account.base_url
    course_id = reference["course_id"]
    text = ""

    # Canvas puts the page's own slug at the end of the URL it gave us, which is
    # exact. Deriving one from the title would be a guess that silently misses
    # every page whose title was edited after it was created.
    match = re.search(r"/pages/([^/?#]+)", str(row.source_url or ""))
    if match:
        try:
            page, _ = _canvas_request(base, token, f"courses/{course_id}/pages/{match.group(1)}")
            if isinstance(page, dict) and page.get("body"):
                text = _html_to_text(str(page["body"]))
        except Exception:
            text = ""

    if len(text.strip()) < 120:
        return False

    row.content_text = text
    row.content_hash = _content_payload_hash({
        "title": row.title, "content_type": row.content_type, "source_url": row.source_url or "",
        "content_text": text, "module_name": row.module_name or "",
        "published_at": row.published_at or "",
    })
    row.updated_at = datetime.utcnow()
    db.session.commit()
    return True


@app.route("/connect-canvas")
@login_required
def connect_canvas():
    account = CanvasAccount.query.filter_by(user_id=current_user.id).first()
    return render_template("connect_canvas.html", account=account)


@app.route("/api/canvas/connect", methods=["POST"])
@limiter.limit("12 per hour")
@login_required
def canvas_connect():
    data = request.get_json(silent=True) or {}
    base = _canvas_base_url(data.get("base_url"))
    token = str(data.get("token") or "").strip()
    if not base:
        return jsonify({"error": "Enter your Canvas web address, for example canvas.yourschool.edu."}), 400
    if len(token) < 20:
        return jsonify({"error": "That does not look like a Canvas access token."}), 400

    # Prove the token works before storing it, and learn who it belongs to.
    try:
        profile, _ = _canvas_request(base, token, "users/self/profile")
    except Exception as exc:
        return jsonify({"error": _canvas_error_message(exc)}), 400
    if not isinstance(profile, dict) or not profile.get("id"):
        return jsonify({"error": "Canvas did not recognise that token."}), 400

    # Canvas states the student's own timezone, so there is no reason to wait
    # for a page view before dating their deadlines correctly.
    _adopt_reported_timezone(current_user, profile.get("time_zone"))

    account = CanvasAccount.query.filter_by(user_id=current_user.id).first()
    if not account:
        account = CanvasAccount(id=uuid4().hex, user_id=current_user.id)
        db.session.add(account)
    account.base_url = base
    account.token_encrypted = _canvas_encrypt(token)
    account.canvas_name = str(profile.get("name") or "")[:255]
    account.last_error = ""
    db.session.commit()
    return jsonify({"ok": True, "name": account.canvas_name, "base_url": base})


@app.route("/api/canvas/sync", methods=["POST"])
@limiter.limit("30 per hour")
@login_required
@requires_active
def canvas_sync_now():
    account = CanvasAccount.query.filter_by(user_id=current_user.id).first()
    if not account:
        return jsonify({"error": "Connect Canvas first."}), 400
    try:
        summary = canvas_sync(current_user)
    except Exception as exc:
        app.logger.exception("Canvas sync failed")
        message = _canvas_error_message(exc)
        account.last_error = message
        db.session.commit()
        return jsonify({"error": message}), 502
    return jsonify({"ok": True, **summary})


CANVAS_STALE_AFTER = timedelta(hours=int(os.environ.get("CANVAS_STALE_HOURS", "6")))


@app.route("/api/canvas/status", methods=["GET"])
@login_required
def canvas_status():
    """Cheap enough to call on every page load; it only reads one row."""
    account = CanvasAccount.query.filter_by(user_id=current_user.id).first()
    if not account:
        return jsonify({"connected": False})
    stale = account.last_sync is None or (datetime.utcnow() - account.last_sync) > CANVAS_STALE_AFTER
    return jsonify({
        "connected": True,
        "stale": stale,
        "last_sync": account.last_sync.isoformat() if account.last_sync else None,
    })


@app.route("/api/canvas/auto-sync", methods=["POST"])
@limiter.limit("12 per hour")
@login_required
def canvas_auto_sync():
    """The background refresh. Refuses when the data is still fresh, so a
    student opening ten pages does not cause ten syncs."""
    account = CanvasAccount.query.filter_by(user_id=current_user.id).first()
    if not account:
        return jsonify({"skipped": "not-connected"})
    if account.last_sync and (datetime.utcnow() - account.last_sync) <= CANVAS_STALE_AFTER:
        return jsonify({"skipped": "fresh"})
    try:
        summary = canvas_sync(current_user)
    except Exception as exc:
        # An automatic refresh failing must not put an error in front of someone
        # who never asked for it; record it for the Canvas page to show.
        app.logger.warning("Canvas auto-sync failed: %s", exc)
        account.last_error = _canvas_error_message(exc)
        db.session.commit()
        return jsonify({"skipped": "failed"})
    return jsonify({"ok": True, **summary})


@app.route("/api/canvas/ingest", methods=["POST"])
@csrf_exempt   # bearer token, no cookie
def canvas_ingest():
    """Take Canvas payloads the extension fetched through the browser session.

    Authenticated with the extension key, like the Brightspace sync routes,
    because this arrives from the extension rather than from a logged-in page.
    The extension is transport only: it fetched these paths and is handing over
    what came back. Nothing here trusts it to have interpreted anything.
    """
    user = _extension_user_from_request()
    if not user:
        return jsonify({"error": "Invalid or missing extension token."}), 401
    access = _entitlement(user)
    if not access["active"]:
        # This is the read-only state, seen from the extension's side: what is
        # already imported stays, and nothing new arrives.
        return jsonify({"error": access["message"], "subscription_required": True}), 402

    payload = request.get_json(silent=True) or {}
    pages = payload.get("pages")
    if not isinstance(pages, dict):
        return jsonify({"error": "pages must be an object of path -> list."}), 400

    base = _canvas_base_url(payload.get("base_url"))
    if not base:
        return jsonify({"error": "A Canvas web address is required."}), 400

    # Paths are keys into what the browser already fetched; params are ignored
    # because the extension asked for them when it made the request.
    def from_payload(path, params=None):
        rows = pages.get(path)
        return rows if isinstance(rows, list) else []

    try:
        summary = canvas_sync(user, fetch_list=from_payload, base_url=base)
    except Exception as exc:
        app.logger.exception("Canvas ingest failed")
        return jsonify({"error": str(exc)}), 500
    return jsonify({"ok": True, **summary})


@app.route("/api/canvas/disconnect", methods=["POST"])
@login_required
def canvas_disconnect():
    """Forget the token. Imported coursework stays; only the connection goes."""
    CanvasAccount.query.filter_by(user_id=current_user.id).delete()
    db.session.commit()
    return jsonify({"ok": True})


@app.route("/support")
def support():
    """Public for the same reason /privacy is: the person who needs it most is
    the one who cannot get the extension to connect, so it cannot sit behind a
    login. Linked as the support URL on the Chrome Web Store listing."""
    return render_template("support.html")


@app.route("/privacy")
def privacy():
    """Public, and deliberately not behind login: the Chrome Web Store listing
    has to link to it, and a reviewer reads it without an account."""
    # Moved with the content, not with the calendar. The August text predated
    # grade sync, the `notifications` permission and the install-time host
    # permission, so it described a product that had not existed for months --
    # a policy whose own date is wrong about itself.
    return render_template("privacy.html", updated="3 December 2026")


def _public_budget_left():
    row = PublicUsage.query.get(date.today().isoformat())
    return PUBLIC_ANALYSES_PER_DAY - (row.count if row else 0)


def _spend_public_budget():
    today = date.today().isoformat()
    row = PublicUsage.query.get(today)
    if not row:
        row = PublicUsage(day=today, count=0)
        db.session.add(row)
    row.count = (row.count or 0) + 1
    db.session.commit()


@app.route("/what-do-i-need")
def public_analyzer():
    """The shop window: read a real course outline, no account.

    This is the only honest way to sell a grading engine. A student who has
    never heard of Nexora will not create an account to find out whether it
    reads their outline correctly -- but they will paste one in. Nothing is
    stored, and the result is theirs to keep only if they sign up.
    """
    return render_template("public_analyzer.html",
                           trial_days=TRIAL_DAYS,
                           budget_left=max(0, _public_budget_left()))


@app.route("/api/public/analyze-outline", methods=["POST"])
# Unauthenticated, writes nothing to any account, and it is the shop window: a
# stranger with the tab open since yesterday has to get an analysis rather than
# "reload the page". Bounded by PUBLIC_ANALYSES_PER_IP and by the daily count
# in the database, which is what protects the bill here. A CSRF token would
# protect nothing, because there is no session worth forging.
@csrf_exempt
@limiter.limit(PUBLIC_ANALYSES_PER_IP)
def public_analyze_outline():
    """One Gemini call, no account, nothing written down.

    Deliberately the single-call analyzer rather than the three-stage pipeline:
    a third of the cost, several times faster, and this is a demonstration
    rather than the policy someone will rely on all term. The saved version a
    signed-in student gets is the careful one.
    """
    if _public_budget_left() <= 0:
        message = ("Nexora has read its limit of outlines for today. "
                   + ("An account gets its own allowance instead of sharing this one."
                      if PUBLIC_CAP_MENTIONS_SIGNUP else "Try again tomorrow."))
        return jsonify({"error": message, "capped": True,
                        "signup": PUBLIC_CAP_MENTIONS_SIGNUP}), 429

    text = ""
    uploads = [u for u in (request.files.getlist("files") or []) if u and u.filename]
    if uploads:
        if len(uploads) > 3:
            return jsonify({"error": "Upload at most 3 pages here. An account takes 8."}), 400
        try:
            parts = []
            for upload in uploads:
                name, extracted, _hash, _size = _extract_uploaded_course_file(upload)
                extracted = _sanitize_extracted_text(extracted)
                if not extracted:
                    raise ValueError(f"Nexora could not read any text from {name}.")
                parts.append(extracted)
            text = "\n\n".join(parts)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 422
        except Exception:
            app.logger.exception("Public outline extraction failed")
            return jsonify({"error": "Nexora could not read that file. Try a PDF, or paste the text."}), 422
    else:
        text = _sanitize_extracted_text(str((request.get_json(silent=True) or {}).get("text") or ""))

    if len(text.strip()) < 60:
        return jsonify({"error": "Paste the grading section of your outline, or upload the file."}), 400

    try:
        parsed = _gemini_json(
            "You extract university grading schemes as strict JSON. Output only JSON.",
            _outline_analysis_prompt(text, "this course"),
            max_tokens=3500)
    except Exception as exc:
        app.logger.warning("Public outline analysis failed: %s", exc)
        if _looks_like_quota_error(exc):
            return jsonify({"error": "Nexora's AI is at its limit right now. Try again in a little while.",
                            "capped": True}), 503
        return jsonify({"error": "Nexora could not read that outline. Try pasting just the grading table."}), 503

    _spend_public_budget()
    parsed = _normalize_advanced_grading_model(parsed if isinstance(parsed, dict) else {})
    # Same guard as the two signed-in paths. This one is the shop window, so a
    # fabricated scheme here is also the first thing a stranger ever sees
    # Nexora do.
    if _scheme_is_uncorroborated(parsed, text):
        return jsonify({"error": "This outline does not say what each assessment is worth -- "
                                 "it says the weighting will be announced separately. Nexora "
                                 "will not guess weights nobody wrote."}), 422
    parsed = _verify_contacts(parsed, text)
    parsed = _gate_conditional_transfers(parsed, text)

    components = []
    total = 0.0
    for comp in (parsed.get("components") or []):
        if not isinstance(comp, dict):
            continue
        try:
            weight = float(comp.get("weight") or 0)
        except (TypeError, ValueError):
            continue
        if weight <= 0 or weight > 100:
            continue
        components.append({"name": str(comp.get("name") or "Assessment")[:120],
                           "weight": round(weight, 2),
                           # The page separates bonus weight from the base, and
                           # the name alone is not always enough to spot one.
                           "category": str(comp.get("category") or "")[:50],
                           "notes": str(comp.get("notes") or "")[:200]})
        total += weight
    if not components:
        return jsonify({"error": "Nexora could not find a grading breakdown in that. "
                                 "Paste the section with the percentages in it."}), 422

    return jsonify({
        "ok": True,
        "components": components,
        "total_weight": round(total, 2),
        "pass_mark": parsed.get("pass_mark"),
        "rules": [str(r)[:300] for r in (parsed.get("rules") or [])][:6],
        "options": [str(o.get("option_name") or "") for o in (parsed.get("grading_options") or [])
                    if isinstance(o, dict)][:4],
        "ambiguities": [str(a)[:300] for a in (parsed.get("ambiguities") or [])][:3],
        "notice": "Read by AI, and not guaranteed correct. Check it against your outline "
                  "before relying on it.",
        "budget_left": max(0, _public_budget_left()),
    })


@app.route("/api/timezone", methods=["POST"])
@login_required
def save_timezone():
    """The browser reports its own IANA zone, once, and that is what is stored.

    Every deadline is dated in this zone. Guessing it from an IP or assuming the
    server's would silently date a student's work wrongly, which is the one
    mistake that makes them miss it -- so an unrecognised name is refused and
    the app stays on UTC rather than storing something it cannot honour.
    """
    name = _valid_timezone((request.get_json(silent=True) or {}).get("timezone"))
    if not name:
        return jsonify({"ok": False, "error": "Unrecognised timezone."}), 400
    if (current_user.timezone or "") == name:
        return jsonify({"ok": True, "timezone": name, "recomputed": 0})
    current_user.timezone = name
    db.session.commit()
    # Fix what is already stored rather than waiting for the next sync. No
    # network: every deadline keeps the instant it came with.
    recomputed = _recompute_task_dates(current_user)
    if recomputed:
        app.logger.info("Timezone set to %s; re-dated %d deadlines", name, recomputed)
    return jsonify({"ok": True, "timezone": name, "recomputed": recomputed})


@app.route("/terms")
def terms():
    """Public, like /privacy: Stripe and the app stores both link to it, and
    someone deciding whether to pay reads it before they have an account."""
    return render_template("terms.html", updated="4 September 2026")


@app.route("/healthz")
@limiter.exempt
def healthz():
    """Cheap liveness probe: confirms the process is up and the database answers.

    It also reports which commit is running. Every deploy so far has been
    confirmed by guessing at some string that happened to change on a public
    page, which fails entirely when a release only touches pages behind a
    login -- as the one fixing the dashboard course cap did.
    """
    try:
        db.session.execute(text("SELECT 1"))
        return jsonify({"status": "ok", "database": "ok", "build": BUILD_REVISION})
    except Exception as exc:
        app.logger.exception("Health check failed: %s", exc)
        return jsonify({"status": "degraded", "database": "unreachable"}), 503



# ============================
# OUTLOOK FEASIBILITY TEST
# ============================
# Built to answer ONE question before any of Phase 4 is designed: can a
# Carleton student grant Nexora read access to their own mail, or does the
# tenant answer "Need admin approval"? Nothing here is a feature. It reads
# five subject lines and throws them away.
#
# Three rules it keeps, and the reasons are not decoration:
#
# - NO TOKEN IS STORED ANYWHERE, not even in the session. Flask's session is a
#   signed COOKIE and browsers drop one over ~4 KB; a Graph access token is
#   1-2 KB and a refresh token more, so stashing them there would silently
#   break the session rather than fail loudly. The callback exchanges the
#   code, calls Graph, renders, and lets the token fall out of scope. That is
#   stricter than "session only" and avoids the bug entirely.
# - NO EMAIL CONTENT TOUCHES THE DATABASE. Subjects and senders are rendered
#   into one response and never written.
# - The client id and secret come from the environment and are never rendered,
#   logged, or included in an error message.
OUTLOOK_TEST_ENABLED = os.environ.get("OUTLOOK_TEST_ENABLED", "0").strip().lower() in {"1", "true", "yes", "on"}
MS_CLIENT_ID = os.environ.get("MS_CLIENT_ID", "").strip()
MS_CLIENT_SECRET = os.environ.get("MS_CLIENT_SECRET", "").strip()
# "Accounts in any organizational directory" is /organizations. /common would
# also admit personal Microsoft accounts, which is not what a university is.
MS_AUTHORITY = os.environ.get(
    "MS_AUTHORITY", "https://login.microsoftonline.com/organizations").strip()
MS_REDIRECT_URI = os.environ.get("MS_REDIRECT_URI", "").strip()
# RESOURCE scopes only. MSAL *rejects* offline_access, openid and profile as
# reserved -- `ValueError: You cannot use any scope value that is reserved` --
# and adds all three itself. Verified before this was written, because passing
# them raises before any network call and reads as the sign-in being broken.
MS_SCOPES = ["User.Read", "Mail.Read"]

try:                                    # pragma: no cover - import shape
    import msal
except Exception:                       # pragma: no cover
    # Same posture as Pillow/pytesseract in requirements.txt: a missing wheel
    # degrades this one route instead of taking every worker down at import.
    msal = None


def _outlook_test_admin_only():
    """404 unless the flag is on, then admin-only. First line of every route.

    Deliberately NOT @login_required. That decorator wraps the view and
    redirects an anonymous caller to /login?next=/outlook-test before the body
    runs -- so with the flag off the route still answered 302 while a
    nonexistent path answered 404, which is precisely the disclosure the flag
    exists to prevent. Measured against production before this was changed.

    Returns a response to return, or None to carry on.

    With the flag off the route does not exist -- not for the admin, not for
    anyone. A throwaway probe that answers 200 with a configuration checklist
    is still telling an unauthenticated prodder that Nexora has a mail
    integration behind a flag, and the checklist lives in
    OUTLOOK_FEASIBILITY_V1.md where it is more use anyway. The flag is the
    switch; off means gone.
    """
    if not OUTLOOK_TEST_ENABLED:
        abort(404)
    if not getattr(current_user, "is_authenticated", False):
        return redirect(url_for("login"))
    if (current_user.email or "").lower() != ADMIN_EMAIL:
        return redirect(url_for("home"))
    return None


def _outlook_test_unavailable():
    """Why this test cannot run even with the flag on, or "" when it can."""
    if msal is None:
        return "The msal package is not installed in this environment."
    missing = [name for name, value in (("MS_CLIENT_ID", MS_CLIENT_ID),
                                        ("MS_CLIENT_SECRET", MS_CLIENT_SECRET),
                                        ("MS_REDIRECT_URI", MS_REDIRECT_URI))
               if not value]
    if missing:
        return "Not configured: " + ", ".join(missing) + " must be set in the environment."
    return ""


def _ms_client():
    return msal.ConfidentialClientApplication(
        MS_CLIENT_ID, client_credential=MS_CLIENT_SECRET, authority=MS_AUTHORITY)


def _aadsts_code(*texts):
    """The AADSTS id out of whatever Microsoft said.

    It is the only part of the message that is stable enough to look up, and
    AADSTS65001 / AADSTS90094 are the two that decide whether Phase 4 is
    possible at all.
    """
    # Not a fixed width: AADSTS7000215 is seven digits and a {5,6} bound
    # matched the first six, reporting a code that does not exist.
    match = re.search(r"AADSTS\d+", " ".join(str(t or "") for t in texts))
    return match.group(0) if match else ""


def _graph_get(path, token):
    """GET one Graph endpoint. Returns (data, error_text)."""
    request_obj = urllib.request.Request(
        "https://graph.microsoft.com/v1.0" + path,
        headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request_obj, timeout=25) as response:
            return json.loads(response.read().decode("utf-8")), ""
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:
            body = ""
        # Verbatim. A paraphrased permission error is the one thing that would
        # make this test worthless.
        return None, "Graph %s %s: %s" % (exc.code, exc.reason, body[:1500])
    except Exception as exc:
        return None, "Graph request failed: %s" % exc


def _outlook_page(**kwargs):
    return render_template("outlook_test.html", user=current_user,
                           redirect_uri=MS_REDIRECT_URI, **kwargs)


@app.get("/outlook-test")
def outlook_test():
    denied = _outlook_test_admin_only()
    if denied is not None:
        return denied
    return _outlook_page(unavailable=_outlook_test_unavailable())


@app.get("/outlook-test/start")
def outlook_test_start():
    denied = _outlook_test_admin_only()
    if denied is not None:
        return denied
    unavailable = _outlook_test_unavailable()
    if unavailable:
        return _outlook_page(unavailable=unavailable)
    # CSRF: the state is minted here, kept in the session (it is 32 characters,
    # not a token) and must come back unchanged.
    state = uuid4().hex
    session["ms_state"] = state
    try:
        url = _ms_client().get_authorization_request_url(
            MS_SCOPES, redirect_uri=MS_REDIRECT_URI, state=state,
            # Force the consent screen so the ANSWER to this test is visible
            # rather than silently reused from an earlier grant.
            prompt="consent")
    except Exception as exc:
        return _outlook_page(error_title="Could not build the sign-in URL",
                             error_detail=str(exc))
    return redirect(url)


@app.get("/outlook-test/callback")
def outlook_test_callback():
    denied = _outlook_test_admin_only()
    if denied is not None:
        return denied
    unavailable = _outlook_test_unavailable()
    if unavailable:
        return _outlook_page(unavailable=unavailable)

    expected = session.pop("ms_state", None)
    if not expected or request.args.get("state") != expected:
        return _outlook_page(
            error_title="The sign-in did not come back from where it went",
            error_detail="The state parameter did not match. Start again from "
                         "the Connect button.")

    # Microsoft refused before any code was issued. THIS is the interesting
    # path: AADSTS65001 and AADSTS90094 are what "Need admin approval" looks
    # like on the wire.
    if request.args.get("error"):
        detail = request.args.get("error_description") or ""
        return _outlook_page(
            error_title="Microsoft refused the request: " + request.args["error"],
            error_detail=detail,
            aadsts=_aadsts_code(request.args.get("error"), detail))

    code = request.args.get("code") or ""
    if not code:
        return _outlook_page(error_title="Microsoft returned no authorization code",
                             error_detail="No `code` and no `error` on the callback.")

    try:
        result = _ms_client().acquire_token_by_authorization_code(
            code, scopes=MS_SCOPES, redirect_uri=MS_REDIRECT_URI)
    except Exception as exc:
        return _outlook_page(error_title="The token exchange raised",
                             error_detail=str(exc))

    token = (result or {}).get("access_token")
    if not token:
        detail = (result or {}).get("error_description") or json.dumps(result or {})[:1500]
        return _outlook_page(
            error_title="Microsoft refused the token: " + str((result or {}).get("error") or "unknown"),
            error_detail=detail,
            aadsts=_aadsts_code((result or {}).get("error"), detail))

    me, err = _graph_get("/me", token)
    if err:
        return _outlook_page(error_title="Signed in, but /me was refused",
                             error_detail=err, aadsts=_aadsts_code(err))
    messages, err = _graph_get(
        "/me/messages?$top=5&$select=subject,from,receivedDateTime"
        "&$orderby=receivedDateTime%20desc", token)
    if err:
        # Worth separating: this is consent granted for the sign-in and
        # refused for the mailbox, which means Mail.Read specifically is the
        # blocked one rather than the app as a whole.
        return _outlook_page(
            error_title="Signed in, but the mailbox was refused",
            error_detail=err, aadsts=_aadsts_code(err),
            display_name=(me or {}).get("displayName", ""))

    rows = []
    for item in (messages or {}).get("value", [])[:5]:
        sender = ((item.get("from") or {}).get("emailAddress") or {})
        rows.append({
            "subject": item.get("subject") or "(no subject)",
            "who": sender.get("name") or sender.get("address") or "(unknown sender)",
            "address": sender.get("address") or "",
            "when": item.get("receivedDateTime") or "",
        })
    # The token goes out of scope here. Nothing is written anywhere.
    return _outlook_page(display_name=(me or {}).get("displayName", ""),
                         upn=(me or {}).get("userPrincipalName", ""),
                         granted_scopes=" ".join(sorted((result or {}).get("scope", "").split())),
                         messages=rows, succeeded=True)


_log_config_at_startup()


if __name__ == "__main__":
    app.run(debug=True)
