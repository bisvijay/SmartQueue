import base64
import hashlib
import io
import json
import logging
import os
import re
import secrets
import threading
import time
import uuid
from io import BytesIO
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - zoneinfo is stdlib on Python 3.9+
    ZoneInfo = None

import qrcode
from flask import Flask, abort, g, jsonify, make_response, redirect, render_template, request, send_file, session, url_for
from qrcode.image.svg import SvgPathImage
from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.security import check_password_hash, generate_password_hash

from logging_config import configure_logging
from postgres_store import PostgresStore
from store import FileStore


ROOT = Path(__file__).resolve().parent
CLIENT_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
PHONE_INPUT = re.compile(r"^[+\d().\-\s]+$")
PHONE_E164 = re.compile(r"^\+[1-9]\d{7,14}$")
SUPPORTED_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP"}
MAX_IMAGE_PIXELS = 20_000_000
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
REGISTRATION_DRAFT_TTL = 60 * 60
PROVIDER_CATEGORIES = {
    "Salon": ("lavender", "✂"),
    "Healthcare": ("mint", "✚"),
    "Food & drink": ("peach", "☕"),
    "Government": ("blue", "⌂"),
    "Other": ("mint", "✳"),
}
WEEKDAY_CODES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
POSTAL_CODE_PATTERNS = {"India": re.compile(r"^\d{6}$"), "USA": re.compile(r"^\d{5}$")}


def valid_postal_code(country, value):
    """ZIP/PIN check: 6 digits for India, 5 for the USA; without a known
    country either length of plain digits is accepted."""
    if not isinstance(value, str):
        return False
    pattern = POSTAL_CODE_PATTERNS.get(country)
    if pattern:
        return bool(pattern.fullmatch(value.strip()))
    return bool(re.fullmatch(r"\d{5,6}", value.strip()))


PROVIDER_LOCATIONS = {
    "India": [
        "Andaman and Nicobar Islands", "Andhra Pradesh", "Arunachal Pradesh",
        "Assam", "Bihar", "Chandigarh", "Chhattisgarh",
        "Dadra and Nagar Haveli and Daman and Diu", "Delhi", "Goa", "Gujarat",
        "Haryana", "Himachal Pradesh", "Jammu and Kashmir", "Jharkhand",
        "Karnataka", "Kerala", "Ladakh", "Lakshadweep", "Madhya Pradesh",
        "Maharashtra", "Manipur", "Meghalaya", "Mizoram", "Nagaland", "Odisha",
        "Puducherry", "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu",
        "Telangana", "Tripura", "Uttar Pradesh", "Uttarakhand", "West Bengal",
    ],
    "USA": [
        "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado",
        "Connecticut", "Delaware", "District of Columbia", "Florida",
        "Georgia", "Hawaii", "Idaho", "Illinois", "Indiana", "Iowa", "Kansas",
        "Kentucky", "Louisiana", "Maine", "Maryland", "Massachusetts",
        "Michigan", "Minnesota", "Mississippi", "Missouri", "Montana",
        "Nebraska", "Nevada", "New Hampshire", "New Jersey", "New Mexico",
        "New York", "North Carolina", "North Dakota", "Ohio", "Oklahoma",
        "Oregon", "Pennsylvania", "Rhode Island", "South Carolina",
        "South Dakota", "Tennessee", "Texas", "Utah", "Vermont", "Virginia",
        "Washington", "West Virginia", "Wisconsin", "Wyoming",
    ],
}
PROVIDER_TIMEZONES = {
    "Asia/Kolkata": "India (UTC+5:30)",
    "America/Los_Angeles": "US Pacific",
    "America/New_York": "US Eastern",
    "Europe/London": "London",
    "UTC": "UTC",
}
DEFAULT_PROVIDER_TIMEZONE = "Asia/Kolkata"
# Measured per-service averages only take over from the configured times once
# enough real services have been recorded for them to be meaningful.
MIN_STAT_SAMPLES = 3
# A counter service longer than this means the shop forgot to mark the visit
# complete (it sat "serving" for hours or days). Such durations must never be
# learned into the averages, and a stored average above this is treated as
# poisoned data and ignored, so estimates fall back to configured times.
MAX_MEASURED_SERVICE_MINUTES = 480
TIME_INPUT = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
AD_PLACEMENTS = {"home", "dashboard"}
AD_CONTENT_TYPES = {"image", "video", "text"}
AD_EVENT_TYPES = {"started", "completed", "failed"}
MAX_AD_VIDEO_BYTES = 10 * 1024 * 1024


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def create_app(test_config=None):
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config.from_mapping(
        DATA_DIR=ROOT / "data" / "store",
        SEED_DIR=ROOT / "data" / "seed" / "providers",
        MAX_CONTENT_LENGTH=MAX_AD_VIDEO_BYTES + 1024 * 1024,
        SECRET_KEY=os.environ.get("SMARTQUEUE_SECRET_KEY") or secrets.token_hex(32),
        ADMIN_PASSWORD=os.environ.get("SMARTQUEUE_ADMIN_PASSWORD", ""),
        DATABASE_URL=os.environ.get("SMARTQUEUE_DATABASE_URL", ""),
        DATABASE_SSL_ROOT_CERT=os.environ.get("SMARTQUEUE_DB_SSL_ROOT_CERT", ""),
        LOG_FILE=os.environ.get("SMARTQUEUE_LOG_FILE", ""),
    )
    if test_config:
        app.config.update(test_config)
    store = (
        PostgresStore(app.config["DATABASE_URL"], app.config["DATABASE_SSL_ROOT_CERT"])
        if app.config["DATABASE_URL"]
        else FileStore(app.config["DATA_DIR"])
    )
    app.config["POSTGRES_ENABLED"] = isinstance(store, PostgresStore)
    app.extensions["smartqueue_store"] = store
    # Anonymous (no sign-in) joins are rate-limited per client IP so a bot
    # cannot flood a shop's queue. In-memory on purpose: the limits are
    # generous flood guardrails, not billing counters, and resetting them
    # on deploy is harmless. Keys are salted IP hashes, never raw IPs.
    public_join_attempts = {}
    public_join_lock = threading.Lock()
    public_join_salt = secrets.token_hex(16)
    log = configure_logging(app.config["DATA_DIR"], app.config.get("LOG_FILE") or None)
    log.info(
        "SmartQueue app created: store=%s",
        "postgres" if app.config["POSTGRES_ENABLED"] else "json-file",
    )

    @app.before_request
    def _log_request_start():
        g.request_started = time.perf_counter()

    @app.after_request
    def _log_request_end(response):
        started = getattr(g, "request_started", None)
        if started is not None:
            log.debug(
                "request method=%s path=%s status=%s duration_ms=%.1f",
                request.method,
                request.path,
                response.status_code,
                (time.perf_counter() - started) * 1000,
            )
        return response

    def seed_providers():
        if app.config["POSTGRES_ENABLED"]:
            return
        if store.list("providers"):
            return
        for seed_file in sorted(Path(app.config["SEED_DIR"]).glob("*.json")):
            with seed_file.open(encoding="utf-8") as file:
                provider = json.load(file)
            if not isinstance(provider.get("id"), int):
                raise ValueError(f"Invalid provider seed: {seed_file.name}")
            store.put("providers", str(provider["id"]), provider, provider)

    def require_provider(provider_id):
        if not isinstance(provider_id, str) or not CLIENT_ID.fullmatch(provider_id):
            raise ApiError(400, "A valid provider ID is required.")
        provider = store.get("providers", provider_id)
        if provider is None:
            raise ApiError(404, "Provider not found.")
        return provider

    def current_user():
        user_id = session.get("user_id")
        return store.get("users", user_id) if isinstance(user_id, str) else None

    def require_user(role=None):
        user = current_user()
        if not user:
            raise ApiError(401, "Please sign in to continue.")
        if role and user.get("role") != role:
            raise ApiError(403, f"A {role} account is required.")
        return user

    def require_admin():
        if not app.config["ADMIN_PASSWORD"] or session.get("admin_authenticated") is not True:
            raise ApiError(403, "Administrator access is required.")

    def provider_approval_status(provider):
        # Existing listings predate moderation and remain visible; newly registered
        # providers are explicitly marked pending.
        return provider.get("approvalStatus", "approved")

    def ensure_provider_can_operate(provider):
        # Approval is background moderation for public discovery, not a
        # gate on running the queue: a pending listing's QR code, walk-ins,
        # and dashboard work from the first minute. Only a rejected
        # listing is stopped from operating.
        if provider_approval_status(provider) == "rejected":
            raise ApiError(
                403,
                "This listing was not approved, so its queue is paused. "
                "Update your details and request another review.",
            )

    def provider_readiness(provider):
        """Setup checklist for a new shop: what is done, what is next.
        Shown on the dashboard until everything is complete."""
        queues = [
            entry for entry in store.list("queues")
            if str(entry.get("providerId")) == str(provider["id"])
        ]
        items = [
            ("Add your services", bool(provider.get("services"))),
            ("Add a photo of your shop", bool(provider.get("photoId"))),
            ("Write a short tagline", bool((provider.get("description") or "").strip())),
            (
                "Set opening hours and days",
                bool(provider.get("openTime") and provider.get("closeTime")
                     and provider.get("operationDays")),
            ),
            ("Add a contact phone", bool(provider.get("contactPhone"))),
            (
                "Share your QR code",
                any(entry.get("source") == "qr" for entry in queues),
            ),
            (
                "Serve your first customer",
                any(entry.get("status") == "completed" for entry in queues),
            ),
        ]
        done = sum(1 for _, complete in items if complete)
        return {
            "percent": round(done * 100 / len(items)),
            "items": [
                {"label": label, "done": complete} for label, complete in items
            ],
        }

    def provider_local_date(provider, stamp):
        try:
            moment = datetime.fromisoformat(stamp)
        except (TypeError, ValueError):
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return provider_local_now(provider, moment).date()

    def provider_week_summary(provider):
        """Last-7-days encouragement card for the dashboard: served,
        joins by source, join-page views, reviews, milestones."""
        today = provider_local_now(provider).date()
        window_start = today - timedelta(days=6)
        queues = [
            entry for entry in store.list("queues")
            if str(entry.get("providerId")) == str(provider["id"])
        ]
        served_week = 0
        saved_minutes = 0
        joins = {"qr": 0, "walk-in": 0, "app": 0}
        served_days = set()
        total_served = 0
        for entry in queues:
            created = provider_local_date(provider, entry.get("createdAt"))
            if created and window_start <= created <= today:
                source = entry.get("source")
                joins[source if source in joins else "app"] += 1
            if entry.get("status") == "completed":
                total_served += 1
                completed = provider_local_date(
                    provider, entry.get("completedAt") or entry.get("createdAt")
                )
                if completed:
                    served_days.add(completed)
                    if window_start <= completed <= today:
                        served_week += 1
                        saved_minutes += int(entry.get("predictedWaitMinutes") or 0)
        views = 0
        for day, count in (provider.get("joinPageViews") or {}).items():
            try:
                viewed = datetime.fromisoformat(day).date()
            except (TypeError, ValueError):
                continue
            if window_start <= viewed <= today:
                views += int(count or 0)
        reviews = customer_reviews_for(provider["id"])
        week_reviews = [
            review for review in reviews
            if (provider_local_date(provider, review.get("createdAt")) or today - timedelta(days=99))
            >= window_start
        ]
        latest_review = None
        if reviews:
            latest = max(reviews, key=lambda review: review.get("createdAt") or "")
            latest_review = public_customer_review(latest)
        streak = 0
        cursor = today if today in served_days else today - timedelta(days=1)
        while cursor in served_days:
            streak += 1
            cursor -= timedelta(days=1)
        milestones = []
        for target, label in (
            (1, "First customer served"),
            (10, "10 customers served"),
            (50, "50 customers served"),
            (100, "100 customers served"),
            (500, "500 customers served"),
        ):
            if total_served >= target:
                milestones.append(label)
        if any(int(review.get("rating") or 0) >= 5 for review in reviews):
            milestones.append("First 5-star review")
        if streak >= 7:
            milestones.append("7-day serving streak")
        next_milestone = None
        for target in (1, 10, 50, 100, 500, 1000):
            if total_served < target:
                next_milestone = {
                    "label": f"{target} customers served",
                    "progress": total_served,
                    "target": target,
                }
                break
        return {
            "served": served_week,
            "savedMinutes": saved_minutes,
            "joinsQr": joins["qr"],
            "joinsWalkIn": joins["walk-in"],
            "joinsApp": joins["app"],
            "views": views,
            "reviewCount": len(week_reviews),
            "fiveStar": sum(
                1 for review in week_reviews if int(review.get("rating") or 0) >= 5
            ),
            "latestReview": latest_review,
            "streak": streak,
            "milestones": milestones,
            "nextMilestone": next_milestone,
            "totalServed": total_served,
        }

    def provider_is_private(provider):
        # A private listing stays out of public discovery, but the provider
        # keeps a working dashboard, QR code, and walk-in queue.
        return bool(provider.get("privateListing"))

    def provider_is_frozen(provider):
        return bool(provider.get("queueFrozen"))

    def all_customer_reviews():
        # Until migration 006 is applied the Postgres table may not exist;
        # treat that as "no reviews yet" instead of breaking pages.
        try:
            return store.list("customer_reviews")
        except Exception:
            log.warning("customer_reviews unavailable; returning none")
            return []

    def customer_reviews_for(provider_id):
        return [
            review
            for review in all_customer_reviews()
            if str(review.get("providerId")) == str(provider_id)
        ]

    def refresh_provider_rating(provider):
        # The listing's rating and review count always reflect the real
        # customer reviews on file; with none, the listing shows as New.
        reviews = customer_reviews_for(provider["id"])
        if reviews:
            provider["reviews"] = len(reviews)
            provider["rating"] = round(
                sum(int(review["rating"]) for review in reviews) / len(reviews), 1
            )
        else:
            provider["reviews"] = 0
            provider["rating"] = "New"

    def public_customer_review(review):
        return {
            "id": review["id"],
            "providerId": str(review["providerId"]),
            "customerName": review.get("customerName") or "Customer",
            "rating": int(review["rating"]),
            "comment": review.get("comment") or "",
            "createdAt": review.get("createdAt"),
        }

    def require_owned_provider(provider_id):
        user = require_user()
        provider = require_provider(provider_id)
        if str(provider.get("ownerId")) != user["id"]:
            raise ApiError(403, "You can only manage your own provider listing.")
        return user, provider

    def provider_with_contact(provider):
        provider = dict(provider)
        owner_id = provider.get("ownerId")
        owner = store.get("users", owner_id) if isinstance(owner_id, str) else None
        provider["contactEmail"] = provider.get("contactEmail") or (owner.get("email") if owner else None)
        provider["contactPhone"] = provider.get("contactPhone") or (owner.get("phone") if owner else None)
        return provider

    def entry_order_key(entry):
        """Position key for the waiting line. Defaults to join time, so
        untouched entries stay in join order; late demotion and provider
        upgrades rewrite it. Stored in the entry record (app_data), so no
        migration is needed."""
        key = entry.get("orderKey")
        if isinstance(key, (int, float)) and not isinstance(key, bool):
            return float(key)
        try:
            return datetime.fromisoformat(entry.get("createdAt", "")).timestamp()
        except (TypeError, ValueError):
            return 0.0

    def active_provider_queues(provider_id):
        # Serving first, then regular waiting in queue order, then the
        # buffer waitlist in queue order.
        return sorted(
            (
                entry for entry in store.list("queues")
                if str(entry.get("providerId")) == str(provider_id)
                and entry.get("status") in {"waiting", "serving"}
            ),
            key=lambda entry: (
                entry.get("status") != "serving",
                bool(entry.get("buffer")),
                entry_order_key(entry),
                entry.get("createdAt", ""),
            ),
        )

    def waiting_line(entries):
        """Regular waiting customers (not serving, not buffer) in order."""
        return [
            entry for entry in entries
            if entry.get("status") == "waiting" and not entry.get("buffer")
        ]

    def log_order_change(entry, kind, from_position=None, to_position=None,
                         reason=None, note=None):
        history = entry.get("orderHistory")
        if not isinstance(history, list):
            history = []
        event = {
            "type": kind,
            "at": datetime.now(timezone.utc).isoformat(),
            "by": "system" if kind == "late_demotion" else "provider",
        }
        if from_position is not None:
            event["from"] = from_position
        if to_position is not None:
            event["to"] = to_position
        if reason:
            event["reason"] = reason
        if note:
            event["note"] = note
        history.append(event)
        entry["orderHistory"] = history[-50:]

    def refresh_predicted_turn(provider, entry):
        """Reset an entry's predicted turn after a reorder, so the late
        clock measures from its new place in line."""
        active = active_provider_queues(provider["id"])
        position = next(
            (index for index, item in enumerate(active) if item["id"] == entry["id"]),
            None,
        )
        if position is None:
            return
        wait = total_wait_minutes(provider, active[:position])
        entry["wait"] = wait
        entry["predictedWaitMinutes"] = wait
        entry["predictedTurnAt"] = (
            datetime.now(timezone.utc) + timedelta(minutes=wait)
        ).isoformat()

    MAX_LATE_DEMOTIONS = 2

    def apply_late_demotions(provider):
        """Move late customers to the end of the waiting line.

        A customer is late when their predicted turn passed more than
        twice their service time ago, they have not been marked arrived
        by the provider, and their turn is effectively now (they are
        within the next `staff` waiting places). Customers further back
        are never demoted for the shop running slow, arrived customers
        are never demoted, and nobody is demoted when there is no one
        behind them to benefit. After MAX_LATE_DEMOTIONS the entry is
        left for the provider to decide. Must be called inside a store
        transaction; persists changed entries."""
        if provider.get("status") != "Open" or provider_is_frozen(provider):
            return False
        changed = False
        for _ in range(20):
            entries = active_provider_queues(provider["id"])
            waiting = waiting_line(entries)
            staff = provider_staff_limit(provider)
            now_utc = datetime.now(timezone.utc)
            demoted = False
            for index, entry in enumerate(waiting):
                if index >= staff or index == len(waiting) - 1:
                    break
                if entry.get("arrivedAt"):
                    continue
                if int(entry.get("lateDemotions") or 0) >= MAX_LATE_DEMOTIONS:
                    continue
                try:
                    predicted = datetime.fromisoformat(entry.get("predictedTurnAt", ""))
                except (TypeError, ValueError):
                    continue
                if predicted.tzinfo is None:
                    predicted = predicted.replace(tzinfo=timezone.utc)
                grace = timedelta(
                    minutes=2 * visit_minutes(provider, entry.get("service"))
                )
                if now_utc <= predicted + grace:
                    continue
                entry["orderKey"] = max(
                    entry_order_key(item) for item in waiting
                ) + 60
                entry["lateDemotions"] = int(entry.get("lateDemotions") or 0) + 1
                entry["demotedAt"] = now_utc.isoformat()
                entry.pop("lastMove", None)
                log_order_change(
                    entry, "late_demotion",
                    from_position=index + 1, to_position=len(waiting),
                    reason="Late by more than 2× service time",
                )
                store.put("queues", entry["id"], entry, entry)
                refresh_predicted_turn(provider, entry)
                store.put("queues", entry["id"], entry, entry)
                log.info(
                    "queue.late_demotion queue=%s provider=%s from=%s to=%s",
                    entry["id"], provider["id"], index + 1, len(waiting),
                )
                changed = True
                demoted = True
                break
            if not demoted:
                break
        return changed

    def provider_service_minutes(provider):
        """Configured minutes per service name; anything unusable is ignored."""
        configured = provider.get("serviceDurations")
        if not isinstance(configured, dict):
            return {}
        minutes = {}
        for name, value in configured.items():
            if isinstance(value, bool):
                continue
            try:
                value = int(value)
            except (TypeError, ValueError):
                continue
            if isinstance(name, str) and name.strip() and 1 <= value <= 180:
                minutes[name.strip()] = value
        return minutes

    def service_names(service_field):
        return [part.strip() for part in str(service_field or "").split(",") if part.strip()]

    def cleaned_stats(raw):
        """Normalize a {avg, count} measurement record; anything unusable -> None."""
        if not isinstance(raw, dict):
            return None
        try:
            avg = float(raw.get("avg"))
            count = int(raw.get("count"))
        except (TypeError, ValueError):
            return None
        if avg <= 0 or count <= 0 or avg > MAX_MEASURED_SERVICE_MINUTES:
            return None
        return {"avg": avg, "count": count}

    def service_measured_minutes(provider, name):
        """Measured average minutes for one service, once enough data exists."""
        stats = provider.get("serviceStats")
        if isinstance(stats, dict):
            measured = cleaned_stats(stats.get(name))
            if measured and measured["count"] >= MIN_STAT_SAMPLES:
                return max(1, round(measured["avg"]))
        return None

    def effective_service_minutes(provider, name):
        """Best estimate for one service: measured average, then the
        provider's configured time for it, then the measured overall
        average, then the provider's configured average."""
        measured = service_measured_minutes(provider, name)
        if measured is not None:
            return measured
        configured = provider_service_minutes(provider)
        if name in configured:
            return configured[name]
        overall = cleaned_stats(provider.get("overallStats"))
        if overall and overall["count"] >= MIN_STAT_SAMPLES:
            return max(1, round(overall["avg"]))
        return max(1, int(provider.get("serviceDuration", 15)))

    def visit_minutes(provider, service_field):
        """Minutes one booked visit takes: the sum of its services' times."""
        names = service_names(service_field)
        if not names:
            return max(1, int(provider.get("serviceDuration", 15)))
        return sum(effective_service_minutes(provider, name) for name in names)

    def provider_staff_limit(provider):
        """How many customers can be served at the same time: one per staff
        member, chair, or counter. Defaults to 1."""
        try:
            return max(1, min(20, int(provider.get("staffCount") or 1)))
        except (TypeError, ValueError):
            return 1

    def total_wait_minutes(provider, entries):
        total = sum(visit_minutes(provider, entry.get("service")) for entry in entries)
        # Staff serve in parallel, so the wall-clock wait is the total work
        # divided across them.
        return -(-total // provider_staff_limit(provider))

    def provider_timezone(provider):
        name = provider.get("timezone")
        if isinstance(name, str) and name in PROVIDER_TIMEZONES and ZoneInfo is not None:
            try:
                return ZoneInfo(name)
            except Exception:
                pass
        # Fallback if tzdata is unavailable: India time, the primary market.
        return timezone(timedelta(hours=5, minutes=30))

    def provider_local_now(provider, moment=None):
        moment = moment or datetime.now(timezone.utc)
        return moment.astimezone(provider_timezone(provider))

    def parse_hhmm(value):
        if not isinstance(value, str) or not TIME_INPUT.fullmatch(value.strip()):
            return None
        hours, minutes = value.strip().split(":")
        return int(hours), int(minutes)

    def provider_day_window(provider, local_now=None):
        """Today's (open, close) datetimes in the provider's timezone, or
        None when the provider has not set both opening and closing times."""
        opening = parse_hhmm(provider.get("openTime"))
        closing = parse_hhmm(provider.get("closeTime"))
        if opening is None or closing is None or closing <= opening:
            return None
        local_now = local_now or provider_local_now(provider)
        open_dt = local_now.replace(hour=opening[0], minute=opening[1], second=0, microsecond=0)
        close_dt = local_now.replace(hour=closing[0], minute=closing[1], second=0, microsecond=0)
        return open_dt, close_dt

    def format_local_time(provider, moment_utc):
        return provider_local_now(provider, moment_utc).strftime("%I:%M %p").lstrip("0")

    def format_hhmm(pair):
        hour, minute = pair
        suffix = "AM" if hour < 12 else "PM"
        return f"{hour % 12 or 12}:{minute:02d} {suffix}"

    def operation_days(provider):
        days = provider.get("operationDays")
        if not isinstance(days, list):
            return []
        return [day for day in WEEKDAY_CODES if day in days]

    def days_label(days):
        if len(days) == 7:
            return "Every day"
        indices = [WEEKDAY_CODES.index(day) for day in days]
        parts = []

        def flush(start, prev):
            if prev - start >= 2:
                parts.append(f"{WEEKDAY_CODES[start]}–{WEEKDAY_CODES[prev]}")
            else:
                parts.extend(WEEKDAY_CODES[start:prev + 1])

        start = prev = indices[0]
        for index in indices[1:]:
            if index == prev + 1:
                prev = index
                continue
            flush(start, prev)
            start = prev = index
        flush(start, prev)
        return ", ".join(parts)

    def provider_display_hours(provider):
        """Public hours text derived from the Days-open picker plus the
        opening/closing times; the legacy free-text hours are only a
        fallback for listings that predate the picker."""
        days = operation_days(provider)
        opening = parse_hhmm(provider.get("openTime"))
        closing = parse_hhmm(provider.get("closeTime"))
        times = f"{format_hhmm(opening)} – {format_hhmm(closing)}" if opening and closing else ""
        if days and times:
            return f"{days_label(days)} · {times}"
        if times:
            return times
        if days:
            return days_label(days)
        return provider.get("hours") or "Hours not set"

    def capacity_limit_minutes(provider, local_now=None):
        """Minutes of service the provider can still take today: the time
        left until closing, multiplied by the staff serving in parallel,
        plus the daily buffer. None means no limit (the provider has not
        set opening/closing times)."""
        window = provider_day_window(provider, local_now)
        if window is None:
            return None
        open_dt, close_dt = window
        local_now = local_now or provider_local_now(provider)
        remaining = max(0.0, (close_dt - max(local_now, open_dt)).total_seconds() / 60)
        try:
            buffer_minutes = int(provider.get("bufferMinutes", 60))
        except (TypeError, ValueError):
            buffer_minutes = 60
        return int(remaining) * provider_staff_limit(provider) + max(0, min(240, buffer_minutes))

    def committed_minutes(provider, entries):
        """Minutes already promised: everyone being served plus the regular
        (non-buffer) waiting queue."""
        return sum(
            visit_minutes(provider, entry.get("service"))
            for entry in entries
            if entry.get("status") == "serving" or not entry.get("buffer")
        )

    def entry_fits_capacity(provider, entries, extra_minutes):
        limit = capacity_limit_minutes(provider)
        if limit is None:
            return True
        return committed_minutes(provider, entries) + extra_minutes <= limit

    def promote_buffer_entries(provider):
        """Move buffer-waitlist entries into the regular queue, in join
        order, while today's remaining capacity allows. Caller persists
        the provider record; changed entries are saved here."""
        if capacity_limit_minutes(provider) is None:
            return
        entries = active_provider_queues(provider["id"])
        committed = committed_minutes(provider, entries)
        limit = capacity_limit_minutes(provider)
        for entry in entries:
            if entry.get("status") != "waiting" or not entry.get("buffer"):
                continue
            minutes = visit_minutes(provider, entry.get("service"))
            if committed + minutes > limit:
                continue
            entry["buffer"] = False
            committed += minutes
            store.put("queues", entry["id"], entry, entry)
            log.info("queue.buffer_promoted queue=%s provider=%s", entry["id"], provider["id"])

    def apply_day_rollover(provider):
        """Start-of-day housekeeping, applied lazily on queue activity.

        Only runs once the provider has set opening/closing times. Waiting
        entries left over from earlier days are either carried into today
        (keeping their place at the front) or cleared into the dequeued
        list, per the provider's carry-forward setting. Must be called
        inside a store transaction; persists changed entries and, when
        anything changed, the provider record is left to the caller.
        """
        if provider_day_window(provider) is None:
            return False
        local_now = provider_local_now(provider)
        today = local_now.date()
        changed = False
        for entry in active_provider_queues(provider["id"]):
            if entry.get("status") != "waiting":
                continue
            try:
                joined_local = provider_local_now(
                    provider, datetime.fromisoformat(entry.get("createdAt", ""))
                )
            except (TypeError, ValueError):
                continue
            if joined_local.date() >= today:
                continue
            if provider.get("carryForwardQueue"):
                if entry.get("buffer") or not entry.get("carriedOver"):
                    entry["buffer"] = False
                    entry["carriedOver"] = True
                    store.put("queues", entry["id"], entry, entry)
                    changed = True
            else:
                entry["status"] = "no_show"
                entry["buffer"] = False
                entry["removedAt"] = datetime.now(timezone.utc).isoformat()
                entry["endedAt"] = entry["removedAt"]
                entry["removeReason"] = "day_end"
                store.put("queues", entry["id"], entry, entry)
                changed = True
                log.info("queue.day_cleared queue=%s provider=%s", entry["id"], provider["id"])
        if changed:
            promote_buffer_entries(provider)
        return changed

    def record_prediction_outcome(entry):
        """Log how the join-time prediction compared with the actual wait
        once the customer is called, for future estimate improvements."""
        predicted = entry.get("predictedWaitMinutes")
        started = entry.get("startedAt")
        created = entry.get("createdAt")
        if predicted is None or not started or not created:
            return
        try:
            actual = round(
                (datetime.fromisoformat(started) - datetime.fromisoformat(created)).total_seconds() / 60
            )
        except (TypeError, ValueError):
            return
        entry["actualWaitMinutes"] = actual
        log.info(
            "queue.prediction_outcome queue=%s provider=%s predicted_wait=%s actual_wait=%s error=%s",
            entry["id"],
            entry.get("providerId"),
            predicted,
            actual,
            actual - int(predicted),
        )

    def record_service_time(provider, entry):
        """Fold a completed visit's real duration into the measured
        averages used for predictions, and log it against the estimate."""
        started = entry.get("startedAt")
        completed = entry.get("completedAt")
        if not started or not completed:
            return
        try:
            duration = (datetime.fromisoformat(completed) - datetime.fromisoformat(started)).total_seconds() / 60
        except (TypeError, ValueError):
            return
        if duration <= 0:
            return
        if duration > MAX_MEASURED_SERVICE_MINUTES:
            # The shop almost certainly forgot to complete this visit when
            # the customer actually left; learning from it would poison
            # every future wait estimate.
            log.info(
                "queue.service_time_ignored queue=%s provider=%s actual_minutes=%.1f",
                entry["id"],
                provider["id"],
                duration,
            )
            return
        estimated = visit_minutes(provider, entry.get("service"))
        names = service_names(entry.get("service")) or ["General service"]
        share = duration / len(names)

        def updated(raw, value):
            stats = cleaned_stats(raw) or {"avg": 0.0, "count": 0}
            total = stats["avg"] * stats["count"] + value
            return {"avg": total / (stats["count"] + 1), "count": stats["count"] + 1}

        provider["overallStats"] = updated(provider.get("overallStats"), share)
        if len(names) == 1:
            stats = dict(provider.get("serviceStats") or {})
            stats[names[0]] = updated(stats.get(names[0]), duration)
            provider["serviceStats"] = stats
        log.info(
            "queue.service_time queue=%s provider=%s service=%s actual_minutes=%.1f estimated_minutes=%s",
            entry["id"],
            provider["id"],
            entry.get("service"),
            duration,
            estimated,
        )

    def refresh_provider_metrics(provider):
        active = active_provider_queues(provider["id"])
        provider["people"] = len(active)
        provider["wait"] = total_wait_minutes(provider, active)
        return provider

    def with_live_metrics(provider):
        """Copy of a provider record with people/wait recomputed from the
        live queue, so public listings never show stale stored numbers."""
        return refresh_provider_metrics(dict(provider))

    def provider_queue_view(provider, entries=None):
        if entries is None:
            entries = active_provider_queues(provider["id"])
        serving_minutes = sum(
            visit_minutes(provider, entry.get("service"))
            for entry in entries
            if entry.get("status") == "serving"
        )
        staff = provider_staff_limit(provider)
        ahead_minutes = 0
        now_utc = datetime.now(timezone.utc)
        visible_entries = []
        for entry in entries:
            customer_id = entry.get("customerId")
            customer = store.get("users", customer_id) if isinstance(customer_id, str) else None
            visible = {
                **{key: value for key, value in entry.items() if key not in {"publicToken", "deviceId"}},
                "customerName": customer.get("name", "Customer") if customer else entry.get("customerName", "Customer"),
                "customerEmail": customer.get("email") if customer else entry.get("email"),
                "customerPhone": customer.get("phone") if customer else entry.get("phone"),
                "customerAddress": entry.get("address"),
                "customerService": entry.get("service"),
                "duration": visit_minutes(provider, entry.get("service")),
                "buffer": bool(entry.get("buffer")),
                "carriedOver": bool(entry.get("carriedOver")),
                "arrived": bool(entry.get("arrivedAt")),
                "movedToEnd": bool(entry.get("demotedAt")),
                "lateDemotions": int(entry.get("lateDemotions") or 0),
                "canUndoMove": isinstance(entry.get("lastMove"), dict),
            }
            visible.pop("lastMove", None)
            if entry.get("status") == "serving":
                visible["estimatedWait"] = 0
            elif entry.get("status") == "waiting":
                visible["estimatedWait"] = -(-(serving_minutes + ahead_minutes) // staff)
                ahead_minutes += visible["duration"]
                turn = now_utc + timedelta(minutes=visible["estimatedWait"])
                visible["predictedTurnAt"] = turn.isoformat()
                visible["predictedTurnLabel"] = format_local_time(provider, turn)
            visible_entries.append(visible)
        return visible_entries

    def resolve_service_selection(provider, requested):
        """Resolve a customer's service selection against the provider's list.

        Accepts a list of names (or a single name). Unknown names are dropped
        and duplicates removed; when nothing valid remains, the provider's
        first service is the default, or "General service" when the provider
        lists none. Returns one comma-joined string for the queue record.
        """
        services = provider.get("services") or []
        if isinstance(requested, str):
            requested = [requested]
        selected = []
        if isinstance(requested, (list, tuple)):
            for item in requested:
                if isinstance(item, str) and item.strip() in services and item.strip() not in selected:
                    selected.append(item.strip())
        if not selected:
            selected = [services[0] if services else "General service"]
        return ", ".join(selected)

    def next_token_number(provider):
        """Next daily token number for a provider (1, 2, 3, ... per local
        day). Callers hold the provider lock, so concurrent joins cannot
        take the same number."""
        today = provider_local_now(provider).date()
        count = 0
        for entry in store.list("queues"):
            if str(entry.get("providerId")) != str(provider["id"]):
                continue
            created = entry.get("createdAt")
            if not isinstance(created, str):
                continue
            try:
                moment = datetime.fromisoformat(created)
            except ValueError:
                continue
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            if provider_local_now(provider, moment).date() == today:
                count += 1
        return count + 1

    def client_ip_hash():
        forwarded = request.headers.get("X-Forwarded-For", "")
        # Render's proxy appends the real client IP last; earlier entries
        # can be spoofed by the client, the last one cannot.
        ip = forwarded.rsplit(",", 1)[-1].strip() if forwarded else (request.remote_addr or "")
        return hashlib.sha256(f"{public_join_salt}:{ip}".encode()).hexdigest()[:16]

    def public_join_rate_limited(provider_id):
        now = time.time()
        ip_hash = client_ip_hash()
        with public_join_lock:
            for key, limit in (
                (("ip", ip_hash), 20),
                (("ip-provider", ip_hash, str(provider_id)), 8),
            ):
                recent = [stamp for stamp in public_join_attempts.get(key, []) if now - stamp < 3600]
                public_join_attempts[key] = recent
                if len(recent) >= limit:
                    return True
        return False

    def record_public_join(provider_id):
        now = time.time()
        ip_hash = client_ip_hash()
        with public_join_lock:
            for key in (("ip", ip_hash), ("ip-provider", ip_hash, str(provider_id))):
                public_join_attempts.setdefault(key, []).append(now)

    def device_cookie_id():
        value = request.cookies.get("sq_device", "")
        return value if CLIENT_ID.fullmatch(value) else None

    def find_queue_by_public_token(token):
        if not isinstance(token, str) or not CLIENT_ID.fullmatch(token):
            return None
        for entry in store.list("queues"):
            stored = entry.get("publicToken")
            if isinstance(stored, str) and secrets.compare_digest(stored, token):
                return entry
        return None

    def queue_status_view(entry):
        """Customer-facing state for one queue entry: position, people
        ahead, estimated wait. Used by the private status link page."""
        provider = store.get("providers", str(entry["providerId"]))
        view = {
            "status": entry.get("status"),
            "buffer": bool(entry.get("buffer")),
            "tokenNumber": entry.get("tokenNumber"),
            "customerName": entry.get("customerName"),
            "service": entry.get("service"),
            "providerId": str(entry["providerId"]),
            "providerName": provider.get("name") if provider else None,
            "position": None,
            "peopleAhead": 0,
            "wait": 0,
            "predictedTurnLabel": None,
            "arrived": bool(entry.get("arrivedAt")),
            "movedToEnd": bool(entry.get("demotedAt")),
        }
        if provider is None or entry.get("status") not in {"waiting", "serving"}:
            return view
        active = active_provider_queues(entry["providerId"])
        position = next(
            (index for index, item in enumerate(active) if item["id"] == entry["id"]),
            None,
        )
        if position is None:
            return view
        wait = total_wait_minutes(provider, active[:position])
        view["peopleAhead"] = sum(
            1 for item in active[:position] if item.get("status") == "waiting"
        )
        view["wait"] = wait
        view["position"] = "Now" if entry.get("status") == "serving" else position + 1
        if entry.get("status") == "waiting":
            turn = datetime.now(timezone.utc) + timedelta(minutes=wait)
            view["predictedTurnLabel"] = format_local_time(provider, turn)
        return view

    def create_walk_in_entry(provider, body, source="walk-in", device_id=None):
        # Joining must be nearly effortless: name and contact details are
        # optional (the daily token number identifies the customer), and
        # no account is needed. `source` is "qr" for the public join page
        # and "walk-in" when the provider adds someone from the dashboard.
        if not isinstance(body, dict):
            raise ApiError(400, "Request body must be an object.")
        if set(body) - {"name", "email", "phone", "address", "service", "services"}:
            raise ApiError(400, "Only walk-in customer details can be submitted.")
        store.lock_providers([provider["id"]])
        provider = require_provider(str(provider["id"]))
        ensure_provider_can_operate(provider)
        if provider.get("status") != "Open":
            raise ApiError(409, "This provider is not accepting customers right now.")
        if provider_is_frozen(provider):
            raise ApiError(409, "This queue is frozen right now. Please try again later.")
        apply_day_rollover(provider)

        name = body.get("name") or ""
        if not isinstance(name, str) or len(name.strip()) > 100:
            raise ApiError(400, "Name must be no longer than 100 characters.")
        email_input = body.get("email") or ""
        phone_input = body.get("phone") or ""
        if not isinstance(email_input, str) or not isinstance(phone_input, str):
            raise ApiError(400, "Enter a valid email address or phone number.")
        email = normalized_email(email_input.strip()) if email_input.strip() else None
        phone = normalized_phone(phone_input.strip()) if phone_input.strip() else None
        if email_input.strip() and not email:
            raise ApiError(400, "Enter a valid email address.")
        if phone_input.strip() and not phone:
            raise ApiError(400, "Enter a valid international phone number, including the + country code.")

        address = body.get("address") or ""
        if not isinstance(address, str) or len(address.strip()) > 200:
            raise ApiError(400, "Address must be no longer than 200 characters.")
        requested = body.get("services")
        if requested is None:
            requested = body.get("service")
        service = resolve_service_selection(provider, requested)

        active_queues = active_provider_queues(provider["id"])
        wait_minutes = total_wait_minutes(provider, active_queues)
        now_utc = datetime.now(timezone.utc)
        is_buffer = not entry_fits_capacity(
            provider, active_queues, visit_minutes(provider, service)
        )
        token_number = next_token_number(provider)
        entry = {
            "id": str(uuid.uuid4()),
            "customerId": None,
            "providerId": provider["id"],
            "customerName": name.strip() or f"Token {token_number}",
            "email": email,
            "phone": phone,
            "address": address.strip(),
            "service": service.strip(),
            "source": source,
            "tokenNumber": token_number,
            "publicToken": secrets.token_urlsafe(24),
            "peopleAhead": len(active_queues),
            "wait": wait_minutes,
            "status": "waiting",
            "buffer": is_buffer,
            "predictedWaitMinutes": wait_minutes,
            "predictedTurnAt": (now_utc + timedelta(minutes=wait_minutes)).isoformat(),
            "createdAt": now_utc.isoformat(),
        }
        if device_id:
            entry["deviceId"] = device_id
        if source == "walk-in":
            # The provider added them at the counter, so they are here.
            # QR/app joiners are marked arrived by the provider instead;
            # a customer-side check-in would be tapped from home.
            entry["arrivedAt"] = now_utc.isoformat()
        store.create("queues", entry["id"], entry, entry)
        log.info(
            "queue.walk_in queue=%s provider=%s service=%s",
            entry["id"],
            provider["id"],
            entry["service"],
        )
        log.info(
            "queue.prediction queue=%s provider=%s predicted_wait=%s buffer=%s",
            entry["id"],
            provider["id"],
            wait_minutes,
            is_buffer,
        )
        refresh_provider_metrics(provider)
        store.put("providers", str(provider["id"]), provider, provider)
        return entry

    def parse_services(value):
        services = [item.strip() for item in value.split(",") if item.strip()]
        if len(services) > 20 or any(len(service) > 60 for service in services):
            return None
        return services

    def normalized_email(value):
        if not isinstance(value, str) or not value:
            return None
        _, parsed_email = parseaddr(value)
        if (
            len(value) > 254
            or parsed_email != value
            or "@" not in value
            or "." not in value.rsplit("@", 1)[-1]
        ):
            return None
        return value.casefold()

    def normalized_phone(value):
        if not isinstance(value, str) or not value:
            return None
        if not PHONE_INPUT.fullmatch(value) or value.count("+") > 1:
            return None
        digits = re.sub(r"\D", "", value)
        if value.startswith("+"):
            phone = "+" + digits
        elif len(digits) == 10:
            phone = "+91" + digits
        elif len(digits) == 11 and digits.startswith("0"):
            phone = "+91" + digits[1:]
        else:
            return None
        return phone if PHONE_E164.fullmatch(phone) else None

    def csrf_token():
        token = session.get("csrf_token")
        if not token:
            token = secrets.token_urlsafe(32)
            session["csrf_token"] = token
        return token

    def registration_photo_path():
        draft_id = session.get("registration_photo_draft")
        if not isinstance(draft_id, str) or not re.fullmatch(r"[a-f0-9]{32}\.jpg", draft_id):
            session.pop("registration_photo_draft", None)
            return None
        path = Path(app.config["DATA_DIR"]) / "registration_drafts" / draft_id
        if not path.is_file():
            session.pop("registration_photo_draft", None)
            return None
        return path

    def cleanup_expired_registration_photos():
        draft_dir = Path(app.config["DATA_DIR"]) / "registration_drafts"
        if not draft_dir.exists():
            return
        cutoff = time.time() - REGISTRATION_DRAFT_TTL
        for path in draft_dir.glob("*.jpg"):
            if path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)

    def clear_registration_photo_draft():
        path = registration_photo_path()
        session.pop("registration_photo_draft", None)
        if path:
            path.unlink(missing_ok=True)

    SITE_ORIGIN = "https://youarenext.in"

    # Cache-busting version for static assets: phones (Safari especially)
    # cache styles.css aggressively, so a layout fix can look "not
    # deployed" until the URL changes. Hash the asset bytes at startup.
    import hashlib as _hashlib
    _asset_hash = _hashlib.sha256()
    for _name in ("styles.css", "app.js", "i18n.js", "theme.js", "ads.js"):
        _path = Path(app.static_folder) / _name
        if _path.exists():
            _asset_hash.update(_path.read_bytes())
    ASSET_VERSION = _asset_hash.hexdigest()[:12]

    @app.context_processor
    def inject_template_state():
        return {
            "current_user": current_user(),
            "csrf_token": csrf_token,
            "site_origin": SITE_ORIGIN,
            "asset_version": ASSET_VERSION,
            "admin_authenticated": bool(app.config["ADMIN_PASSWORD"] and session.get("admin_authenticated") is True),
        }

    def render_registration(form=None, errors=None, created=False, status=200, photo_staged=False):
        return (
            render_template(
                "register.html",
                form=form or {},
                errors=errors or {},
                provider_categories=PROVIDER_CATEGORIES,
                provider_locations=PROVIDER_LOCATIONS,
                created=created,
                photo_staged=photo_staged,
            ),
            status,
        )

    def process_photo(upload):
        if not upload or not upload.filename:
            return None, None
        contents = upload.stream.read(MAX_UPLOAD_BYTES + 1)
        if len(contents) > MAX_UPLOAD_BYTES:
            return None, "Choose an image smaller than 5 MB."
        try:
            with Image.open(io.BytesIO(contents)) as image:
                if image.format not in SUPPORTED_IMAGE_FORMATS:
                    return None, "Upload a JPEG, PNG, or WebP image."
                if image.width * image.height > MAX_IMAGE_PIXELS:
                    return None, "Choose an image with dimensions under 20 megapixels."
                image.verify()
            with Image.open(io.BytesIO(contents)) as image:
                image = ImageOps.exif_transpose(image)
                image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
                if image.mode in {"RGBA", "LA"} or "transparency" in image.info:
                    foreground = image.convert("RGBA")
                    background = Image.new("RGB", foreground.size, "white")
                    background.paste(foreground, mask=foreground.getchannel("A"))
                    image = background
                else:
                    image = image.convert("RGB")
                output = io.BytesIO()
                image.save(output, format="JPEG", quality=86, optimize=True)
                return output.getvalue(), None
        except (OSError, UnidentifiedImageError, Image.DecompressionBombError):
            return None, "The selected file is not a valid supported image."

    def photo_record_id(photo_id):
        if isinstance(photo_id, str) and photo_id.endswith(".jpg"):
            return photo_id[:-4]
        return photo_id

    def save_provider_photo(provider_id, photo_id, contents):
        record = {
            "id": photo_record_id(photo_id),
            "providerId": str(provider_id),
            "data": base64.b64encode(contents).decode("ascii"),
            "contentType": "image/jpeg",
            "createdAt": datetime.now(timezone.utc).isoformat(),
        }
        index_entry = {
            "id": record["id"], "providerId": record["providerId"],
            "contentType": record["contentType"], "createdAt": record["createdAt"],
        }
        try:
            store.put("provider_photos", record["id"], record, index_entry)
            return
        except Exception:
            log.warning("Provider photo could not be saved to the database; using file storage.", exc_info=True)
        photo_path = Path(app.config["DATA_DIR"]) / "provider_photos" / photo_id
        photo_path.parent.mkdir(parents=True, exist_ok=True)
        photo_path.write_bytes(contents)

    def load_provider_photo(photo_id):
        try:
            record = store.get("provider_photos", photo_record_id(photo_id))
        except Exception:
            record = None
        if record and record.get("data"):
            try:
                return base64.b64decode(record["data"])
            except (ValueError, TypeError):
                pass
        photo_path = Path(app.config["DATA_DIR"]) / "provider_photos" / photo_id
        if photo_path.is_file():
            return photo_path.read_bytes()
        return None

    def delete_provider_photo(photo_id):
        try:
            store.delete("provider_photos", photo_record_id(photo_id))
        except Exception:
            pass
        photo_path = Path(app.config["DATA_DIR"]) / "provider_photos" / photo_id
        photo_path.unlink(missing_ok=True)

    @app.get("/media/providers/<photo_id>")
    def provider_photo(photo_id):
        if not re.fullmatch(r"[a-f0-9]{32}(\.jpg)?", photo_id):
            abort(404)
        contents = load_provider_photo(photo_id)
        if contents is None:
            abort(404)
        response = make_response(contents)
        response.mimetype = "image/jpeg"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "public, max-age=3600"
        return response

    # Branding images ship as base64 text files (the repo tooling stores
    # text only), decoded once at startup and served from memory.
    branding_assets = {}
    for asset_name in ("logo.png", "logo-icon.png", "favicon.png"):
        try:
            encoded = (Path(app.static_folder) / f"{asset_name}.b64").read_text(encoding="ascii")
            branding_assets[asset_name] = base64.b64decode(encoded)
        except (OSError, ValueError):
            app.logger.warning("Branding asset %s could not be loaded", asset_name)

    @app.get("/branding/<asset_name>")
    def branding_asset(asset_name):
        payload = branding_assets.get(asset_name)
        if payload is None:
            abort(404)
        response = make_response(payload)
        response.mimetype = "image/png"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "public, max-age=3600"
        return response

    # ---- Advertisements -------------------------------------------------
    # Ads are configured by admins, targeted by the existing provider
    # categories, and shown by one reusable client component in two
    # placements (home hero, provider dashboard under the QR code). Media
    # lives in the ad_media store collection (base64), falling back to
    # files under DATA_DIR, for the same reason provider photos do: the
    # production filesystem is ephemeral. Uploads are capped (images
    # 5 MB, videos 10 MB) so nothing large is stored.

    def parse_ad_instant(value):
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    def ad_schedule_open(ad, now):
        starts = parse_ad_instant(ad.get("startsAt"))
        if starts is not None and now < starts:
            return False
        ends = parse_ad_instant(ad.get("endsAt"))
        if ends is not None and now >= ends:
            return False
        return True

    def public_ad(ad):
        result = {
            "id": ad["id"],
            "contentType": ad.get("contentType"),
            "durationSeconds": ad.get("durationSeconds", 8),
            "categories": ad.get("categories", []),
        }
        if ad.get("contentType") == "text":
            result["textContent"] = ad.get("textContent", "")
        elif ad.get("mediaId"):
            result["mediaUrl"] = url_for("ad_media_file", media_id=ad["mediaId"])
        return result

    def eligible_ads(placement, category=None, provider=None):
        if placement == "dashboard":
            if provider is None:
                return []
            if provider.get("adsEnabled", True) is False:
                return []
            category = provider.get("category")
        try:
            all_ads = store.list("advertisements")
        except Exception:
            # If the ads tables are not ready yet, the safe behavior is
            # to show no advertisements at all.
            log.warning("Advertisement list failed; serving no ads.", exc_info=True)
            return []
        now = datetime.now(timezone.utc)
        matches = []
        for ad in all_ads:
            if ad.get("active") is not True:
                continue
            if placement not in (ad.get("placements") or []):
                continue
            if category and category not in (ad.get("categories") or []):
                continue
            if not ad_schedule_open(ad, now):
                continue
            if ad.get("contentType") in {"image", "video"} and not ad.get("mediaId"):
                continue
            if ad.get("contentType") == "text" and not (ad.get("textContent") or "").strip():
                continue
            matches.append(ad)
        matches.sort(key=lambda ad: (-(ad.get("priority") or 0), ad.get("createdAt", ""), str(ad.get("id"))))
        return matches

    def cleaned_ad_fields(source, existing=None):
        def raw(key, default=None):
            if source is not None and key in source:
                return source.get(key)
            if existing is not None:
                return existing.get(key, default)
            return default

        name = raw("name", "")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 120:
            raise ApiError(400, "Advertisement name must be 1 to 120 characters.")
        description = raw("description", "") or ""
        if not isinstance(description, str) or len(description.strip()) > 500:
            raise ApiError(400, "Description must be 500 characters or fewer.")
        content_type = raw("contentType", "")
        if content_type not in AD_CONTENT_TYPES:
            raise ApiError(400, "Choose a content type: image, video, or text.")
        text_content = raw("textContent", "") or ""
        if not isinstance(text_content, str) or len(text_content.strip()) > 500:
            raise ApiError(400, "Text content must be 500 characters or fewer.")
        if content_type == "text" and not text_content.strip():
            raise ApiError(400, "Text advertisements need text content.")
        duration = raw("durationSeconds", 8)
        if isinstance(duration, bool):
            raise ApiError(400, "Display duration must be a whole number of seconds.")
        try:
            duration = int(duration)
        except (TypeError, ValueError):
            raise ApiError(400, "Display duration must be a whole number of seconds.")
        if not 3 <= duration <= 120:
            raise ApiError(400, "Display duration must be between 3 and 120 seconds.")

        def cleaned_list(value, allowed, label):
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except ValueError:
                    value = [part.strip() for part in value.split(",") if part.strip()]
            if (
                not isinstance(value, list)
                or not value
                or any(item not in allowed for item in value)
            ):
                raise ApiError(400, label)
            return list(dict.fromkeys(value))

        categories = cleaned_list(
            raw("categories", []), PROVIDER_CATEGORIES,
            "Choose at least one valid service category.",
        )
        placements = cleaned_list(
            raw("placements", []), AD_PLACEMENTS,
            "Choose at least one placement: home or dashboard.",
        )
        starts_at = raw("startsAt") or None
        ends_at = raw("endsAt") or None
        starts = parse_ad_instant(starts_at) if starts_at else None
        ends = parse_ad_instant(ends_at) if ends_at else None
        if starts_at and starts is None:
            raise ApiError(400, "Start date is not a valid date and time.")
        if ends_at and ends is None:
            raise ApiError(400, "End date is not a valid date and time.")
        if starts and ends and ends <= starts:
            raise ApiError(400, "End date must be after the start date.")
        priority = raw("priority", 0)
        if isinstance(priority, bool):
            raise ApiError(400, "Priority must be a whole number.")
        try:
            priority = int(priority)
        except (TypeError, ValueError):
            raise ApiError(400, "Priority must be a whole number.")
        if not 0 <= priority <= 100:
            raise ApiError(400, "Priority must be between 0 and 100.")
        active = raw("active", True)
        if isinstance(active, str):
            active = active.strip().lower() in {"true", "1", "yes", "on"}
        return {
            "name": name.strip(),
            "description": description.strip(),
            "contentType": content_type,
            "textContent": text_content.strip(),
            "durationSeconds": duration,
            "categories": categories,
            "placements": placements,
            "startsAt": starts.isoformat() if starts else None,
            "endsAt": ends.isoformat() if ends else None,
            "priority": priority,
            "active": bool(active),
        }

    def process_ad_upload(upload, content_type):
        """Validate an ad media upload; returns (media dict, error)."""
        filename = upload.filename or ""
        extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if content_type == "image":
            if extension not in {"jpg", "jpeg", "png", "webp"}:
                return None, "Upload a JPG, PNG, or WebP image."
            contents = upload.stream.read(MAX_UPLOAD_BYTES + 1)
            if len(contents) > MAX_UPLOAD_BYTES:
                return None, "Choose an image smaller than 5 MB."
            try:
                with Image.open(io.BytesIO(contents)) as image:
                    image_format = image.format
                    if image_format not in SUPPORTED_IMAGE_FORMATS:
                        return None, "Upload a JPEG, PNG, or WebP image."
                    if image.width * image.height > MAX_IMAGE_PIXELS:
                        return None, "Choose an image with dimensions under 20 megapixels."
                    image.verify()
            except (OSError, UnidentifiedImageError, Image.DecompressionBombError):
                return None, "The selected file is not a valid supported image."
            mime = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}[image_format]
            return {"contents": contents, "contentType": mime, "fileName": filename, "fileSize": len(contents)}, None
        if content_type == "video":
            if extension not in {"mp4", "webm"}:
                return None, "Upload an MP4 or WebM video."
            contents = upload.stream.read(MAX_AD_VIDEO_BYTES + 1)
            if len(contents) > MAX_AD_VIDEO_BYTES:
                return None, "Choose a video smaller than 10 MB."
            if extension == "mp4" and contents[4:8] != b"ftyp":
                return None, "The selected file is not a valid MP4 video."
            if extension == "webm" and not contents.startswith(b"\x1a\x45\xdf\xa3"):
                return None, "The selected file is not a valid WebM video."
            mime = "video/mp4" if extension == "mp4" else "video/webm"
            return {"contents": contents, "contentType": mime, "fileName": filename, "fileSize": len(contents)}, None
        return None, "Text advertisements do not use a file upload."

    def save_ad_media(ad_id, contents, content_type, file_name):
        media_id = uuid.uuid4().hex
        record = {
            "id": media_id,
            "adId": str(ad_id),
            "data": base64.b64encode(contents).decode("ascii"),
            "contentType": content_type,
            "fileName": file_name,
            "fileSize": len(contents),
            "createdAt": datetime.now(timezone.utc).isoformat(),
        }
        index_entry = {
            "id": media_id, "adId": record["adId"], "contentType": content_type,
            "fileName": file_name, "fileSize": len(contents), "createdAt": record["createdAt"],
        }
        try:
            store.put("ad_media", media_id, record, index_entry)
            return media_id
        except Exception:
            log.warning("Ad media could not be saved to the database; using file storage.", exc_info=True)
        media_dir = Path(app.config["DATA_DIR"]) / "ad_media"
        media_dir.mkdir(parents=True, exist_ok=True)
        (media_dir / media_id).write_bytes(contents)
        (media_dir / f"{media_id}.json").write_text(
            json.dumps({"contentType": content_type, "fileName": file_name}), encoding="utf-8"
        )
        return media_id

    def load_ad_media(media_id):
        if not isinstance(media_id, str) or not re.fullmatch(r"[a-f0-9]{32}", media_id):
            return None, None
        try:
            record = store.get("ad_media", media_id)
        except Exception:
            record = None
        if record and record.get("data"):
            try:
                return base64.b64decode(record["data"]), record.get("contentType") or "application/octet-stream"
            except (ValueError, TypeError):
                pass
        media_dir = Path(app.config["DATA_DIR"]) / "ad_media"
        media_path = media_dir / media_id
        if media_path.is_file():
            content_type = "application/octet-stream"
            sidecar = media_dir / f"{media_id}.json"
            if sidecar.is_file():
                try:
                    content_type = json.loads(sidecar.read_text(encoding="utf-8")).get("contentType", content_type)
                except (ValueError, OSError):
                    pass
            return media_path.read_bytes(), content_type
        return None, None

    def delete_ad_media(media_id):
        if not isinstance(media_id, str) or not re.fullmatch(r"[a-f0-9]{32}", media_id):
            return
        try:
            store.delete("ad_media", media_id)
        except Exception:
            pass
        media_dir = Path(app.config["DATA_DIR"]) / "ad_media"
        (media_dir / media_id).unlink(missing_ok=True)
        (media_dir / f"{media_id}.json").unlink(missing_ok=True)

    @app.get("/media/ads/<media_id>")
    def ad_media_file(media_id):
        contents, content_type = load_ad_media(media_id)
        if contents is None:
            abort(404)
        response = send_file(
            io.BytesIO(contents), mimetype=content_type, conditional=True, max_age=3600
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/api/ads/eligible")
    def ads_eligible():
        placement = request.args.get("placement", "")
        if placement not in AD_PLACEMENTS:
            raise ApiError(400, "Placement must be home or dashboard.")
        category = request.args.get("category") or None
        if category is not None and category not in PROVIDER_CATEGORIES:
            raise ApiError(400, "Choose a valid service category.")
        provider = None
        if placement == "dashboard":
            provider_id = request.args.get("providerId", "")
            if not CLIENT_ID.fullmatch(provider_id):
                raise ApiError(400, "A valid provider ID is required.")
            provider = store.get("providers", provider_id)
            if provider is None:
                raise ApiError(404, "Provider not found.")
        ads = eligible_ads(placement, category=category, provider=provider)
        return jsonify(ads=[public_ad(ad) for ad in ads])

    @app.post("/api/ads/events")
    def ads_events():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ApiError(400, "Request body must be a JSON object.")
        if body.get("event") not in AD_EVENT_TYPES:
            raise ApiError(400, "Unknown advertisement event.")
        if body.get("placement") not in AD_PLACEMENTS:
            raise ApiError(400, "Placement must be home or dashboard.")
        ad_id = body.get("adId")
        ad = None
        if isinstance(ad_id, str) and CLIENT_ID.fullmatch(ad_id):
            try:
                ad = store.get("advertisements", ad_id)
            except Exception:
                ad = None
        if ad is None:
            raise ApiError(404, "Advertisement not found.")
        category = body.get("category")
        if category is not None and category not in PROVIDER_CATEGORIES:
            category = None
        provider_id = body.get("providerId")
        if not isinstance(provider_id, str) or not CLIENT_ID.fullmatch(provider_id):
            provider_id = None
        record = {
            "id": str(uuid.uuid4()),
            "adId": ad["id"],
            "event": body["event"],
            "placement": body["placement"],
            "category": category,
            "providerId": provider_id,
            "createdAt": datetime.now(timezone.utc).isoformat(),
        }
        try:
            store.create("ad_events", record["id"], record, record)
        except Exception:
            log.warning("Advertisement event could not be recorded.", exc_info=True)
        return "", 204

    @app.get("/api/admin/ads")
    def admin_ads_list():
        require_admin()
        status = request.args.get("status") or None
        category = request.args.get("category") or None
        content_type = request.args.get("type") or None
        ads = store.list("advertisements")
        ads.sort(key=lambda ad: (ad.get("createdAt", ""), str(ad.get("id"))), reverse=True)
        result = []
        for ad in ads:
            if status == "active" and ad.get("active") is not True:
                continue
            if status == "inactive" and ad.get("active") is True:
                continue
            if category and category not in (ad.get("categories") or []):
                continue
            if content_type and ad.get("contentType") != content_type:
                continue
            result.append(dict(ad))
        return jsonify(ads=result)

    @app.post("/api/admin/ads")
    def admin_ads_create():
        require_admin()
        source = request.form if request.form else (request.get_json(silent=True) or {})
        fields = cleaned_ad_fields(source)
        upload = request.files.get("media")
        media = None
        if fields["contentType"] in {"image", "video"}:
            if not upload or not upload.filename:
                raise ApiError(400, "Choose a media file for this advertisement.")
            media, error = process_ad_upload(upload, fields["contentType"])
            if error:
                raise ApiError(400, error)
        now = datetime.now(timezone.utc).isoformat()
        ad = {
            "id": str(uuid.uuid4()),
            **fields,
            "mediaId": None,
            "createdAt": now,
            "updatedAt": now,
        }
        store.create("advertisements", ad["id"], ad, ad)
        if media is not None:
            # The advertisement row must exist before its media: ad_media
            # references it with a foreign key, so saving media first fails
            # on Postgres and silently falls back to ephemeral file storage.
            ad["mediaId"] = save_ad_media(ad["id"], media["contents"], media["contentType"], media["fileName"])
            ad["mediaFileName"] = media["fileName"]
            ad["mediaFileSize"] = media["fileSize"]
            store.put("advertisements", ad["id"], ad, ad)
        log.info("ads.create ad=%s type=%s", ad["id"], ad["contentType"])
        return jsonify(ad=dict(ad)), 201

    @app.patch("/api/admin/ads/<ad_id>")
    def admin_ads_update(ad_id):
        require_admin()
        if not CLIENT_ID.fullmatch(ad_id or ""):
            raise ApiError(404, "Advertisement not found.")
        ad = store.get("advertisements", ad_id)
        if ad is None:
            raise ApiError(404, "Advertisement not found.")
        source = request.form if request.form else (request.get_json(silent=True) or {})
        fields = cleaned_ad_fields(source, existing=ad)
        upload = request.files.get("media")
        has_upload = bool(upload and upload.filename)
        if (
            fields["contentType"] in {"image", "video"}
            and fields["contentType"] != ad.get("contentType")
            and not has_upload
        ):
            raise ApiError(400, "Upload a media file for the new content type.")
        updated = {**ad, **fields, "updatedAt": datetime.now(timezone.utc).isoformat()}
        old_media_id = ad.get("mediaId")
        new_media_id = old_media_id
        if has_upload and fields["contentType"] in {"image", "video"}:
            media, error = process_ad_upload(upload, fields["contentType"])
            if error:
                raise ApiError(400, error)
            new_media_id = save_ad_media(ad["id"], media["contents"], media["contentType"], media["fileName"])
            updated["mediaFileName"] = media["fileName"]
            updated["mediaFileSize"] = media["fileSize"]
        if fields["contentType"] == "text":
            new_media_id = None
            updated.pop("mediaFileName", None)
            updated.pop("mediaFileSize", None)
        updated["mediaId"] = new_media_id
        store.put("advertisements", ad["id"], updated, updated)
        if old_media_id and old_media_id != new_media_id:
            delete_ad_media(old_media_id)
        log.info("ads.update ad=%s", ad["id"])
        return jsonify(ad=dict(updated))

    @app.delete("/api/admin/ads/<ad_id>")
    def admin_ads_delete(ad_id):
        require_admin()
        if not CLIENT_ID.fullmatch(ad_id or ""):
            raise ApiError(404, "Advertisement not found.")
        ad = store.get("advertisements", ad_id)
        if ad is None:
            raise ApiError(404, "Advertisement not found.")
        store.delete("advertisements", ad["id"])
        if ad.get("mediaId"):
            delete_ad_media(ad["mediaId"])
        log.info("ads.delete ad=%s", ad["id"])
        return jsonify(ok=True)

    @app.patch("/api/admin/providers/<provider_id>/ads-permission")
    def update_provider_ads_permission(provider_id):
        require_admin()
        body = request.get_json(silent=True)
        if (
            not isinstance(body, dict)
            or set(body) - {"adsEnabled"}
            or not isinstance(body.get("adsEnabled"), bool)
        ):
            raise ApiError(400, "Provide adsEnabled as true or false.")
        with store.transaction():
            store.lock_providers([provider_id])
            provider = require_provider(provider_id)
            provider["adsEnabled"] = body["adsEnabled"]
            store.put("providers", str(provider["id"]), provider, provider)
            log.info("ads.permission provider=%s enabled=%s", provider["id"], body["adsEnabled"])
            return jsonify(provider=provider)

    @app.before_request
    def initialize_data():
        seed_providers()

    @app.before_request
    def protect_mutations():
        if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
            return None
        expected = session.get("csrf_token")
        supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
        if not expected or not supplied or not secrets.compare_digest(expected, supplied):
            if request.path.startswith("/api/"):
                return jsonify(error="The request token is missing or invalid. Refresh and retry."), 400
            if request.endpoint == "login":
                return render_template("login.html", error="The page expired. Refresh and try again."), 400
            if request.endpoint == "register":
                return render_registration(
                    errors={"form": "The page expired. Refresh and try again."},
                    status=400,
                    photo_staged=registration_photo_path() is not None,
                )
            abort(400, description="The request token is missing or invalid. Refresh and try again.")
        return None

    @app.errorhandler(ApiError)
    def handle_api_error(error):
        log.log(
            logging.WARNING if error.status >= 500 else logging.INFO,
            "api error status=%s method=%s path=%s message=%s",
            error.status,
            request.method,
            request.path,
            error,
        )
        return jsonify(error=str(error)), error.status

    @app.errorhandler(500)
    def handle_unexpected_error(error):
        log.error("unhandled error method=%s path=%s", request.method, request.path, exc_info=error)
        return jsonify(error="Something went wrong. Please try again."), 500

    @app.errorhandler(413)
    def request_too_large(_error):
        if request.endpoint == "register":
            return render_registration(
                {},
                {"photo": "The registration upload is too large; images must be under 5 MB."},
                status=413,
                photo_staged=registration_photo_path() is not None,
            )
        return jsonify(error="Request body is too large."), 413

    @app.get("/")
    def home():
        with store.transaction():
            for raw_provider in store.list("providers"):
                store.lock_providers([str(raw_provider["id"])])
                fresh = store.get("providers", str(raw_provider["id"]))
                if fresh and apply_day_rollover(fresh):
                    fresh = refresh_provider_metrics(fresh)
                    store.put("providers", str(fresh["id"]), fresh, fresh)
        all_providers = [provider_with_contact(provider) for provider in store.list("providers")]
        providers = [
            provider for provider in all_providers
            if provider_approval_status(provider) == "approved"
            and not provider_is_private(provider)
        ]
        for listed in providers:
            listed["hours"] = provider_display_hours(listed)
            refresh_provider_metrics(listed)
        my_queues = []
        reviewable_visits = []
        queue_history = {"completed": [], "removed": [], "dequeued": []}
        user = current_user()
        if user:
            providers_by_id = {str(provider["id"]): provider for provider in all_providers}
            for entry in store.list("queues"):
                if entry.get("customerId") != user["id"] or entry.get("status") not in {"waiting", "serving"}:
                    continue
                provider_for_queue = providers_by_id.get(str(entry["providerId"]))
                if not provider_for_queue:
                    continue
                active = active_provider_queues(entry["providerId"])
                position = next((index for index, item in enumerate(active) if item["id"] == entry["id"]), None)
                wait = total_wait_minutes(provider_for_queue, active[:position]) if position is not None else 0
                my_queues.append({
                    "queue": {**entry, "wait": wait},
                    "provider": provider_for_queue,
                    "position": "Now" if entry.get("status") == "serving" else ((position + 1) if position is not None else "—"),
                    "wait": wait,
                    "buffer": bool(entry.get("buffer")),
                    "predictedTurnLabel": format_local_time(
                        provider_for_queue, datetime.now(timezone.utc) + timedelta(minutes=wait)
                    ) if entry.get("status") == "waiting" else None,
                })
            my_queues.sort(key=lambda item: item["queue"].get("createdAt", ""))
            reviews_by_visit = {
                str(review.get("visitId")): review
                for review in all_customer_reviews()
                if str(review.get("customerId")) == str(user["id"])
            }
            completed = [
                entry
                for entry in store.list("queues")
                if entry.get("customerId") == user["id"]
                and entry.get("status") == "completed"
                and not entry.get("reviewDismissed")
            ]
            completed.sort(
                key=lambda entry: entry.get("completedAt") or entry.get("createdAt", ""),
                reverse=True,
            )
            for entry in completed[:5]:
                provider_for_queue = providers_by_id.get(str(entry["providerId"]))
                if not provider_for_queue:
                    continue
                reviewable_visits.append({
                    "queue": entry,
                    "provider": provider_for_queue,
                    "review": reviews_by_visit.get(str(entry["id"])),
                })
            history_entries = [
                entry
                for entry in store.list("queues")
                if entry.get("customerId") == user["id"]
                and entry.get("status") in {"completed", "no_show"}
            ]
            history_entries.sort(
                key=lambda entry: entry.get("endedAt")
                or entry.get("completedAt")
                or entry.get("removedAt")
                or entry.get("createdAt", ""),
                reverse=True,
            )
            for entry in history_entries:
                provider_for_queue = providers_by_id.get(str(entry["providerId"]))
                if not provider_for_queue:
                    continue
                if entry.get("status") == "completed":
                    bucket, label = "completed", "VISIT COMPLETED"
                    stamp = entry.get("completedAt")
                elif entry.get("removeReason") == "removed":
                    bucket, label = "removed", "REMOVED BY THE SHOP"
                    stamp = entry.get("removedAt") or entry.get("endedAt")
                elif entry.get("removeReason") == "day_end":
                    bucket, label = "dequeued", "DEQUEUED (DAY ENDED)"
                    stamp = entry.get("removedAt") or entry.get("endedAt")
                else:
                    bucket, label = "dequeued", "DEQUEUED (NO-SHOW)"
                    stamp = entry.get("removedAt") or entry.get("endedAt")
                if len(queue_history[bucket]) >= 20:
                    continue
                date_label = None
                stamp = stamp or entry.get("createdAt")
                if stamp:
                    try:
                        moment = datetime.fromisoformat(stamp)
                        date_label = (
                            f"{provider_local_now(provider_for_queue, moment).strftime('%d %b %Y')}"
                            f" · {format_local_time(provider_for_queue, moment)}"
                        )
                    except (TypeError, ValueError):
                        date_label = None
                queue_history[bucket].append({
                    "queue": entry,
                    "provider": provider_for_queue,
                    "label": label,
                    "dateLabel": date_label,
                })
        joined_ids = {str(item["queue"]["providerId"]) for item in my_queues}
        view = request.args.get("view", "customer")
        if view not in {"customer", "provider", "admin"}:
            view = "customer"
        if view == "admin":
            if not app.config["ADMIN_PASSWORD"]:
                return render_template("admin_login.html", error="Admin access is not configured. Set SMARTQUEUE_ADMIN_PASSWORD and restart the app."), 503
            if session.get("admin_authenticated") is not True:
                return redirect(url_for("admin_login"))
        provider = None
        provider_queue = []
        if view == "provider":
            user = current_user()
            if not user:
                return redirect(url_for("login"))

            provider_id = user.get("providerId")
            provider = store.get("providers", str(provider_id)) if provider_id else None
            if not provider or str(provider.get("ownerId")) != user["id"]:
                session.clear()
                return redirect(url_for("login"))
            provider = provider_with_contact(provider)
            provider["approvalStatus"] = provider_approval_status(provider)
            with store.transaction():
                store.lock_providers([provider["id"]])
                fresh_provider = store.get("providers", str(provider["id"]))
                if fresh_provider is not None and apply_late_demotions(fresh_provider):
                    refresh_provider_metrics(fresh_provider)
                    store.put("providers", str(fresh_provider["id"]), fresh_provider, fresh_provider)
            provider_queue = provider_queue_view(provider)
            serving_slots_full = (
                sum(1 for entry in provider_queue if entry.get("status") == "serving")
                >= provider_staff_limit(provider)
            )
            provider = refresh_provider_metrics(provider)
        if view == "admin":
            for item in all_providers:
                item["approvalStatus"] = provider_approval_status(item)
                item["hours"] = provider_display_hours(item)
        return render_template(
            "index.html",
            providers=providers,
            my_queues=my_queues,
            reviewable_visits=reviewable_visits,
            queue_history=queue_history,
            joined_ids=joined_ids,
            view=view,
            provider=provider,
            provider_readiness=provider_readiness(provider) if view == "provider" and provider else None,
            provider_week=provider_week_summary(provider) if view == "provider" and provider else None,
            provider_queue=provider_queue,
            serving_slots_full=serving_slots_full if view == "provider" else False,
            admin_providers=all_providers if view == "admin" else [],
            provider_categories=PROVIDER_CATEGORIES,
            provider_locations=PROVIDER_LOCATIONS,
            weekday_codes=WEEKDAY_CODES,
            provider_timezones=PROVIDER_TIMEZONES,
            favorite_ids={str(item) for item in user.get("favoriteProviderIds", [])} if user else set(),
        )

    # Public landing pages written for real searches (salon/clinic/shop
    # owners looking for a queue system). These are crawlable and listed
    # in the sitemap — the opposite of the robots.txt block list.
    def seo_page_schema(page):
        return {
            "@context": "https://schema.org",
            "@graph": [
                {
                    "@type": "SoftwareApplication",
                    "name": "YouAreNext",
                    "applicationCategory": "BusinessApplication",
                    "operatingSystem": "Web",
                    "url": f"{SITE_ORIGIN}/{page['slug']}",
                    "description": page["description"],
                    "offers": {"@type": "Offer", "price": "0", "priceCurrency": "INR"},
                },
                {
                    "@type": "FAQPage",
                    "mainEntity": [
                        {
                            "@type": "Question",
                            "name": item["question"],
                            "acceptedAnswer": {"@type": "Answer", "text": item["answer"]},
                        }
                        for item in page["faqs"]
                    ],
                },
            ],
        }

    SEO_PAGES = {
        "queue-for-salons": {
            "slug": "queue-for-salons",
            "lang": "en",
            "title": "Salon Queue Management App — QR Token System for Salons | YouAreNext",
            "description": "YouAreNext is a free smart queue for salons in India. Customers scan a QR code, get a token number and live wait time — no sign-up, no standing in line. Start your salon queue in minutes.",
            "eyebrow": "SMART QUEUE FOR SALONS",
            "heading": "Your salon queue, without the waiting crowd.",
            "intro": "You are next — that is what every customer wants to hear. YouAreNext gives your salon a smart queue: customers scan the QR code at your counter, join in seconds with no sign-up, and watch their token number and wait time on their phone. They arrive when their turn is near, and your chairs stay full without a crowd at the door.",
            "cta_primary": "Start your salon queue — free",
            "cta_secondary": "See how it works",
            "sections": [
                {
                    "heading": "How the salon queue works",
                    "paragraphs": [
                        "Print your QR poster and put it at the counter. A customer scans it, picks a service — haircut, beard, facial — and joins the queue. No app download, no account, no form. They get a daily token number and a private link showing their place, people ahead, and estimated wait.",
                        "From your dashboard you see the whole line: who is waiting, who has arrived, and who is being served. Tap Start next when a chair frees up. Walk-in customers without a phone are added by you in one tap and get a token number too.",
                    ],
                    "bullets": [
                        {"title": "Service-wise wait times", "text": "a 10-minute beard trim and a 45-minute facial are estimated separately, using your real service times."},
                        {"title": "Multiple chairs", "text": "set your staff count and the queue serves customers in parallel, one per chair."},
                        {"title": "Mark arrived check-in", "text": "when a customer reaches the salon, mark them arrived so they are never moved back for being late."},
                    ],
                },
                {
                    "heading": "Fair for customers who arrive late",
                    "paragraphs": [
                        "Every salon knows the problem: a customer books their place, disappears, and returns after their turn expecting to jump ahead. With YouAreNext, if a customer's turn passes by more than twice their service time and they have not checked in, they move to the end of the queue automatically. When they do show up, you can move them up again — but only with a reason you select, and every such move is logged in your reports. No arguments, no favouritism accusations: the rule is the same for everyone.",
                    ],
                    "bullets": [],
                },
                {
                    "heading": "Know how your salon is doing",
                    "paragraphs": [
                        "Your dashboard shows a simple weekly summary: customers served, QR scans, joins, reviews, and the standing-in-line time your customers avoided. Share it on WhatsApp in one tap — happy customers and a visible, organised salon bring the next customers.",
                    ],
                    "bullets": [],
                },
            ],
            "faq_heading": "Salon queue questions",
            "faqs": [
                {"question": "Is YouAreNext free for salons?", "answer": "Yes. YouAreNext is free for businesses to use today — create your salon listing, print the QR poster, and start taking queue joins without any payment or hardware."},
                {"question": "Do my customers need to download an app or sign up?", "answer": "No. Customers scan the QR code at your counter and join in seconds with zero required fields. They get a token number and a private link to watch their turn."},
                {"question": "What if a customer does not have a smartphone?", "answer": "Add them from your dashboard as a walk-in in one tap. They get a token number like everyone else and wait their turn in the same fair queue."},
                {"question": "We have three chairs. Can the queue handle that?", "answer": "Yes. Set your staff count to three and the smart queue serves three customers in parallel, with wait estimates divided across your chairs."},
                {"question": "What happens when a customer is late?", "answer": "If their turn passes by more than twice their service time and they have not been marked arrived, they move to the end of the queue automatically. You can move them up when they arrive, with a logged reason."},
            ],
            "related_heading": "Also on YouAreNext",
            "related": [
                {"slug": "queue-for-clinics", "label": "Queue management for clinics"},
                {"slug": "queue-for-shops", "label": "Business queue for shops and counters"},
                {"slug": "hi/queue-management", "label": "हिंदी में जानकारी — दुकान के लिए कतार ऐप"},
            ],
            "how_to_use_label": "How to use YouAreNext",
            "contact_label": "Contact us",
        },
        "queue-for-clinics": {
            "slug": "queue-for-clinics",
            "lang": "en",
            "title": "Clinic Queue Management — Patient Token System | YouAreNext",
            "description": "YouAreNext gives clinics in India a free patient queue and token system. Patients join by QR code with no sign-up, see their token and wait time, and check in at reception. Less crowding, calmer waiting rooms.",
            "eyebrow": "PATIENT QUEUE FOR CLINICS",
            "heading": "A calmer waiting room, one token at a time.",
            "intro": "Crowded waiting rooms help nobody — not patients, not your staff. YouAreNext is a smart queue for clinics: patients scan the QR code at reception, take a token number, and follow their turn on their phone. They can wait outside, in their car, or at the tea stall nearby, and come in when they are next.",
            "cta_primary": "Start your clinic queue — free",
            "cta_secondary": "See how it works",
            "sections": [
                {
                    "heading": "How the patient queue works",
                    "paragraphs": [
                        "Put the QR poster at reception. A patient scans it, chooses the service, and joins the queue in seconds — no app, no account, no paperwork. They receive a daily token number and a private link with their position and estimated wait.",
                        "Reception sees the full line on one dashboard: waiting, arrived, and in-consultation patients. Mark patients arrived when they reach the clinic, start the next consultation with one tap, and add walk-in patients who have no phone just as easily.",
                    ],
                    "bullets": [
                        {"title": "Check-in at reception", "text": "only staff can mark a patient arrived, so nobody can claim to be present from home."},
                        {"title": "Multiple doctors or rooms", "text": "set your staff count and patients are called in parallel across rooms."},
                        {"title": "Buffer waitlist", "text": "when the day is full, extra patients join a buffer list and are fitted in only if time opens up."},
                    ],
                },
                {
                    "heading": "Late patients, handled fairly",
                    "paragraphs": [
                        "If a patient's turn passes by more than twice their consultation time and they have not checked in, they move to the end of the queue automatically — patients who arrived on time are not kept waiting. When the late patient arrives, reception can move them up with a selected reason, such as a medical priority or a genuine delay, and the decision is recorded in the reports. That audit trail protects your staff when anyone questions the order.",
                    ],
                    "bullets": [],
                },
                {
                    "heading": "Reports your clinic can use",
                    "paragraphs": [
                        "See patients served, joins by QR, walk-ins, reviews, and every queue change with its justification. The weekly summary shows whether waiting is actually going down — and can be shared with your team on WhatsApp.",
                    ],
                    "bullets": [],
                },
            ],
            "faq_heading": "Clinic queue questions",
            "faqs": [
                {"question": "Is YouAreNext free for clinics?", "answer": "Yes. Clinics can create a listing, print the QR poster, and run their patient queue for free today — no hardware and no payment needed to start."},
                {"question": "Do patients need an app or an account?", "answer": "No. Patients scan the QR code at reception and join with zero required fields. They get a token number and a private status link; name and phone are optional."},
                {"question": "Can senior citizens or urgent patients be prioritised?", "answer": "Yes. Staff can move any patient up the queue, but a reason is mandatory — for example senior citizen / medical — and the move is logged in Reports for full transparency."},
                {"question": "What if a patient arrives after their turn?", "answer": "If they are late by more than twice their consultation time and have not checked in, they move to the end automatically. Reception can move them up on arrival with a logged reason."},
                {"question": "Does it work for a single-doctor clinic?", "answer": "Yes. The queue works for one doctor or many rooms — set your staff count and wait estimates adjust automatically."},
            ],
            "related_heading": "Also on YouAreNext",
            "related": [
                {"slug": "queue-for-salons", "label": "Queue management for salons"},
                {"slug": "queue-for-shops", "label": "Business queue for shops and counters"},
                {"slug": "hi/queue-management", "label": "हिंदी में जानकारी — दुकान के लिए कतार ऐप"},
            ],
            "how_to_use_label": "How to use YouAreNext",
            "contact_label": "Contact us",
        },
        "queue-for-shops": {
            "slug": "queue-for-shops",
            "lang": "en",
            "title": "Business Queue Management for Shops & Counters | YouAreNext",
            "description": "YouAreNext is a free business queue and provider queue system for shops, service counters and small businesses in India. Customers join by QR code, get a token and live wait time — no sign-up needed.",
            "eyebrow": "BUSINESS QUEUE FOR SHOPS",
            "heading": "A provider queue your customers will thank you for.",
            "intro": "Whether you run a repair counter, a service center, a bakery, or a banquet office, standing in line is the part customers remember. YouAreNext turns your business queue into a smart queue: customers scan your QR code, join in seconds with no sign-up, and watch their token move from anywhere. You serve them in fair order, and nobody has to crowd your counter.",
            "cta_primary": "Start your business queue — free",
            "cta_secondary": "See how it works",
            "sections": [
                {
                    "heading": "How the business queue works",
                    "paragraphs": [
                        "Create your business listing in minutes — your QR code and walk-in queue work immediately, even before your listing is approved for public discovery. Print the poster for your counter, or share your join link on WhatsApp.",
                        "Customers join with zero required fields and get a daily token number plus a private status link. Your dashboard shows the live line: waiting, arrived, and being served. Add walk-ins in one tap, pause or freeze the queue when you need to, and close for the day cleanly at night.",
                    ],
                    "bullets": [
                        {"title": "No hardware, no app for customers", "text": "a printed QR poster and any phone browser are enough."},
                        {"title": "Fair order, always", "text": "late customers move to the end automatically; staff upgrades need a logged reason."},
                        {"title": "Reviews built in", "text": "customers rate completed visits, and your best reviews show on your dashboard."},
                    ],
                },
                {
                    "heading": "Built for small businesses in India",
                    "paragraphs": [
                        "YouAreNext is made for local businesses getting ready for the future: Hindi and English interface, WhatsApp sharing, printable QR posters, and wait estimates that learn your real service times. The weekly summary shows customers served, QR joins, and minutes of standing in line your customers avoided — proof your queue is working, ready to share.",
                    ],
                    "bullets": [],
                },
            ],
            "faq_heading": "Business queue questions",
            "faqs": [
                {"question": "What is a smart queue?", "answer": "A smart queue replaces standing in line with a digital token. Customers join from their phone, see their position and estimated wait live, and arrive when their turn is near — while the business serves everyone in fair order from one dashboard."},
                {"question": "Is YouAreNext free for businesses?", "answer": "Yes. Businesses can create a listing and run their queue for free today. Your QR code and walk-ins work immediately after sign-up."},
                {"question": "Do customers need to create an account to join?", "answer": "No. Joining takes seconds with zero required fields — customers scan the QR code, pick a service, and get a token number with a private status link."},
                {"question": "Can I share my queue link on WhatsApp?", "answer": "Yes. Your dashboard has a ready-made WhatsApp invite in English and Hindi, plus copy-link, share, and print-poster options."},
                {"question": "What if someone tries to jump the queue?", "answer": "The order is controlled by the system. Late customers move to the end automatically, and any staff move up or down requires a reason that is saved in Reports."},
            ],
            "related_heading": "Also on YouAreNext",
            "related": [
                {"slug": "queue-for-salons", "label": "Queue management for salons"},
                {"slug": "queue-for-clinics", "label": "Queue management for clinics"},
                {"slug": "hi/queue-management", "label": "हिंदी में जानकारी — दुकान के लिए कतार ऐप"},
            ],
            "how_to_use_label": "How to use YouAreNext",
            "contact_label": "Contact us",
        },
        "hi/queue-management": {
            "slug": "hi/queue-management",
            "lang": "hi",
            "title": "दुकान के लिए कतार ऐप — स्मार्ट क्यू मैनेजमेंट | YouAreNext",
            "description": "YouAreNext भारत के सैलून, क्लीनिक और दुकानों के लिए मुफ़्त स्मार्ट कतार ऐप है। ग्राहक QR कोड स्कैन करके बिना साइन-अप टोकन नंबर लेते हैं और अपनी बारी फोन पर देखते हैं। लाइन में खड़े होने की झंझट खत्म।",
            "eyebrow": "स्मार्ट कतार — YouAreNext",
            "heading": "लाइन में खड़े हुए बिना, आपकी बारी पक्की।",
            "intro": "\"आपकी बारी है\" — यही सुनना हर ग्राहक चाहता है। YouAreNext आपकी दुकान, सैलून या क्लीनिक के लिए स्मार्ट कतार बनाता है: ग्राहक काउंटर पर लगा QR कोड स्कैन करता है, बिना साइन-अप कुछ सेकंड में कतार में शामिल होता है, और टोकन नंबर व प्रतीक्षा समय अपने फोन पर देखता है। बारी आने पर वह दुकान पहुँचता है — भीड़ भी नहीं, इंतज़ार भी नहीं।",
            "cta_primary": "अपनी दुकान की कतार शुरू करें — मुफ़्त",
            "cta_secondary": "यह कैसे काम करता है",
            "sections": [
                {
                    "heading": "कतार कैसे काम करती है",
                    "paragraphs": [
                        "अपना QR पोस्टर छापकर काउंटर पर लगाएँ। ग्राहक उसे स्कैन करके सेवा चुनता है और कतार में शामिल हो जाता है — कोई ऐप डाउनलोड नहीं, कोई अकाउंट नहीं, कोई लंबा फ़ॉर्म नहीं। उसे दिन का टोकन नंबर और एक निजी लिंक मिलता है, जिस पर उसकी जगह, आगे कितने लोग हैं और कितना समय लगेगा, सब दिखता है।",
                        "आपके डैशबोर्ड पर पूरी कतार दिखती है: कौन प्रतीक्षा कर रहा है, कौन आ गया है, किसकी सेवा चल रही है। कुर्सी खाली होते ही \"अगला शुरू करें\" दबाएँ। बिना फोन वाले ग्राहक को आप एक टैप में वॉक-इन के रूप में जोड़ सकते हैं, उन्हें भी टोकन नंबर मिलेगा।",
                    ],
                    "bullets": [
                        {"title": "आगमन चेक-इन", "text": "ग्राहक दुकान पहुँचे तो आप \"आया हुआ चिह्नित करें\" दबाते हैं — चेक-इन सिर्फ़ दुकान की तरफ से होता है, इसलिए घर बैठे कोई झूठा दावा नहीं कर सकता।"},
                        {"title": "देर से आने वालों के लिए न्याय", "text": "जिसकी बारी सेवा-समय के दोगुने से ज़्यादा निकल जाए और चेक-इन न हुआ हो, वह अपने-आप कतार के अंत में चला जाता है। आने पर आप कारण दर्ज करके उसे आगे बढ़ा सकते हैं।"},
                        {"title": "WhatsApp पर साझा करें", "text": "आपकी कतार का लिंक हिंदी-अंग्रेज़ी संदेश के साथ WhatsApp पर भेजने के लिए तैयार मिलता है।"},
                    ],
                },
                {
                    "heading": "छोटे व्यवसायों के लिए बनाया गया",
                    "paragraphs": [
                        "YouAreNext भारत के स्थानीय व्यवसायों को भविष्य के लिए तैयार करने और लोगों का समय बचाने के लिए बनाया गया है। हिंदी-अंग्रेज़ी इंटरफ़ेस, छपने योग्य QR पोस्टर, और आपकी असली सेवा-समय से सीखने वाले प्रतीक्षा अनुमान — बिना किसी हार्डवेयर के। साप्ताहिक सारांश में दिखता है कि कितने ग्राहकों को सेवा दी, कितने QR से शामिल हुए, और ग्राहकों के कितने मिनट लाइन में खड़े होने से बचे।",
                    ],
                    "bullets": [],
                },
            ],
            "faq_heading": "अक्सर पूछे जाने वाले प्रश्न",
            "faqs": [
                {"question": "क्या YouAreNext दुकानों के लिए मुफ़्त है?", "answer": "हाँ। आज व्यवसाय मुफ़्त में अपनी लिस्टिंग बनाकर कतार चला सकते हैं। साइन-अप के तुरंत बाद आपका QR कोड और वॉक-इन काम करने लगते हैं।"},
                {"question": "क्या ग्राहकों को ऐप डाउनलोड या साइन-अप करना होगा?", "answer": "नहीं। ग्राहक QR कोड स्कैन करके बिना किसी ज़रूरी जानकारी के कुछ सेकंड में कतार में शामिल होता है और टोकन नंबर व निजी लिंक पाता है।"},
                {"question": "ग्राहक देर से आए तो क्या होगा?", "answer": "यदि उसकी बारी सेवा-समय के दोगुने से ज़्यादा निकल गई हो और चेक-इन न हुआ हो, तो वह अपने-आप कतार के अंत में चला जाता है। दुकान आने पर आप कारण दर्ज करके उसे आगे बढ़ा सकते हैं।"},
                {"question": "क्या यह सैलून और क्लीनिक दोनों के लिए है?", "answer": "हाँ। सैलून, क्लीनिक, दुकानें और सर्विस काउंटर — जहाँ भी ग्राहक बारी का इंतज़ार करते हैं, वहाँ स्मार्ट कतार काम करती है।"},
            ],
            "related_heading": "YouAreNext पर और देखें",
            "related": [
                {"slug": "queue-for-salons", "label": "Queue management for salons"},
                {"slug": "queue-for-clinics", "label": "Queue management for clinics"},
                {"slug": "queue-for-shops", "label": "Business queue for shops"},
            ],
            "how_to_use_label": "YouAreNext कैसे इस्तेमाल करें",
            "contact_label": "संपर्क करें",
        },
    }

    @app.get("/queue-for-salons")
    @app.get("/queue-for-clinics")
    @app.get("/queue-for-shops")
    @app.get("/hi/queue-management")
    def seo_landing_page():
        slug = request.path.strip("/")
        page = dict(SEO_PAGES[slug])
        page["schema"] = seo_page_schema(page)
        return render_template("landing.html", page=page)

    @app.get("/how-to-use")
    def how_to_use():
        return render_template("how_to_use.html")

    def all_contact_inquiries():
        # Defensive like customer reviews: before migration 008 runs, the
        # table does not exist — treat that as "no inquiries yet" instead
        # of breaking the admin page.
        try:
            return store.list("contact_inquiries")
        except Exception:
            log.warning("contact_inquiries unavailable; returning none")
            return []

    @app.route("/contact", methods=["GET", "POST"])
    def contact():
        if request.method == "GET":
            return render_template("contact.html", form={}, errors={}, sent=False)
        form = {
            "name": request.form.get("name", "").strip(),
            "email": request.form.get("email", "").strip(),
            "phone": request.form.get("phone", "").strip(),
            "message": request.form.get("message", "").strip(),
        }
        if request.form.get("website", "").strip():
            # Honeypot: real visitors never see or fill this field, so a
            # value here means a bot. Pretend success and store nothing.
            return render_template("contact.html", form={}, errors={}, sent=True)
        errors = {}
        if not 2 <= len(form["name"]) <= 80:
            errors["name"] = "Enter your name."
        email = normalized_email(form["email"]) if form["email"] else None
        if form["email"] and not email:
            errors["email"] = "Enter a valid email address."
        phone = normalized_phone(form["phone"]) if form["phone"] else None
        if form["phone"] and not phone:
            errors["phone"] = "Enter a valid phone number."
        if not email and not phone and "email" not in errors and "phone" not in errors:
            errors["contact"] = "Enter an email address, a phone number, or both — so we can reply."
        if not 5 <= len(form["message"]) <= 2000:
            errors["message"] = "Write a message of at least 5 characters."
        if errors:
            return render_template("contact.html", form=form, errors=errors, sent=False), 400
        inquiry = {
            "id": str(uuid.uuid4()),
            "name": form["name"],
            "email": email,
            "phone": phone,
            "message": form["message"],
            "createdAt": datetime.now(timezone.utc).isoformat(),
        }
        try:
            store.create("contact_inquiries", inquiry["id"], inquiry, inquiry)
        except Exception:
            log.warning("contact inquiry could not be stored", exc_info=True)
            return render_template(
                "contact.html",
                form=form,
                errors={"form": "We could not send your message just now. Please email us at info@youarenext.in instead."},
                sent=False,
            ), 503
        log.info("contact.inquiry id=%s", inquiry["id"])
        return render_template("contact.html", form={}, errors={}, sent=True)

    @app.get("/api/admin/contact-inquiries")
    def admin_contact_inquiries():
        require_admin()
        inquiries = sorted(
            all_contact_inquiries(),
            key=lambda item: item.get("createdAt") or "",
            reverse=True,
        )[:100]
        return jsonify(inquiries=[
            {
                "id": str(item["id"]),
                "name": item.get("name") or "",
                "email": item.get("email"),
                "phone": item.get("phone"),
                "message": item.get("message") or "",
                "createdAt": item.get("createdAt"),
            }
            for item in inquiries
        ])

    @app.delete("/api/admin/contact-inquiries/<inquiry_id>")
    def admin_contact_inquiry_delete(inquiry_id):
        require_admin()
        if not CLIENT_ID.fullmatch(inquiry_id or ""):
            raise ApiError(404, "Inquiry not found.")
        try:
            inquiry = store.get("contact_inquiries", inquiry_id)
        except Exception:
            inquiry = None
        if inquiry is None:
            raise ApiError(404, "Inquiry not found.")
        store.delete("contact_inquiries", inquiry["id"])
        log.info("contact.inquiry.delete id=%s", inquiry["id"])
        return jsonify(ok=True)

    @app.get("/privacy-terms")
    def privacy_terms():
        return render_template("privacy_terms.html")

    @app.get("/robots.txt")
    def robots_txt():
        body = (
            "User-agent: *\n"
            "Allow: /\n"
            "Disallow: /admin\n"
            "Disallow: /api/\n"
            "Disallow: /login\n"
            "Disallow: /register\n"
            "Disallow: /reset-password\n"
            "Disallow: /profile\n"
            "Disallow: /add-business\n"
            "\n"
            f"Sitemap: {SITE_ORIGIN}/sitemap.xml\n"
        )
        response = make_response(body)
        response.mimetype = "text/plain"
        return response

    @app.get("/sitemap.xml")
    def sitemap_xml():
        # Platform pages only for now: every current provider is sample
        # data, so provider walk-in pages stay out of the sitemap until
        # real providers launch.
        pages = ["/", "/how-to-use", "/queue-for-salons", "/queue-for-clinics", "/queue-for-shops", "/hi/queue-management", "/contact", "/privacy-terms"]
        urls = "".join(
            f"<url><loc>{SITE_ORIGIN}{path}</loc></url>" for path in pages
        )
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"{urls}</urlset>"
        )
        response = make_response(body)
        response.mimetype = "application/xml"
        return response

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "GET":
            return render_template("login.html", error=None)
        identifier = request.form.get("identifier", "").strip()
        email_identifier = identifier.casefold()
        phone_identifier = normalized_phone(identifier) or ""
        user = next(
            (item for item in store.list("users")
             if (email_identifier and (item.get("email") or "").casefold() == email_identifier)
             or (phone_identifier and item.get("phone") == phone_identifier)),
            None,
        )
        record = store.get("users", user["id"]) if user else None
        if not record or not check_password_hash(record.get("passwordHash", ""), request.form.get("password", "")):
            log.info("auth.login_failed")
            return render_template("login.html", error="Email/phone or password is incorrect."), 401
        session.clear()
        session["user_id"] = record["id"]
        log.info("auth.login user=%s role=%s", record["id"], record["role"])
        session["csrf_token"] = secrets.token_urlsafe(32)
        destination = url_for("home", view="provider") if record["role"] == "provider" else url_for("home")
        return redirect(destination, code=303)

    @app.route("/reset-password", methods=["GET", "POST"])
    def reset_password():
        if request.method == "GET":
            return render_template("reset_password.html", error=None, success=False)

        identifier = request.form.get("identifier", "").strip()
        old_password = request.form.get("old_password", "")
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        form = {"identifier": identifier}
        if not identifier:
            return render_template(
                "reset_password.html",
                error="Enter the email address or phone number on your account.",
                success=False,
                form=form,
            ), 400
        if len(password) < 10 or len(password) > 128:
            return render_template(
                "reset_password.html",
                error="Use a password between 10 and 128 characters.",
                success=False,
                form=form,
            ), 400
        if password != confirm_password:
            return render_template(
                "reset_password.html",
                error="The passwords do not match.",
                success=False,
                form=form,
            ), 400

        # The current password is the proof of ownership: the account is
        # found by email or phone, and the new password is set only when
        # the current one checks out.
        email_identifier = identifier.casefold()
        phone_identifier = normalized_phone(identifier) or ""
        account_index = next(
            (
                account for account in store.list("users")
                if (account.get("email") or "").casefold() == email_identifier
                or (phone_identifier and account.get("phone") == phone_identifier)
            ),
            None,
        )
        account = store.get("users", account_index["id"]) if account_index else None
        if not account or not check_password_hash(account.get("passwordHash", ""), old_password):
            log.info("auth.password_reset_failed")
            return render_template(
                "reset_password.html",
                error="Email/phone or current password is incorrect.",
                success=False,
                form=form,
            ), 401

        with store.transaction():
            account["passwordHash"] = generate_password_hash(password)
            public_account = {
                key: value for key, value in account.items()
                if key != "passwordHash"
            }
            store.put("users", account["id"], account, public_account)
        log.info("auth.password_reset user=%s", account["id"])
        return render_template("reset_password.html", error=None, success=True)

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("home"), code=303)

    @app.route("/admin/login", methods=["GET", "POST"])
    def admin_login():
        if not app.config["ADMIN_PASSWORD"]:
            return render_template(
                "admin_login.html",
                error="Admin access is not configured. Set SMARTQUEUE_ADMIN_PASSWORD and restart the app.",
            ), 503
        if request.method == "GET":
            return render_template("admin_login.html", error=None)
        supplied = request.form.get("password", "")
        if not secrets.compare_digest(supplied, app.config["ADMIN_PASSWORD"]):
            return render_template("admin_login.html", error="Administrator password is incorrect."), 401
        session.clear()
        session["admin_authenticated"] = True
        session["csrf_token"] = secrets.token_urlsafe(32)
        return redirect(url_for("home", view="admin"), code=303)

    def build_provider_listing(owner_id, fields, services, contact_email, contact_phone, photo_id=None):
        """A fresh provider listing (pending approval) for an account.
        Shared by provider registration and the signed-in add-business flow."""
        providers = store.list("providers")
        provider_id = (
            str(uuid.uuid4())
            if app.config["POSTGRES_ENABLED"]
            else str(max((int(item["id"]) for item in providers), default=0) + 1)
        )
        accent, icon = PROVIDER_CATEGORIES[fields["category"]]
        provider = {
            "id": provider_id if app.config["POSTGRES_ENABLED"] else int(provider_id),
            "ownerId": owner_id,
            "name": fields["business_name"],
            "category": fields["category"],
            "description": "",
            "address": fields["address"],
            "country": fields["country"],
            "state": fields["state"],
            "city": fields["city"],
            "postalCode": fields["postal_code"],
            "operationDays": [],
            "distance": "New listing",
            "wait": 0,
            "people": 0,
            "serviceDuration": 15,
            "rating": "New",
            "reviews": 0,
            "status": "Open",
            "hours": "Hours not set",
            "timezone": DEFAULT_PROVIDER_TIMEZONE,
            "bufferMinutes": 60,
            "carryForwardQueue": False,
            "staffCount": 1,
            "privateListing": False,
            "queueFrozen": False,
            "accent": accent,
            "icon": icon,
            "services": services,
            "contactEmail": contact_email or None,
            "contactPhone": contact_phone or None,
            "approvalStatus": "pending",
            "approvalNote": "",
        }
        if photo_id:
            provider["photoId"] = photo_id
        return provider

    def validate_business_fields(form):
        """The provider-listing field rules, shared by registration and
        add-business. Returns (errors, services)."""
        errors = {}
        services = parse_services(form["services"])
        if not form["business_name"] or len(form["business_name"]) > 120:
            errors["business_name"] = "Enter your business name (up to 120 characters)."
        if form["category"] not in PROVIDER_CATEGORIES:
            errors["category"] = "Choose a business category."
        # Address and PIN code can be added later from settings; getting
        # the queue running comes first.
        if len(form["address"]) > 200:
            errors["address"] = "Business address must be no longer than 200 characters."
        if form["country"] not in PROVIDER_LOCATIONS:
            errors["country"] = "Choose your business country."
        elif form["state"] not in PROVIDER_LOCATIONS[form["country"]]:
            errors["state"] = "Choose the state for the selected country."
        if not form["city"] or len(form["city"]) > 100:
            errors["city"] = "Enter your business city (up to 100 characters)."
        if form["postal_code"] and not valid_postal_code(form["country"], form["postal_code"]):
            errors["postal_code"] = (
                "Enter the 6-digit PIN code for India."
                if form["country"] == "India"
                else "Enter the 5-digit ZIP code for the USA."
                if form["country"] == "USA"
                else "Enter your ZIP / PIN code (5 or 6 digits)."
            )
        if services is None:
            errors["services"] = "Enter up to 20 services, each no longer than 60 characters."
        return errors, services

    @app.route("/register", methods=["GET", "POST"])
    def register():
        cleanup_expired_registration_photos()
        if request.method == "GET":
            role = request.args.get("role", "").strip().lower()
            return render_registration(
                form={"role": role} if role in {"customer", "provider"} else None,
                created=request.args.get("created") == "1",
                photo_staged=registration_photo_path() is not None,
            )

        form = {
            "name": request.form.get("name", "").strip(),
            "email": request.form.get("email", "").strip().lower(),
            "phone": request.form.get("phone", "").strip(),
            "role": request.form.get("role", "customer").strip().lower(),
            "business_name": request.form.get("business_name", "").strip(),
            "category": request.form.get("category", "").strip(),
            "address": request.form.get("address", "").strip(),
            "country": request.form.get("country", "").strip(),
            "state": request.form.get("state", "").strip(),
            "city": request.form.get("city", "").strip(),
            "postal_code": request.form.get("postal_code", "").strip(),
            "services": request.form.get("services", "").strip(),
        }
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        errors = {}
        normalized_phone_value = ""
        if form["email"]:
            if not normalized_email(form["email"]):
                errors["email"] = "Enter a valid email address."
        if form["phone"]:
            normalized_phone_value = normalized_phone(form["phone"])
            if not normalized_phone_value:
                errors["phone"] = "Enter a valid international phone number, including the + country code."
        if not form["email"] and not form["phone"]:
            errors["contact"] = "Enter an email address, a phone number, or both."
        if not form["name"] or len(form["name"]) > 100:
            errors["name"] = "Enter your name (up to 100 characters)."
        if len(password) < 10 or len(password) > 128:
            errors["password"] = "Use a password between 10 and 128 characters."
        if password != confirm_password:
            errors["confirm_password"] = "The passwords do not match."
        if form["role"] not in {"customer", "provider"}:
            errors["role"] = "Choose a customer or provider account."
        services = parse_services(form["services"])
        if form["role"] == "provider":
            business_errors, services = validate_business_fields(form)
            errors.update(business_errors)
        photo_contents, photo_error = process_photo(request.files.get("photo"))
        if photo_error:
            errors["photo"] = photo_error
        staged_photo_path = registration_photo_path()
        if photo_contents:
            draft_id = f"{uuid.uuid4().hex}.jpg"
            staged_photo_path = Path(app.config["DATA_DIR"]) / "registration_drafts" / draft_id
            staged_photo_path.parent.mkdir(parents=True, exist_ok=True)
            staged_photo_path.write_bytes(photo_contents)
            previous_photo_path = registration_photo_path()
            session["registration_photo_draft"] = draft_id
            if previous_photo_path:
                previous_photo_path.unlink(missing_ok=True)
        elif staged_photo_path:
            photo_contents = staged_photo_path.read_bytes()
        if errors:
            return render_registration(form, errors, status=400, photo_staged=staged_photo_path is not None)

        with store.transaction():
            users = store.list("users")
            if form["email"] and any(
                user.get("email") and user["email"].casefold() == form["email"].casefold()
                for user in users
            ):
                errors["email"] = "An account with this email already exists."
            if normalized_phone_value and any(user.get("phone") == normalized_phone_value for user in users):
                errors["phone"] = "An account with this phone number already exists."
            if errors:
                return render_registration(form, errors, status=409, photo_staged=staged_photo_path is not None)

            user_id = str(uuid.uuid4())
            user = {
                "id": user_id,
                "name": form["name"],
                "email": form["email"] or None,
                "phone": normalized_phone_value or None,
                "role": form["role"],
                "createdAt": datetime.now(timezone.utc).isoformat(),
            }
            provider = None
            photo_id = f"{uuid.uuid4().hex}.jpg" if photo_contents else None

            if form["role"] == "provider":
                provider = build_provider_listing(
                    user_id, form, services, form["email"], normalized_phone_value, photo_id,
                )
                user["providerId"] = provider["id"]

            if photo_id:
                user["photoId"] = photo_id
            user["passwordHash"] = generate_password_hash(password)
            index_entry = {key: value for key, value in user.items() if key != "passwordHash"}
            photo_path = (
                Path(app.config["DATA_DIR"])
                / ("provider_photos" if form["role"] == "provider" else "customer_photos")
                / photo_id
                if photo_id
                else None
            )
            photo_written = False
            try:
                if photo_path:
                    photo_path.parent.mkdir(parents=True, exist_ok=True)
                    photo_written = True
                    photo_path.write_bytes(photo_contents)
                user_created = store.create("users", user_id, user, index_entry)
            except OSError:
                if photo_written:
                    photo_path.unlink(missing_ok=True)
                store.delete("users", user_id)
                raise
            if not user_created:
                if photo_written:
                    photo_path.unlink(missing_ok=True)
                raise RuntimeError("Could not create the account record.")
            log.info("auth.registered user=%s role=%s", user_id, form["role"])
            if provider is not None:
                provider_id = str(provider["id"])
                try:
                    provider_created = store.create("providers", provider_id, provider, provider)
                except OSError:
                    store.delete("providers", provider_id)
                    store.delete("users", user_id)
                    if photo_written:
                        photo_path.unlink(missing_ok=True)
                    raise
                if not provider_created:
                    store.delete("users", user_id)
                    if photo_written:
                        photo_path.unlink(missing_ok=True)
                    raise RuntimeError("Could not create the provider listing.")

        if provider is not None and photo_id:
            save_provider_photo(str(provider["id"]), photo_id, photo_contents)
        clear_registration_photo_draft()
        return redirect(url_for("register", created="1"), code=303)

    @app.route("/add-business", methods=["GET", "POST"])
    def add_business():
        user = current_user()
        if not user:
            return redirect(url_for("login"))
        existing_id = user.get("providerId")
        existing = store.get("providers", str(existing_id)) if existing_id else None
        if existing and str(existing.get("ownerId")) == user["id"]:
            return redirect(url_for("home", view="provider"))
        form = {
            key: (request.form.get(key, "") if request.method == "POST" else "")
            for key in ("business_name", "category", "address", "country", "state", "city", "postal_code", "services")
        }
        if request.method == "GET":
            form["country"] = "India"
            return render_template(
                "add_business.html", form=form, errors={},
                provider_categories=PROVIDER_CATEGORIES,
                provider_locations=PROVIDER_LOCATIONS,
            )
        errors, services = validate_business_fields(form)
        if errors:
            return render_template(
                "add_business.html", form=form, errors=errors,
                provider_categories=PROVIDER_CATEGORIES,
                provider_locations=PROVIDER_LOCATIONS,
            ), 400
        with store.transaction():
            # Re-check inside the transaction: a listing may have been
            # added by a parallel request since the page loaded.
            fresh = store.get("users", user["id"])
            if not fresh:
                return redirect(url_for("login"))
            if fresh.get("providerId"):
                return redirect(url_for("home", view="provider"))
            provider = build_provider_listing(
                user["id"], form, services, fresh.get("email"), fresh.get("phone"),
            )
            if not store.create("providers", str(provider["id"]), provider, provider):
                raise RuntimeError("Could not create the provider listing.")
            fresh["providerId"] = provider["id"]
            public_account = {
                key: value for key, value in fresh.items()
                if key != "passwordHash"
            }
            store.put("users", fresh["id"], fresh, public_account)
        log.info("business.added user=%s provider=%s", user["id"], provider["id"])
        return redirect(url_for("home", view="provider"), code=303)

    @app.route("/profile", methods=["GET", "POST"])
    def profile():
        user = current_user()
        if not user:
            return redirect(url_for("login"))
        fields = ("name", "email", "phone", "address", "city", "state", "postal_code")
        if request.method == "GET":
            form = {
                "name": user.get("name") or "",
                "email": user.get("email") or "",
                "phone": user.get("phone") or "",
                "address": user.get("address") or "",
                "city": user.get("city") or "",
                "state": user.get("state") or "",
                "postal_code": user.get("postalCode") or "",
            }
            return render_template(
                "profile.html", form=form, errors={},
                saved=request.args.get("saved") == "1",
            )
        form = {
            key: request.form.get(key, "").strip() for key in fields
        }
        form["email"] = form["email"].lower()
        errors = {}
        if not form["name"] or len(form["name"]) > 100:
            errors["name"] = "Enter your name (up to 100 characters)."
        if form["email"] and not normalized_email(form["email"]):
            errors["email"] = "Enter a valid email address."
        normalized_phone_value = ""
        if form["phone"]:
            normalized_phone_value = normalized_phone(form["phone"])
            if not normalized_phone_value:
                errors["phone"] = "Enter a valid international phone number, including the + country code."
        if not form["email"] and not form["phone"]:
            errors["contact"] = "Enter an email address, a phone number, or both."
        if len(form["address"]) > 200:
            errors["address"] = "Address must be no longer than 200 characters."
        for key, label in (("city", "City"), ("state", "State")):
            if len(form[key]) > 80:
                errors[key] = f"{label} must be no longer than 80 characters."
        if form["postal_code"] and not valid_postal_code("", form["postal_code"]):
            errors["postal_code"] = "Enter a valid PIN / ZIP code."
        if errors:
            return render_template(
                "profile.html", form=form, errors=errors, saved=False,
            ), 400
        with store.transaction():
            fresh = store.get("users", user["id"])
            if not fresh:
                return redirect(url_for("login"))
            others = [
                other for other in store.list("users")
                if other.get("id") != user["id"]
            ]
            if form["email"] and any(
                other.get("email") and other["email"].casefold() == form["email"].casefold()
                for other in others
            ):
                errors["email"] = "An account with this email already exists."
            if normalized_phone_value and any(
                other.get("phone") == normalized_phone_value for other in others
            ):
                errors["phone"] = "An account with this phone number already exists."
            if errors:
                return render_template(
                    "profile.html", form=form, errors=errors, saved=False,
                ), 409
            fresh["name"] = form["name"]
            fresh["email"] = form["email"] or None
            fresh["phone"] = normalized_phone_value or None
            fresh["address"] = form["address"]
            fresh["city"] = form["city"]
            fresh["state"] = form["state"]
            fresh["postalCode"] = form["postal_code"]
            public_account = {
                key: value for key, value in fresh.items()
                if key != "passwordHash"
            }
            store.put("users", fresh["id"], fresh, public_account)
        log.info("profile.updated user=%s", user["id"])
        return redirect(url_for("profile", saved="1"), code=303)

    @app.get("/api/providers")
    def list_providers():
        return jsonify([
            with_live_metrics(provider_with_contact(provider))
            for provider in store.list("providers")
            if provider_approval_status(provider) == "approved"
            and not provider_is_private(provider)
        ])

    @app.get("/providers/<provider_id>/qr.svg")
    def provider_qr(provider_id):
        provider = require_provider(provider_id)
        ensure_provider_can_operate(provider)
        target_url = url_for("public_walk_in", provider_id=provider["id"], _external=True)
        qr = qrcode.QRCode(box_size=8, border=2)
        qr.add_data(target_url)
        qr.make(fit=True)
        image = qr.make_image(image_factory=SvgPathImage)
        output = BytesIO()
        image.save(output)
        response = make_response(output.getvalue())
        response.headers["Content-Type"] = "image/svg+xml"
        response.headers["Cache-Control"] = "public, max-age=3600"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def active_device_entry(provider_id, device_id):
        if not device_id:
            return None
        return next(
            (
                entry
                for entry in store.list("queues")
                if str(entry.get("providerId")) == str(provider_id)
                and entry.get("deviceId") == device_id
                and entry.get("status") in {"waiting", "serving"}
                and entry.get("publicToken")
            ),
            None,
        )

    @app.route("/providers/<provider_id>/walk-in", methods=["GET", "POST"])
    def public_walk_in(provider_id):
        provider = require_provider(provider_id)
        ensure_provider_can_operate(provider)
        device_id = device_cookie_id()
        if request.method == "GET":
            # Count join-page views per day (QR scans and shared-link
            # opens) so providers can see their QR code working.
            with store.transaction():
                store.lock_providers([provider_id])
                fresh = require_provider(provider_id)
                views = dict(fresh.get("joinPageViews") or {})
                today = provider_local_now(fresh).date()
                views[today.isoformat()] = int(views.get(today.isoformat()) or 0) + 1
                cutoff = (today - timedelta(days=13)).isoformat()
                fresh["joinPageViews"] = {
                    day: count for day, count in views.items() if day >= cutoff
                }
                store.put("providers", str(fresh["id"]), fresh, fresh)
                provider = fresh
            return render_template(
                "walk_in.html",
                provider=provider,
                existing=active_device_entry(provider_id, device_id),
                error=None,
            )
        if request.form.get("website", "").strip():
            # Honeypot: real visitors never see or fill this field, so a
            # value here means a bot. Store nothing, show the form again.
            return redirect(url_for("public_walk_in", provider_id=provider_id), code=303)
        if request.form.get("another") != "1":
            existing = active_device_entry(provider_id, device_id)
            if existing:
                return redirect(
                    url_for("queue_status", token=existing["publicToken"]), code=303
                )
        if public_join_rate_limited(provider_id):
            return render_template(
                "walk_in.html",
                provider=provider,
                existing=None,
                error="Too many joins from this device right now. Please wait a little, or ask at the counter.",
            ), 429
        new_device_id = device_id or secrets.token_urlsafe(18)
        try:
            with store.transaction():
                provider = require_provider(provider_id)
                body = request.form.to_dict()
                for field in ("csrf_token", "website", "another"):
                    body.pop(field, None)
                selected_services = request.form.getlist("services")
                if selected_services:
                    body["services"] = selected_services
                entry = create_walk_in_entry(
                    provider, body, source="qr", device_id=new_device_id
                )
        except ApiError as error:
            return render_template(
                "walk_in.html",
                provider=provider,
                existing=None,
                error=str(error),
            ), error.status
        record_public_join(provider_id)
        response = redirect(
            url_for("queue_status", token=entry["publicToken"]), code=303
        )
        if not device_id:
            response.set_cookie(
                "sq_device",
                new_device_id,
                max_age=365 * 24 * 60 * 60,
                httponly=True,
                samesite="Lax",
                secure=request.is_secure
                or request.headers.get("X-Forwarded-Proto") == "https",
            )
        return response

    @app.get("/queue/<token>")
    def queue_status(token):
        entry = find_queue_by_public_token(token)
        if entry is not None and entry.get("status") in {"waiting", "serving"}:
            # A place left over from yesterday should not still look
            # active this morning; run the same day rollover the
            # dashboard and account views run.
            with store.transaction():
                store.lock_providers([entry["providerId"]])
                provider = store.get("providers", str(entry["providerId"]))
                if provider is not None:
                    rolled = apply_day_rollover(provider)
                    demoted = apply_late_demotions(provider)
                    if rolled or demoted:
                        refresh_provider_metrics(provider)
                        store.put("providers", str(provider["id"]), provider, provider)
            entry = store.get("queues", entry["id"]) or entry
        if entry is None:
            return render_template(
                "queue_status.html",
                view=None,
                token=token,
                left=request.args.get("left") == "1",
            )
        return render_template(
            "queue_status.html",
            view=queue_status_view(entry),
            token=token,
            left=False,
        )

    @app.get("/api/queue-status/<token>")
    def queue_status_api(token):
        entry = find_queue_by_public_token(token)
        if entry is None:
            raise ApiError(404, "This place in line is no longer active.")
        if entry.get("status") == "waiting":
            with store.transaction():
                store.lock_providers([entry["providerId"]])
                provider = store.get("providers", str(entry["providerId"]))
                if provider is not None and apply_late_demotions(provider):
                    refresh_provider_metrics(provider)
                    store.put("providers", str(provider["id"]), provider, provider)
            entry = store.get("queues", entry["id"]) or entry
        return jsonify(queue_status_view(entry))

    @app.post("/queue/<token>/leave")
    def queue_status_leave(token):
        entry = find_queue_by_public_token(token)
        if entry is None or entry.get("status") != "waiting":
            return redirect(url_for("queue_status", token=token), code=303)
        with store.transaction():
            store.lock_providers([entry["providerId"]])
            fresh = store.get("queues", entry["id"])
            if (
                fresh
                and fresh.get("publicToken") == token
                and fresh.get("status") == "waiting"
            ):
                provider = require_provider(str(fresh["providerId"]))
                store.delete("queues", fresh["id"])
                log.info(
                    "queue.leave queue=%s customer=anonymous provider=%s",
                    fresh["id"],
                    fresh["providerId"],
                )
                promote_buffer_entries(provider)
                refresh_provider_metrics(provider)
                store.put("providers", str(provider["id"]), provider, provider)
        return redirect(url_for("queue_status", token=token, left=1), code=303)

    @app.post("/queue/<token>/complete")
    def queue_status_complete(token):
        entry = find_queue_by_public_token(token)
        if entry is None or entry.get("status") != "serving":
            return redirect(url_for("queue_status", token=token), code=303)
        with store.transaction():
            store.lock_providers([entry["providerId"]])
            fresh = store.get("queues", entry["id"])
            if (
                fresh
                and fresh.get("publicToken") == token
                and fresh.get("status") == "serving"
            ):
                provider = require_provider(str(fresh["providerId"]))
                fresh["status"] = "completed"
                fresh["completedAt"] = datetime.now(timezone.utc).isoformat()
                fresh["completedBy"] = "customer"
                store.put("queues", fresh["id"], fresh, fresh)
                # No service-time recording, same as account self-complete:
                # the elapsed time may include the shop's delay.
                promote_buffer_entries(provider)
                refresh_provider_metrics(provider)
                store.put("providers", str(provider["id"]), provider, provider)
                log.info(
                    "queue.complete_by_customer queue=%s customer=anonymous provider=%s",
                    fresh["id"],
                    fresh["providerId"],
                )
        return redirect(url_for("queue_status", token=token), code=303)

    @app.get("/api/providers/<provider_id>/queues")
    def list_provider_queues(provider_id):
        _, provider = require_owned_provider(provider_id)
        queue_status = request.args.get("status", "active")
        if queue_status in {"active", "dequeued"}:
            with store.transaction():
                store.lock_providers([provider_id])
                provider = require_provider(provider_id)
                rolled = apply_day_rollover(provider)
                demoted = apply_late_demotions(provider) if queue_status == "active" else False
                if rolled or demoted:
                    refresh_provider_metrics(provider)
                    store.put("providers", str(provider["id"]), provider, provider)
        if queue_status == "active":
            entries = active_provider_queues(provider_id)
        elif queue_status == "completed":
            entries = sorted(
                (
                    entry for entry in store.list("queues")
                    if str(entry.get("providerId")) == str(provider_id)
                    and entry.get("status") == "completed"
                ),
                key=lambda entry: entry.get("completedAt", ""),
                reverse=True,
            )
        elif queue_status == "dequeued":
            entries = sorted(
                (
                    entry for entry in store.list("queues")
                    if str(entry.get("providerId")) == str(provider_id)
                    and entry.get("status") == "no_show"
                ),
                key=lambda entry: entry.get("removedAt", ""),
                reverse=True,
            )
        else:
            raise ApiError(400, "Choose active, completed, or dequeued services.")
        return jsonify(queues=provider_queue_view(provider, entries))

    def provider_report_data(provider, period, entries):
        local_now = provider_local_now(provider)
        if period == "day":
            start_local = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
            end_local = start_local + timedelta(days=1)
            label = f"Today · {start_local.strftime('%d %b %Y')}"
        elif period == "week":
            start_local = (local_now - timedelta(days=local_now.weekday())).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            end_local = start_local + timedelta(days=7)
            label = (
                f"This week · {start_local.strftime('%d %b')} – "
                f"{(end_local - timedelta(days=1)).strftime('%d %b %Y')}"
            )
        elif period == "month":
            start_local = local_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            end_local = (start_local + timedelta(days=32)).replace(day=1)
            label = local_now.strftime("%B %Y")
        else:
            start_local = end_local = None
            label = "All time"
        start_utc = start_local.astimezone(timezone.utc) if start_local else None
        end_utc = end_local.astimezone(timezone.utc) if end_local else None

        def in_window(value):
            if not isinstance(value, str) or not value:
                return False
            try:
                moment = datetime.fromisoformat(value)
            except ValueError:
                return False
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            if start_utc and moment < start_utc:
                return False
            if end_utc and moment >= end_utc:
                return False
            return True

        completed = [
            entry for entry in entries
            if entry.get("status") == "completed" and in_window(entry.get("completedAt"))
        ]
        service_counts = {}
        service_durations = {}
        durations = []
        waits = []
        for entry in completed:
            names = service_names(entry.get("service"))
            for name in names:
                service_counts[name] = service_counts.get(name, 0) + 1
            started, finished, created = entry.get("startedAt"), entry.get("completedAt"), entry.get("createdAt")
            if not (started and finished):
                continue
            try:
                duration = (datetime.fromisoformat(finished) - datetime.fromisoformat(started)).total_seconds() / 60
            except ValueError:
                continue
            if duration < 0:
                continue
            durations.append(duration)
            if len(names) == 1:
                service_durations.setdefault(names[0], []).append(duration)
            if created:
                try:
                    waited = (datetime.fromisoformat(started) - datetime.fromisoformat(created)).total_seconds() / 60
                except ValueError:
                    waited = None
                if waited is not None and waited >= 0:
                    waits.append(waited)
        removed_counts = {"no_show": 0, "removed": 0, "day_end": 0}
        for entry in entries:
            if entry.get("status") != "no_show":
                continue
            if not in_window(entry.get("endedAt") or entry.get("removedAt")):
                continue
            reason = entry.get("removeReason")
            removed_counts[reason if reason in removed_counts else "no_show"] += 1
        services = [
            {
                "name": name,
                "count": count,
                "avgMinutes": (
                    round(sum(service_durations[name]) / len(service_durations[name]))
                    if service_durations.get(name) else None
                ),
            }
            for name, count in sorted(service_counts.items(), key=lambda item: (-item[1], item[0]))
        ]
        # Audit trail for queue reordering: late demotions, provider
        # upgrades (with their justification), and check-ins.
        queue_changes = []
        for entry in entries:
            history = entry.get("orderHistory")
            if not isinstance(history, list):
                continue
            for event in history:
                if not isinstance(event, dict) or not in_window(event.get("at")):
                    continue
                queue_changes.append({
                    "at": event.get("at"),
                    "type": event.get("type"),
                    "by": event.get("by"),
                    "from": event.get("from"),
                    "to": event.get("to"),
                    "reason": event.get("reason"),
                    "note": event.get("note"),
                    "customerName": entry.get("customerName") or "Customer",
                    "tokenNumber": entry.get("tokenNumber"),
                })
        queue_changes.sort(key=lambda event: event["at"] or "", reverse=True)
        queue_changes = queue_changes[:50]
        return {
            "period": period,
            "label": label,
            "served": len(completed),
            "joined": sum(1 for entry in entries if in_window(entry.get("createdAt"))),
            "noShows": removed_counts["no_show"],
            "removed": removed_counts["removed"],
            "clearedDayEnd": removed_counts["day_end"],
            "avgWaitMinutes": round(sum(waits) / len(waits)) if waits else 0,
            "avgServiceMinutes": round(sum(durations) / len(durations)) if durations else 0,
            "totalServiceMinutes": round(sum(durations)),
            "services": services,
            "queueChanges": queue_changes,
            "_waitTotal": sum(waits),
            "_waitCount": len(waits),
            "_serviceTotal": sum(durations),
            "_serviceCount": len(durations),
        }

    REPORT_METRIC_KEYS = (
        "served", "joined", "noShows", "removed", "clearedDayEnd",
        "avgWaitMinutes", "avgServiceMinutes", "totalServiceMinutes",
    )

    def combined_report_metrics(data_rows):
        wait_total = sum(row["_waitTotal"] for row in data_rows)
        wait_count = sum(row["_waitCount"] for row in data_rows)
        service_total = sum(row["_serviceTotal"] for row in data_rows)
        service_count = sum(row["_serviceCount"] for row in data_rows)
        return {
            "served": sum(row["served"] for row in data_rows),
            "joined": sum(row["joined"] for row in data_rows),
            "noShows": sum(row["noShows"] for row in data_rows),
            "removed": sum(row["removed"] for row in data_rows),
            "clearedDayEnd": sum(row["clearedDayEnd"] for row in data_rows),
            "avgWaitMinutes": round(wait_total / wait_count) if wait_count else 0,
            "avgServiceMinutes": round(service_total / service_count) if service_count else 0,
            "totalServiceMinutes": round(service_total),
        }

    @app.get("/api/providers/<provider_id>/reports")
    def provider_reports(provider_id):
        _, provider = require_owned_provider(provider_id)
        period = request.args.get("period", "day")
        if period not in {"day", "week", "month", "all"}:
            raise ApiError(400, "Choose a day, week, month, or all report.")
        entries = [
            entry for entry in store.list("queues")
            if str(entry.get("providerId")) == str(provider_id)
        ]
        data = provider_report_data(provider, period, entries)
        return jsonify(report={key: value for key, value in data.items() if not key.startswith("_")})

    @app.get("/api/admin/reports")
    def admin_reports():
        require_admin()
        period = request.args.get("period", "day")
        if period not in {"day", "week", "month", "all"}:
            raise ApiError(400, "Choose a day, week, month, or all report.")
        providers = store.list("providers")
        entries_by_provider = {}
        for entry in store.list("queues"):
            entries_by_provider.setdefault(str(entry.get("providerId")), []).append(entry)
        # Each provider is counted in its own timezone, matching its own
        # dashboard report; the shared label uses the default timezone.
        label = provider_report_data({"timezone": DEFAULT_PROVIDER_TIMEZONE}, period, [])["label"]
        data_by_provider = [
            (
                provider,
                provider_report_data(
                    provider, period, entries_by_provider.get(str(provider["id"]), [])
                ),
            )
            for provider in providers
        ]
        by_category = []
        for category in PROVIDER_CATEGORIES:
            rows = [data for provider, data in data_by_provider if provider.get("category") == category]
            if not rows:
                continue
            by_category.append({
                "category": category,
                "providers": len(rows),
                **combined_report_metrics(rows),
            })
        by_category.sort(key=lambda row: (-row["served"], row["category"]))
        by_provider = [
            {
                "providerId": str(provider["id"]),
                "name": provider.get("name", ""),
                "category": provider.get("category", ""),
                "approvalStatus": provider_approval_status(provider),
                **{key: data[key] for key in REPORT_METRIC_KEYS},
            }
            for provider, data in data_by_provider
        ]
        by_provider.sort(key=lambda row: (-row["served"], row["name"].lower()))
        return jsonify(report={
            "period": period,
            "label": label,
            "totals": combined_report_metrics([data for _, data in data_by_provider]),
            "byCategory": by_category,
            "byProvider": by_provider,
        })

    @app.get("/api/admin/user-stats")
    def admin_user_stats():
        require_admin()
        # Signups are bucketed by India time, the platform's home timezone.
        tz = ZoneInfo(DEFAULT_PROVIDER_TIMEZONE)
        today = datetime.now(tz).date()
        week_start = today - timedelta(days=today.weekday())
        month_start = today.replace(day=1)

        def empty_counts():
            return {"customers": 0, "providers": 0, "total": 0}

        def bump(counts, role):
            counts["total"] += 1
            if role == "customer":
                counts["customers"] += 1
            elif role == "provider":
                counts["providers"] += 1

        totals = empty_counts()
        new_today, new_week, new_month = empty_counts(), empty_counts(), empty_counts()
        per_day, per_week, per_month = {}, {}, {}
        for user in store.list("users"):
            role = user.get("role")
            bump(totals, role)
            try:
                created = datetime.fromisoformat(user.get("createdAt") or "")
            except ValueError:
                continue
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            joined = created.astimezone(tz).date()
            if joined == today:
                bump(new_today, role)
            if joined >= week_start:
                bump(new_week, role)
            if joined >= month_start:
                bump(new_month, role)
            bump(per_day.setdefault(joined, empty_counts()), role)
            bump(per_week.setdefault(joined - timedelta(days=joined.weekday()), empty_counts()), role)
            bump(per_month.setdefault(joined.replace(day=1), empty_counts()), role)

        daily = [
            {
                "label": (today - timedelta(days=offset)).strftime("%a %d %b"),
                **per_day.get(today - timedelta(days=offset), empty_counts()),
            }
            for offset in range(14)
        ]
        weekly = [
            {
                "label": "{} – {}".format(
                    (week_start - timedelta(weeks=offset)).strftime("%d %b"),
                    (week_start - timedelta(weeks=offset) + timedelta(days=6)).strftime("%d %b"),
                ),
                **per_week.get(week_start - timedelta(weeks=offset), empty_counts()),
            }
            for offset in range(8)
        ]
        monthly = []
        cursor = month_start
        for _ in range(12):
            monthly.append({
                "label": cursor.strftime("%b %Y"),
                **per_month.get(cursor, empty_counts()),
            })
            cursor = (cursor - timedelta(days=1)).replace(day=1)
        return jsonify(users={
            "totals": totals,
            "newToday": new_today,
            "newThisWeek": new_week,
            "newThisMonth": new_month,
            "daily": daily,
            "weekly": weekly,
            "monthly": monthly,
        })

    @app.get("/api/admin/users")
    def admin_users_search():
        require_admin()
        query = (request.args.get("q") or "").strip().casefold()
        query_digits = re.sub(r"\D", "", query)
        matches = []
        for user in store.list("users"):
            haystacks = [
                (user.get("name") or "").casefold(),
                (user.get("email") or "").casefold(),
                (user.get("phone") or "").casefold(),
            ]
            if query and not any(query in text for text in haystacks) and not (
                len(query_digits) >= 5
                and query_digits in re.sub(r"\D", "", user.get("phone") or "")
            ):
                continue
            matches.append(user)
        matches.sort(key=lambda user: user.get("createdAt") or "", reverse=True)
        return jsonify(users=[
            {
                "id": str(user["id"]),
                "name": user.get("name") or "",
                "role": user.get("role") or "",
                "email": user.get("email"),
                "phone": user.get("phone"),
                "createdAt": user.get("createdAt"),
            }
            for user in matches[:20]
        ])

    @app.post("/api/admin/users/<user_id>/password")
    def admin_set_user_password(user_id):
        require_admin()
        body = request.get_json(silent=True) or {}
        password = body.get("password") or ""
        confirm = body.get("confirmPassword") or ""
        if len(password) < 10 or len(password) > 128:
            raise ApiError(400, "Use a password between 10 and 128 characters.")
        if password != confirm:
            raise ApiError(400, "The passwords do not match.")
        account = store.get("users", user_id)
        if not account:
            raise ApiError(404, "That account no longer exists.")
        with store.transaction():
            account["passwordHash"] = generate_password_hash(password)
            public_account = {
                key: value for key, value in account.items()
                if key != "passwordHash"
            }
            store.put("users", account["id"], account, public_account)
        log.info("auth.admin_password_set user=%s", account["id"])
        return jsonify(ok=True)

    @app.get("/api/queues/current")
    def current_queue():
        user = require_user()
        queues = [
            entry
            for entry in store.list("queues")
            if entry.get("customerId") == user["id"]
            and entry.get("status") in {"waiting", "serving"}
        ]
        queues.sort(key=lambda entry: entry.get("createdAt", ""))
        rolled_over = set()
        enriched = []
        for queue in queues:
            provider = store.get("providers", str(queue["providerId"]))
            if provider is None:
                continue
            if str(provider["id"]) not in rolled_over:
                rolled_over.add(str(provider["id"]))
                with store.transaction():
                    store.lock_providers([str(provider["id"])])
                    fresh = require_provider(str(provider["id"]))
                    if apply_day_rollover(fresh):
                        refresh_provider_metrics(fresh)
                        store.put("providers", str(fresh["id"]), fresh, fresh)
                queue = store.get("queues", queue["id"]) or queue
                if queue.get("status") not in {"waiting", "serving"}:
                    continue
                provider = store.get("providers", str(queue["providerId"])) or provider
            active = active_provider_queues(queue["providerId"])
            position = next((index for index, entry in enumerate(active) if entry["id"] == queue["id"]), None)
            wait = total_wait_minutes(provider, active[:position]) if position is not None else 0
            people_ahead = (
                sum(1 for entry in active[:position] if entry.get("status") == "waiting")
                if position is not None else 0
            )
            enriched.append({
                **queue,
                "buffer": bool(queue.get("buffer")),
                "peopleAhead": people_ahead,
                "wait": wait,
                "position": "Now" if queue.get("status") == "serving" else (position + 1 if position is not None else None),
                "predictedTurnAt": (
                    datetime.now(timezone.utc) + timedelta(minutes=wait)
                ).isoformat() if queue.get("status") == "waiting" else None,
            })
        return jsonify(queues=enriched)

    @app.get("/api/providers/<provider_id>/reviews")
    def list_customer_reviews(provider_id):
        provider = store.get("providers", provider_id)
        if provider is None:
            raise ApiError(404, "Provider not found.")
        reviews = sorted(
            customer_reviews_for(provider["id"]),
            key=lambda review: review.get("createdAt", ""),
            reverse=True,
        )
        return jsonify(
            reviews=[public_customer_review(review) for review in reviews[:20]],
            rating=provider.get("rating", "New"),
            total=len(reviews),
        )

    @app.post("/api/providers/<provider_id>/reviews")
    def create_customer_review(provider_id):
        user = require_user()
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ApiError(400, "Request body must be a JSON object.")
        provider = store.get("providers", provider_id)
        if provider is None:
            raise ApiError(404, "Provider not found.")
        rating = body.get("rating")
        if isinstance(rating, bool) or not isinstance(rating, int) or not 1 <= rating <= 5:
            raise ApiError(400, "Rating must be a whole number of stars from 1 to 5.")
        comment = body.get("comment") or ""
        if not isinstance(comment, str) or len(comment.strip()) > 500:
            raise ApiError(400, "Comment must be 500 characters or fewer.")
        visit_id = body.get("visitId")
        visit = store.get("queues", str(visit_id)) if visit_id else None
        if visit is None:
            raise ApiError(404, "Visit not found.")
        if visit.get("customerId") != user["id"]:
            raise ApiError(403, "You can only review your own visits.")
        if str(visit.get("providerId")) != str(provider["id"]):
            raise ApiError(400, "That visit belongs to a different provider.")
        if visit.get("status") != "completed":
            raise ApiError(409, "Only completed visits can be reviewed.")
        if any(
            str(review.get("visitId")) == str(visit["id"])
            for review in all_customer_reviews()
        ):
            raise ApiError(409, "You have already reviewed this visit.")
        review = {
            "id": str(uuid.uuid4()),
            "providerId": str(provider["id"]),
            "visitId": str(visit["id"]),
            "customerId": user["id"],
            "customerName": user.get("name") or "Customer",
            "rating": rating,
            "comment": comment.strip(),
            "createdAt": datetime.now(timezone.utc).isoformat(),
        }
        with store.transaction():
            store.create("customer_reviews", review["id"], review, review)
            fresh = require_provider(str(provider["id"]))
            refresh_provider_rating(fresh)
            store.put("providers", str(fresh["id"]), fresh, fresh)
        log.info(
            "review.create provider=%s visit=%s rating=%s",
            provider["id"], visit["id"], rating,
        )
        return jsonify(
            review=public_customer_review(review),
            rating=fresh["rating"],
            reviews=fresh["reviews"],
        ), 201

    @app.post("/api/queues")
    def join_queue():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ApiError(400, "Request body must be a JSON object.")
        user = require_user()
        provider_id = body.get("providerId")
        if not isinstance(provider_id, (str, int)) or not CLIENT_ID.fullmatch(str(provider_id)):
            raise ApiError(400, "A valid provider ID is required.")
        provider_id = str(provider_id)

        with store.transaction():
            store.lock_accounts([user["id"]])
            store.lock_providers([provider_id])
            provider = require_provider(provider_id)
            ensure_provider_can_operate(provider)
            if provider.get("status") != "Open":
                raise ApiError(409, "This provider is not accepting customers right now.")
            if provider_is_frozen(provider):
                raise ApiError(409, "This queue is frozen right now. Please try again later.")
            apply_day_rollover(provider)
            # A customer may wait at several providers at once; only a second
            # active visit at the SAME provider is treated as already joined.
            existing = next(
                (
                    entry
                    for entry in store.list("queues")
                    if entry.get("customerId") == user["id"]
                    and str(entry.get("providerId")) == provider_id
                    and entry.get("status") in {"waiting", "serving"}
                ),
                None,
            )
            if existing:
                return jsonify(queue=existing, providers=store.list("providers")), 200

            active_queues = active_provider_queues(provider_id)
            service = resolve_service_selection(provider, body.get("services"))
            wait_minutes = total_wait_minutes(provider, active_queues)
            now_utc = datetime.now(timezone.utc)
            is_buffer = not entry_fits_capacity(
                provider, active_queues, visit_minutes(provider, service)
            )
            queue = {
                "id": str(uuid.uuid4()),
                "customerId": user["id"],
                "providerId": provider["id"],
                "service": service,
                "tokenNumber": next_token_number(provider),
                "publicToken": secrets.token_urlsafe(24),
                "peopleAhead": len(active_queues),
                "wait": wait_minutes,
                "status": "waiting",
                "buffer": is_buffer,
                "predictedWaitMinutes": wait_minutes,
                "predictedTurnAt": (now_utc + timedelta(minutes=wait_minutes)).isoformat(),
                "createdAt": now_utc.isoformat(),
            }
            if not store.create("queues", queue["id"], queue, queue):
                log.warning("queue.join_conflict customer=%s provider=%s", user["id"], provider["id"])
                raise ApiError(409, "We couldn't add you to this queue. Refresh and try again.")
            log.info(
                "queue.join queue=%s customer=%s provider=%s service=%s",
                queue["id"],
                user["id"],
                provider["id"],
                queue["service"],
            )
            log.info(
                "queue.prediction queue=%s provider=%s predicted_wait=%s buffer=%s",
                queue["id"],
                provider["id"],
                wait_minutes,
                is_buffer,
            )
            refresh_provider_metrics(provider)
            store.put("providers", str(provider["id"]), provider, provider)
            return jsonify(queue=queue, providers=store.list("providers")), 201

    @app.post("/api/queues/<queue_id>/dismiss-review")
    def dismiss_review_prompt(queue_id):
        user = require_user()
        if not CLIENT_ID.fullmatch(queue_id):
            raise ApiError(400, "A valid queue ID is required.")
        visit = store.get("queues", queue_id)
        if not visit or visit.get("customerId") != user["id"]:
            raise ApiError(404, "Visit not found.")
        visit["reviewDismissed"] = True
        store.put("queues", visit["id"], visit, visit)
        return jsonify(ok=True)

    @app.post("/api/queues/<queue_id>/complete")
    def complete_own_visit(queue_id):
        user = require_user()
        if not CLIENT_ID.fullmatch(queue_id):
            raise ApiError(400, "A valid queue ID is required.")
        with store.transaction():
            queue = store.get("queues", queue_id)
            if not queue or queue.get("customerId") != user["id"]:
                raise ApiError(404, "Queue entry not found.")
            if queue.get("status") != "serving":
                raise ApiError(409, "Only a visit currently being served can be completed.")
            store.lock_providers([queue["providerId"]])
            queue = store.get("queues", queue_id)
            if (
                not queue
                or queue.get("customerId") != user["id"]
                or queue.get("status") != "serving"
            ):
                raise ApiError(409, "Only a visit currently being served can be completed.")
            provider = require_provider(str(queue["providerId"]))
            queue["status"] = "completed"
            queue["completedAt"] = datetime.now(timezone.utc).isoformat()
            queue["completedBy"] = "customer"
            store.put("queues", queue["id"], queue, queue)
            # No record_service_time here: when the shop forgot to complete
            # the visit, the elapsed time includes that delay and would skew
            # the provider's measured service averages.
            promote_buffer_entries(provider)
            refresh_provider_metrics(provider)
            store.put("providers", str(provider["id"]), provider, provider)
            log.info(
                "queue.complete_by_customer queue=%s customer=%s provider=%s",
                queue["id"],
                user["id"],
                provider["id"],
            )
            return jsonify(queue=queue)

    @app.delete("/api/queues/<queue_id>")
    def leave_queue(queue_id):
        user = require_user()
        if not CLIENT_ID.fullmatch(queue_id):
            raise ApiError(400, "A valid queue ID is required.")
        with store.transaction():
            store.lock_accounts([user["id"]])
            queue = store.get("queues", queue_id)
            if (
                not queue
                or queue.get("customerId") != user["id"]
                or queue.get("status") != "waiting"
            ):
                raise ApiError(404, "Active queue entry not found.")
            store.lock_providers([queue["providerId"]])
            queue = store.get("queues", queue_id)
            if (
                not queue
                or queue.get("customerId") != user["id"]
                or queue.get("status") != "waiting"
            ):
                raise ApiError(404, "Active queue entry not found.")
            provider = require_provider(str(queue["providerId"]))
            store.delete("queues", queue_id)
            log.info(
                "queue.leave queue=%s customer=%s provider=%s",
                queue_id,
                user["id"],
                queue["providerId"],
            )
            promote_buffer_entries(provider)
            refresh_provider_metrics(provider)
            store.put("providers", str(provider["id"]), provider, provider)
            return jsonify(providers=store.list("providers"))

    @app.post("/api/providers/<provider_id>/call-next")
    def call_next(provider_id):
        with store.transaction():
            store.lock_providers([provider_id])
            _, provider = require_owned_provider(provider_id)
            ensure_provider_can_operate(provider)
            # A late no-show at the front goes to the end before we pick
            # who is next, so Start next never starts an absent customer
            # while arrived customers wait behind them.
            apply_late_demotions(provider)
            active = active_provider_queues(provider_id)
            if sum(1 for queue in active if queue.get("status") == "serving") >= provider_staff_limit(provider):
                raise ApiError(409, "All your staff are busy. Complete a service before starting another.")
            waiting = [entry for entry in active if entry.get("status") == "waiting"]
            if not waiting:
                raise ApiError(409, "There are no waiting customers.")
            entry = waiting[0]
            entry["status"] = "serving"
            entry["startedAt"] = datetime.now(timezone.utc).isoformat()
            entry["arrivedAt"] = entry.get("arrivedAt") or entry["startedAt"]
            entry.pop("demotedAt", None)
            entry.pop("lastMove", None)
            record_prediction_outcome(entry)
            store.put("queues", entry["id"], entry, entry)
            log.info("queue.call_next queue=%s provider=%s", entry["id"], provider["id"])
            refresh_provider_metrics(provider)
            store.put("providers", str(provider["id"]), provider, provider)
            return jsonify(queue=entry, providers=store.list("providers"))

    @app.post("/api/providers/<provider_id>/walk-ins")
    def add_walk_in(provider_id):
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ApiError(400, "Request body must be a JSON object.")
        with store.transaction():
            _, provider = require_owned_provider(provider_id)
            entry = create_walk_in_entry(provider, body)
            # The customer's private status token stays with the customer.
            visible = {
                key: value
                for key, value in entry.items()
                if key not in {"publicToken", "deviceId"}
            }
            return jsonify(queue=visible, providers=store.list("providers")), 201

    @app.patch("/api/admin/providers/<provider_id>/approval")
    def update_provider_approval(provider_id):
        require_admin()
        body = request.get_json(silent=True)
        if (
            not isinstance(body, dict)
            or body.get("action") not in {"approve", "reject"}
            or set(body) - {"action", "note"}
        ):
            raise ApiError(400, "Choose approve or reject and provide an optional review note.")
        note = body.get("note", "")
        if not isinstance(note, str) or len(note.strip()) > 500:
            raise ApiError(400, "Review notes must be 500 characters or fewer.")
        with store.transaction():
            store.lock_providers([provider_id])
            provider = require_provider(provider_id)
            provider["approvalStatus"] = "approved" if body["action"] == "approve" else "rejected"
            provider["approvalNote"] = note.strip()
            provider["approvalUpdatedAt"] = datetime.now(timezone.utc).isoformat()
            if body["action"] == "reject":
                provider["status"] = "Paused"
            store.put("providers", str(provider["id"]), provider, provider)
            event = {
                "id": str(uuid.uuid4()),
                "providerId": provider["id"],
                "decision": provider["approvalStatus"],
                "note": provider["approvalNote"],
                "createdAt": provider["approvalUpdatedAt"],
            }
            store.create("provider_reviews", event["id"], event, event)
            log.info("provider.approval provider=%s decision=%s", provider["id"], provider["approvalStatus"])
            return jsonify(provider=provider)

    @app.post("/api/providers/<provider_id>/request-review")
    def request_provider_review(provider_id):
        with store.transaction():
            store.lock_providers([provider_id])
            _, provider = require_owned_provider(provider_id)
            if provider_approval_status(provider) != "rejected":
                raise ApiError(409, "Only rejected provider listings can request another review.")
            provider["approvalStatus"] = "pending"
            provider["approvalUpdatedAt"] = datetime.now(timezone.utc).isoformat()
            store.put("providers", str(provider["id"]), provider, provider)
            event = {
                "id": str(uuid.uuid4()),
                "providerId": provider["id"],
                "decision": "resubmitted",
                "note": provider.get("approvalNote", ""),
                "createdAt": provider["approvalUpdatedAt"],
            }
            store.create("provider_reviews", event["id"], event, event)
            return jsonify(provider=provider)

    def replace_provider_photo(provider_id):
        """Validate the uploaded listing photo and swap it in, deleting
        the previous photo. Shared by the owner endpoint and the admin
        endpoint; callers check access before calling."""
        image_contents, image_error = process_photo(request.files.get("photo"))
        if image_error:
            raise ApiError(400, image_error)
        if not image_contents:
            raise ApiError(400, "Choose a JPEG, PNG, or WebP listing photo.")
        photo_id = f"{uuid.uuid4().hex}.jpg"
        save_provider_photo(provider_id, photo_id, image_contents)
        previous_photo_id = None
        with store.transaction():
            store.lock_providers([provider_id])
            provider = store.get("providers", provider_id)
            if provider is None:
                raise ApiError(404, "Provider not found.")
            previous_photo_id = provider.get("photoId")
            provider["photoId"] = photo_id
            store.put("providers", str(provider["id"]), provider, provider)
        if isinstance(previous_photo_id, str) and previous_photo_id != photo_id and re.fullmatch(r"[a-f0-9]{32}\.jpg", previous_photo_id):
            delete_provider_photo(previous_photo_id)
        return provider

    @app.post("/api/providers/<provider_id>/photo")
    def update_provider_photo(provider_id):
        _, provider = require_owned_provider(provider_id)
        return jsonify(provider=replace_provider_photo(str(provider["id"])))

    PROVIDER_UPDATE_FIELDS = {
        "status", "name", "category", "address", "country", "state", "city", "postalCode", "description", "services", "hours",
        "serviceDuration", "serviceDurations", "contactEmail", "contactPhone",
        "openTime", "closeTime", "operationDays", "timezone", "bufferMinutes", "carryForwardQueue", "staffCount",
        "privateListing", "queueFrozen",
    }

    def apply_provider_updates(provider, body):
        """Validate and apply provider profile/queue settings to the
        record in place. Shared by the owner settings endpoint and the
        admin provider-management endpoint. Raises ApiError on bad input."""
        if "status" in body:
            if not isinstance(body["status"], str) or body["status"] not in {"Open", "Paused"}:
                raise ApiError(400, "Status must be Open or Paused.")
            if body["status"] == "Open":
                ensure_provider_can_operate(provider)
            provider["status"] = body["status"]
        for key, limit in (("name", 120), ("hours", 100)):
            if key in body:
                if not isinstance(body[key], str) or not body[key].strip() or len(body[key].strip()) > limit:
                    raise ApiError(400, f"{key} must contain 1 to {limit} characters.")
                provider[key] = body[key].strip()
        if "address" in body:
            # Address is optional; an empty value clears it.
            if not isinstance(body["address"], str) or len(body["address"].strip()) > 200:
                raise ApiError(400, "address must be no longer than 200 characters.")
            provider["address"] = body["address"].strip()
        if {"country", "state", "city", "postalCode"} & set(body):
            # Location is edited as a set: a supplied country must be a
            # supported one, a supplied state must belong to the
            # resulting country, and empty values clear the fields
            # (listings created before these fields existed have none).
            new_country = body.get("country", provider.get("country") or "")
            new_state = body.get("state", provider.get("state") or "")
            new_city = body.get("city", provider.get("city") or "")
            new_postal = body.get("postalCode", provider.get("postalCode") or "")
            if not isinstance(new_country, str) or not isinstance(new_state, str) or not isinstance(new_city, str) or not isinstance(new_postal, str):
                raise ApiError(400, "Country, state, city, and ZIP / PIN code must be text.")
            new_country, new_state, new_city, new_postal = new_country.strip(), new_state.strip(), new_city.strip(), new_postal.strip()
            if new_country and new_country not in PROVIDER_LOCATIONS:
                raise ApiError(400, "Choose a valid country.")
            if new_state and (not new_country or new_state not in PROVIDER_LOCATIONS[new_country]):
                raise ApiError(400, "Choose the state for the selected country.")
            if len(new_city) > 100:
                raise ApiError(400, "City must be no longer than 100 characters.")
            if new_postal and not valid_postal_code(new_country, new_postal):
                raise ApiError(400, "Enter the 6-digit PIN code for India or the 5-digit ZIP code for the USA.")
            provider["country"] = new_country or None
            provider["state"] = new_state or None
            provider["city"] = new_city or None
            provider["postalCode"] = new_postal or None
        if "operationDays" in body:
            days = body["operationDays"]
            if not isinstance(days, list) or any(day not in WEEKDAY_CODES for day in days):
                raise ApiError(400, "Days open must be a list of weekday codes (Mon to Sun).")
            provider["operationDays"] = [day for day in WEEKDAY_CODES if day in days]
        if "description" in body:
            description = body["description"]
            if not isinstance(description, str) or len(description.strip()) > 160:
                raise ApiError(400, "Tagline must be no more than 160 characters.")
            provider["description"] = description.strip()
        if "category" in body:
            if not isinstance(body["category"], str) or body["category"] not in PROVIDER_CATEGORIES:
                raise ApiError(400, "Choose a valid business category.")
            provider["category"] = body["category"]
            provider["accent"], provider["icon"] = PROVIDER_CATEGORIES[body["category"]]
        if "contactEmail" in body:
            contact_email = body["contactEmail"]
            if not isinstance(contact_email, str):
                raise ApiError(400, "Business email must be a valid email address.")
            contact_email = contact_email.strip()
            if contact_email and not normalized_email(contact_email):
                raise ApiError(400, "Business email must be a valid email address.")
            provider["contactEmail"] = contact_email.casefold() or None
        if "contactPhone" in body:
            contact_phone = body["contactPhone"]
            if not isinstance(contact_phone, str):
                raise ApiError(400, "Business phone must be a valid international phone number.")
            contact_phone = contact_phone.strip()
            if contact_phone and not normalized_phone(contact_phone):
                raise ApiError(400, "Business phone must be a valid international phone number.")
            provider["contactPhone"] = normalized_phone(contact_phone) if contact_phone else None
        if "services" in body:
            services = body["services"]
            if (
                not isinstance(services, list)
                or len(services) > 20
                or any(not isinstance(service, str) for service in services)
                or any(not service.strip() or len(service.strip()) > 60 for service in services)
            ):
                raise ApiError(400, "Services must be a list of up to 20 names.")
            provider["services"] = [service.strip() for service in services]
        if "serviceDuration" in body:
            duration = body["serviceDuration"]
            if not isinstance(duration, int) or isinstance(duration, bool) or not 1 <= duration <= 180:
                raise ApiError(400, "Average service time must be between 1 and 180 minutes.")
            provider["serviceDuration"] = duration
            refresh_provider_metrics(provider)
        if "serviceDurations" in body:
            durations = body["serviceDurations"]
            if not isinstance(durations, dict) or len(durations) > 20:
                raise ApiError(400, "Service times must be an object mapping service names to minutes.")
            cleaned = {}
            for name, minutes in durations.items():
                if (
                    not isinstance(name, str)
                    or not name.strip()
                    or len(name.strip()) > 60
                    or not isinstance(minutes, int)
                    or isinstance(minutes, bool)
                    or not 1 <= minutes <= 180
                ):
                    raise ApiError(400, "Each service time must be between 1 and 180 minutes.")
                cleaned[name.strip()] = minutes
            provider["serviceDurations"] = cleaned
        for key in ("openTime", "closeTime"):
            if key in body:
                value = body[key]
                if value is None or value == "":
                    provider.pop(key, None)
                elif parse_hhmm(value) is None:
                    raise ApiError(400, "Opening and closing times must be in 24-hour HH:MM format.")
                else:
                    provider[key] = value.strip()
        if ("openTime" in body or "closeTime" in body) or provider.get("openTime") or provider.get("closeTime"):
            opening = parse_hhmm(provider.get("openTime"))
            closing = parse_hhmm(provider.get("closeTime"))
            if (opening is None) != (closing is None):
                raise ApiError(400, "Set both opening and closing times, or clear both.")
            if opening is not None and closing <= opening:
                raise ApiError(400, "Closing time must be after opening time.")
        if "timezone" in body:
            if not isinstance(body["timezone"], str) or body["timezone"] not in PROVIDER_TIMEZONES:
                raise ApiError(400, "Choose a valid timezone.")
            provider["timezone"] = body["timezone"]
        if "bufferMinutes" in body:
            buffer_minutes = body["bufferMinutes"]
            if not isinstance(buffer_minutes, int) or isinstance(buffer_minutes, bool) or not 0 <= buffer_minutes <= 240:
                raise ApiError(400, "Buffer minutes must be between 0 and 240.")
            provider["bufferMinutes"] = buffer_minutes
        if "staffCount" in body:
            staff_count = body["staffCount"]
            if not isinstance(staff_count, int) or isinstance(staff_count, bool) or not 1 <= staff_count <= 20:
                raise ApiError(400, "Staff count must be a whole number between 1 and 20.")
            provider["staffCount"] = staff_count
        if "carryForwardQueue" in body:
            if not isinstance(body["carryForwardQueue"], bool):
                raise ApiError(400, "Carry-forward must be true or false.")
            provider["carryForwardQueue"] = body["carryForwardQueue"]
        if "privateListing" in body:
            if not isinstance(body["privateListing"], bool):
                raise ApiError(400, "Private listing must be true or false.")
            provider["privateListing"] = body["privateListing"]
        if "queueFrozen" in body:
            if not isinstance(body["queueFrozen"], bool):
                raise ApiError(400, "Queue frozen must be true or false.")
            provider["queueFrozen"] = body["queueFrozen"]
            log.info("queue.freeze provider=%s frozen=%s", provider["id"], body["queueFrozen"])
        if "services" in body or "serviceDuration" in body or "serviceDurations" in body:
            # Keep per-service times in step with the final service list:
            # drop times for services that no longer exist, and drop times
            # that just repeat the average (the fallback covers those).
            average = max(1, int(provider.get("serviceDuration", 15)))
            kept = {
                name: minutes
                for name, minutes in provider_service_minutes(provider).items()
                if name in (provider.get("services") or []) and minutes != average
            }
            if kept:
                provider["serviceDurations"] = kept
            else:
                provider.pop("serviceDurations", None)
            refresh_provider_metrics(provider)

    @app.patch("/api/providers/<provider_id>")
    def update_provider(provider_id):
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ApiError(400, "Request body must be a JSON object.")
        if not body or set(body) - PROVIDER_UPDATE_FIELDS:
            raise ApiError(400, "Only provider profile and queue settings can be changed.")
        with store.transaction():
            store.lock_providers([provider_id])
            _, provider = require_owned_provider(provider_id)
            apply_provider_updates(provider, body)
            store.put("providers", str(provider["id"]), provider, provider)
            log.info("provider.update provider=%s fields=%s", provider["id"], ",".join(sorted(body)))
            return jsonify(providers=store.list("providers"))

    @app.get("/api/admin/providers/<provider_id>")
    def admin_provider_detail(provider_id):
        require_admin()
        provider = provider_with_contact(require_provider(provider_id))
        return jsonify(provider=provider)

    @app.patch("/api/admin/providers/<provider_id>")
    def admin_update_provider(provider_id):
        require_admin()
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ApiError(400, "Request body must be a JSON object.")
        if not body or set(body) - PROVIDER_UPDATE_FIELDS:
            raise ApiError(400, "Only provider profile and queue settings can be changed.")
        with store.transaction():
            store.lock_providers([provider_id])
            provider = require_provider(provider_id)
            apply_provider_updates(provider, body)
            store.put("providers", str(provider["id"]), provider, provider)
            log.info("provider.admin_update provider=%s fields=%s", provider["id"], ",".join(sorted(body)))
            return jsonify(provider=provider_with_contact(provider))

    @app.delete("/api/admin/providers/<provider_id>")
    def admin_delete_provider(provider_id):
        require_admin()
        provider = store.get("providers", provider_id)
        if provider is None:
            raise ApiError(404, "Provider not found.")
        photo_id = provider.get("photoId")
        owner_id = provider.get("ownerId")
        with store.transaction():
            store.delete_provider(str(provider["id"]))
            if owner_id:
                owner = store.get("users", str(owner_id))
                if owner is not None and str(owner.get("providerId") or "") == str(provider["id"]):
                    owner["providerId"] = None
                    index_entry = {key: value for key, value in owner.items() if key != "passwordHash"}
                    store.put("users", str(owner["id"]), owner, index_entry)
        if isinstance(photo_id, str) and re.fullmatch(r"[a-f0-9]{32}\.jpg", photo_id):
            delete_provider_photo(photo_id)
        log.info("provider.deleted provider=%s by=admin", provider["id"])
        return jsonify(ok=True)

    @app.post("/api/admin/providers/<provider_id>/photo")
    def admin_update_provider_photo(provider_id):
        require_admin()
        provider = store.get("providers", provider_id)
        if provider is None:
            raise ApiError(404, "Provider not found.")
        return jsonify(provider=provider_with_contact(replace_provider_photo(str(provider["id"]))))

    @app.delete("/api/admin/providers/<provider_id>/photo")
    def admin_remove_provider_photo(provider_id):
        require_admin()
        previous_photo_id = None
        with store.transaction():
            store.lock_providers([provider_id])
            provider = store.get("providers", provider_id)
            if provider is None:
                raise ApiError(404, "Provider not found.")
            previous_photo_id = provider.pop("photoId", None)
            store.put("providers", str(provider["id"]), provider, provider)
        if isinstance(previous_photo_id, str) and re.fullmatch(r"[a-f0-9]{32}\.jpg", previous_photo_id):
            delete_provider_photo(previous_photo_id)
        return jsonify(provider=provider_with_contact(provider))

    @app.get("/api/admin/providers/<provider_id>/queues")
    def admin_provider_queues(provider_id):
        require_admin()
        provider = require_provider(provider_id)
        queue_status = request.args.get("status", "all")
        all_entries = [
            entry for entry in store.list("queues")
            if str(entry.get("providerId")) == str(provider_id)
        ]
        if queue_status == "active":
            entries = active_provider_queues(provider_id)
        elif queue_status == "completed":
            entries = sorted(
                (entry for entry in all_entries if entry.get("status") == "completed"),
                key=lambda entry: entry.get("completedAt", ""), reverse=True,
            )
        elif queue_status == "dequeued":
            entries = sorted(
                (entry for entry in all_entries if entry.get("status") == "no_show"),
                key=lambda entry: entry.get("removedAt", ""), reverse=True,
            )
        elif queue_status == "all":
            entries = sorted(
                all_entries, key=lambda entry: entry.get("createdAt", ""), reverse=True,
            )[:200]
        else:
            raise ApiError(400, "Choose all, active, completed, or dequeued services.")
        return jsonify(queues=provider_queue_view(provider, entries))

    @app.post("/api/providers/<provider_id>/close-day")
    def close_provider_day(provider_id):
        if not CLIENT_ID.fullmatch(provider_id):
            raise ApiError(400, "A valid provider ID is required.")
        with store.transaction():
            store.lock_providers([provider_id])
            _, provider = require_owned_provider(provider_id)
            cleared = 0
            now = datetime.now(timezone.utc).isoformat()
            for entry in active_provider_queues(provider["id"]):
                if entry.get("status") != "waiting":
                    continue
                entry["status"] = "no_show"
                entry["buffer"] = False
                entry["removedAt"] = now
                entry["endedAt"] = now
                entry["removeReason"] = "day_end"
                store.put("queues", entry["id"], entry, entry)
                cleared += 1
                log.info("queue.day_cleared queue=%s provider=%s", entry["id"], provider["id"])
            provider["status"] = "Paused"
            provider["queueFrozen"] = False
            provider["lastClosedDate"] = provider_local_now(provider).date().isoformat()
            store.put("providers", str(provider["id"]), provider, provider)
            log.info("queue.day_closed provider=%s cleared=%s", provider["id"], cleared)
        return jsonify(ok=True, cleared=cleared)

    @app.patch("/api/providers/<provider_id>/queues/<queue_id>")
    def update_provider_queue(provider_id, queue_id):
        body = request.get_json(silent=True)
        if (
            not isinstance(body, dict)
            or not isinstance(body.get("action"), str)
            or body["action"] not in {"serve", "complete", "remove", "restore", "unserve"}
            or set(body) - {"action", "reason"}
        ):
            raise ApiError(400, "Choose serve, complete, remove, restore, or unserve.")
        if not CLIENT_ID.fullmatch(queue_id):
            raise ApiError(400, "A valid queue ID is required.")
        with store.transaction():
            store.lock_providers([provider_id])
            _, provider = require_owned_provider(provider_id)
            apply_day_rollover(provider)
            queue = store.get("queues", queue_id)
            if not queue or str(queue.get("providerId")) != provider_id:
                raise ApiError(404, "Queue entry not found.")
            if body["action"] == "serve":
                ensure_provider_can_operate(provider)
                if queue.get("status") != "waiting":
                    raise ApiError(409, "Only waiting customers can be started.")
                if sum(1 for entry in active_provider_queues(provider_id) if entry.get("status") == "serving") >= provider_staff_limit(provider):
                    raise ApiError(409, "All your staff are busy. Complete a service before starting another.")
                queue["status"] = "serving"
                queue["startedAt"] = datetime.now(timezone.utc).isoformat()
                queue["arrivedAt"] = queue.get("arrivedAt") or queue["startedAt"]
                queue.pop("demotedAt", None)
                queue.pop("lastMove", None)
                record_prediction_outcome(queue)
            elif body["action"] == "unserve":
                # Service started by mistake: back to the front of the
                # waiting line, still checked in.
                if queue.get("status") != "serving":
                    raise ApiError(409, "Only a customer currently being served can go back to waiting.")
                queue["status"] = "waiting"
                queue.pop("startedAt", None)
                waiting = waiting_line(active_provider_queues(provider_id))
                if waiting:
                    queue["orderKey"] = entry_order_key(waiting[0]) - 60
                queue["buffer"] = False
                log_order_change(queue, "back_to_waiting", to_position=1)
            elif body["action"] == "complete":
                if queue.get("status") != "serving":
                    raise ApiError(409, "Only a customer currently being served can be completed.")
                queue["status"] = "completed"
                queue["completedAt"] = datetime.now(timezone.utc).isoformat()
                record_service_time(provider, queue)
            elif body["action"] == "remove":
                if queue.get("status") != "waiting":
                    raise ApiError(409, "Only waiting customers can be removed from the queue.")
                reason = body.get("reason")
                if reason not in {"no_show", "removed"}:
                    reason = "no_show"
                queue["status"] = "no_show"
                queue["buffer"] = False
                queue["removedAt"] = datetime.now(timezone.utc).isoformat()
                queue["endedAt"] = queue["removedAt"]
                queue["removeReason"] = reason
                log.info(
                    "queue.remove queue=%s provider=%s reason=%s",
                    queue["id"],
                    provider["id"],
                    reason,
                )
            else:  # restore (from dequeued, or a mistaken completion)
                if queue.get("status") not in {"no_show", "completed"}:
                    raise ApiError(409, "Only dequeued or completed customers can be brought back.")
                was_completed = queue.get("status") == "completed"
                customer_id = queue.get("customerId")
                if customer_id and any(
                    entry.get("customerId") == customer_id and entry["id"] != queue["id"]
                    for entry in active_provider_queues(provider_id)
                ):
                    raise ApiError(409, "This customer is already in the queue.")
                now_utc = datetime.now(timezone.utc)
                queue["status"] = "waiting"
                queue["createdAt"] = now_utc.isoformat()
                # Restored because they showed up: checked in, end of line.
                queue["arrivedAt"] = now_utc.isoformat()
                queue["orderKey"] = now_utc.timestamp()
                for field in ("startedAt", "completedAt", "completedBy", "endedAt", "removedAt", "removeReason", "carriedOver", "demotedAt", "lastMove"):
                    queue.pop(field, None)
                if was_completed:
                    # The recorded service time stays in the averages;
                    # only the customer's place is restored.
                    log_order_change(queue, "restored_from_completed")
                active = active_provider_queues(provider_id)
                wait_minutes = total_wait_minutes(provider, active)
                queue["peopleAhead"] = len(active)
                queue["wait"] = wait_minutes
                queue["predictedWaitMinutes"] = wait_minutes
                queue["predictedTurnAt"] = (now_utc + timedelta(minutes=wait_minutes)).isoformat()
                queue["buffer"] = not entry_fits_capacity(
                    provider, active, visit_minutes(provider, queue.get("service"))
                )
                log.info("queue.restore queue=%s provider=%s", queue["id"], provider["id"])
            store.put("queues", queue["id"], queue, queue)
            if body["action"] in {"complete", "remove"}:
                promote_buffer_entries(provider)
            if body["action"] != "remove":
                log.info(
                    "queue.%s queue=%s provider=%s",
                    body["action"],
                    queue["id"],
                    provider["id"],
                )
            refresh_provider_metrics(provider)
            store.put("providers", str(provider["id"]), provider, provider)
            return jsonify(queue=queue, providers=store.list("providers"))

    @app.post("/api/providers/<provider_id>/queues/<queue_id>/arrived")
    def mark_queue_arrived(provider_id, queue_id):
        # Provider-side check-in only: the provider can see the customer
        # at the counter. A customer-side button would be tapped from
        # home and defeat the late rule.
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict) or set(body) - {"arrived"}:
            raise ApiError(400, "Send arrived as true or false.")
        arrived = body.get("arrived", True)
        if not isinstance(arrived, bool):
            raise ApiError(400, "Send arrived as true or false.")
        if not CLIENT_ID.fullmatch(queue_id):
            raise ApiError(400, "A valid queue ID is required.")
        with store.transaction():
            store.lock_providers([provider_id])
            _, provider = require_owned_provider(provider_id)
            queue = store.get("queues", queue_id)
            if not queue or str(queue.get("providerId")) != provider_id:
                raise ApiError(404, "Queue entry not found.")
            if queue.get("status") != "waiting":
                raise ApiError(409, "Only waiting customers can be marked arrived.")
            if arrived:
                queue["arrivedAt"] = queue.get("arrivedAt") or datetime.now(timezone.utc).isoformat()
                queue.pop("demotedAt", None)
                log_order_change(queue, "arrived")
            else:
                queue.pop("arrivedAt", None)
                log_order_change(queue, "arrival_removed")
            store.put("queues", queue["id"], queue, queue)
            log.info(
                "queue.arrived queue=%s provider=%s arrived=%s",
                queue["id"], provider["id"], arrived,
            )
            return jsonify(ok=True, arrived=arrived)

    MOVE_REASONS = {
        "Customer arrived — genuine delay",
        "Senior citizen / medical",
        "Regular customer",
        "Our mistake",
        "Other",
    }

    @app.post("/api/providers/<provider_id>/queues/<queue_id>/move")
    def move_queue_entry(provider_id, queue_id):
        # Provider reorder (up or down) with a mandatory justification.
        # The reason is the fairness guardrail: moving someone is
        # allowed, silently is not. Every move lands in the entry's
        # order history and the Reports queue-changes list, and keeps a
        # one-step undo snapshot for mistaken clicks.
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or set(body) - {"target", "reason", "note"}:
            raise ApiError(400, "Send a target position and a reason.")
        reason = body.get("reason")
        if not isinstance(reason, str) or reason.strip() not in MOVE_REASONS:
            raise ApiError(400, "Choose a reason for moving this customer.")
        note = body.get("note") or ""
        if not isinstance(note, str) or len(note.strip()) > 200:
            raise ApiError(400, "Note must be no longer than 200 characters.")
        if reason.strip() == "Other" and not note.strip():
            raise ApiError(400, "Add a short note when the reason is Other.")
        if not CLIENT_ID.fullmatch(queue_id):
            raise ApiError(400, "A valid queue ID is required.")
        with store.transaction():
            store.lock_providers([provider_id])
            _, provider = require_owned_provider(provider_id)
            ensure_provider_can_operate(provider)
            queue = store.get("queues", queue_id)
            if not queue or str(queue.get("providerId")) != provider_id:
                raise ApiError(404, "Queue entry not found.")
            if queue.get("status") != "waiting" or queue.get("buffer"):
                raise ApiError(409, "Only waiting customers in the regular queue can be moved.")
            waiting = waiting_line(active_provider_queues(provider_id))
            current = next(
                (index for index, item in enumerate(waiting) if item["id"] == queue_id),
                None,
            )
            if current is None:
                raise ApiError(409, "This customer is no longer in the waiting line.")
            target = body.get("target")
            if target == "next":
                target_index = 0
            elif target == "up":
                target_index = current - 1
            elif target == "down":
                target_index = current + 1
            elif target == "end":
                target_index = len(waiting) - 1
            elif isinstance(target, int) and not isinstance(target, bool):
                target_index = target - 1
            else:
                raise ApiError(400, "Choose where to move this customer.")
            if target_index < 0 or target_index >= len(waiting) or target_index == current:
                raise ApiError(400, "Choose a different position for this customer.")
            queue["lastMove"] = {
                "orderKey": entry_order_key(queue),
                "from": current + 1,
                "to": target_index + 1,
                "at": datetime.now(timezone.utc).isoformat(),
            }
            if target_index == 0:
                queue["orderKey"] = entry_order_key(waiting[0]) - 60
            elif target_index == len(waiting) - 1 and target_index > current:
                queue["orderKey"] = entry_order_key(waiting[-1]) + 60
            else:
                # Neighbours in the line without this entry, so moving
                # down lands between the right pair too.
                others = [item for item in waiting if item["id"] != queue_id]
                before = entry_order_key(others[target_index - 1])
                after = entry_order_key(others[target_index])
                if after - before < 0.0001:
                    # Keys squeezed together by repeated moves: respace
                    # the whole line, preserving order, then retry.
                    base = entry_order_key(waiting[0])
                    for offset, item in enumerate(waiting):
                        item["orderKey"] = base + offset * 60
                        store.put("queues", item["id"], item, item)
                    queue["lastMove"]["orderKey"] = base + current * 60
                    others = [item for item in waiting if item["id"] != queue_id]
                    before = entry_order_key(others[target_index - 1])
                    after = entry_order_key(others[target_index])
                queue["orderKey"] = (before + after) / 2
            moving_up = target_index < current
            if moving_up:
                # They are at the counter asking, so they have arrived.
                queue["arrivedAt"] = queue.get("arrivedAt") or datetime.now(timezone.utc).isoformat()
                queue.pop("demotedAt", None)
            log_order_change(
                queue, "upgrade" if moving_up else "move_down",
                from_position=current + 1, to_position=target_index + 1,
                reason=reason.strip(), note=note.strip() or None,
            )
            store.put("queues", queue["id"], queue, queue)
            refresh_predicted_turn(provider, queue)
            store.put("queues", queue["id"], queue, queue)
            refresh_provider_metrics(provider)
            store.put("providers", str(provider["id"]), provider, provider)
            log.info(
                "queue.move queue=%s provider=%s from=%s to=%s reason=%s",
                queue["id"], provider["id"], current + 1, target_index + 1,
                reason.strip(),
            )
            return jsonify(ok=True, fromPosition=current + 1, toPosition=target_index + 1)

    @app.post("/api/providers/<provider_id>/queues/<queue_id>/undo-move")
    def undo_queue_move(provider_id, queue_id):
        # One-step undo for a mistaken reorder: restores the exact order
        # key from before the last provider move. No reason needed; the
        # undo itself is logged.
        if not CLIENT_ID.fullmatch(queue_id):
            raise ApiError(400, "A valid queue ID is required.")
        with store.transaction():
            store.lock_providers([provider_id])
            _, provider = require_owned_provider(provider_id)
            queue = store.get("queues", queue_id)
            if not queue or str(queue.get("providerId")) != provider_id:
                raise ApiError(404, "Queue entry not found.")
            last_move = queue.get("lastMove")
            if queue.get("status") != "waiting" or not isinstance(last_move, dict) \
                    or not isinstance(last_move.get("orderKey"), (int, float)):
                raise ApiError(409, "There is no move to undo for this customer.")
            waiting = waiting_line(active_provider_queues(provider_id))
            current = next(
                (index for index, item in enumerate(waiting) if item["id"] == queue_id),
                None,
            )
            queue["orderKey"] = float(last_move["orderKey"])
            queue.pop("lastMove", None)
            log_order_change(
                queue, "undo_move",
                from_position=(current + 1) if current is not None else None,
                to_position=last_move.get("from"),
            )
            store.put("queues", queue["id"], queue, queue)
            refresh_predicted_turn(provider, queue)
            store.put("queues", queue["id"], queue, queue)
            refresh_provider_metrics(provider)
            store.put("providers", str(provider["id"]), provider, provider)
            log.info("queue.undo_move queue=%s provider=%s", queue["id"], provider["id"])
            return jsonify(ok=True)

    @app.post("/api/favorites/<provider_id>")
    def add_favorite(provider_id):
        user = require_user()
        with store.transaction():
            provider = require_provider(provider_id)
            favorites = [str(item) for item in user.get("favoriteProviderIds", [])]
            if provider_id not in favorites:
                favorites.append(provider_id)
            user["favoriteProviderIds"] = favorites
            index_entry = {key: value for key, value in user.items() if key != "passwordHash"}
            store.put("users", user["id"], user, index_entry)
        return jsonify(favoriteProviderIds=favorites)

    @app.delete("/api/favorites/<provider_id>")
    def remove_favorite(provider_id):
        user = require_user()
        with store.transaction():
            require_provider(provider_id)
            favorites = [str(item) for item in user.get("favoriteProviderIds", []) if str(item) != provider_id]
            user["favoriteProviderIds"] = favorites
            index_entry = {key: value for key, value in user.items() if key != "passwordHash"}
            store.put("users", user["id"], user, index_entry)
        return jsonify(favoriteProviderIds=favorites)

    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5000)
