"""
Request limits for the whole app, keyed on the visitor's real address (see client_ip).

Two kinds of limit:

1. How often one address may call a path (RATE_RULES). Generous for people, tight for
   sign-in forms, so password guessing and scripted floods get a 429.

2. How many FAILURES one address may cause on sensitive paths (FAILURE_RULES): wrong
   passwords or codes (401/403), and links that don't exist (404). Past the limit, that
   address gets a 429 on those paths for the rest of the window, even with the right
   answer, so guessing links, access codes, codes or the admin key doesn't pay.

This sits on top of the per-account lockout in bank_portal (5 wrong tries locks that account
for 15 minutes) and the per-route limits already in apply, widget and partner_v1.

Counts live in this process unless REDIS_URL is set (see app.engine.ratelimit); that is
correct while Railway runs one replica.
"""
import logging

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from app.core.client_ip import client_ip
from app.engine.ratelimit import SlidingWindowLimiter

log = logging.getLogger(__name__)

ADMIN_PREFIXES = ("/admin", "/intake", "/package", "/applications")


def _rule(name, methods, prefixes, limit, window):
    return {"methods": methods, "prefixes": prefixes,
            "limiter": SlidingWindowLimiter(limit=limit, window_seconds=window, name=f"g_{name}")}


# Every matching rule must allow the request. Methods None = any method.
RATE_RULES = [
    _rule("all", None, ("/",), 600, 60),                                         # anything, one address
    _rule("login_m", {"POST"}, ("/bank-portal/login", "/bank-portal/activate"), 10, 60),
    _rule("login_h", {"POST"}, ("/bank-portal/login", "/bank-portal/activate"), 40, 3600),
    _rule("vault", None, ("/vault/",), 60, 60),
    _rule("bank_api", None, ("/bank/api/",), 120, 60),                           # dashboard polls every 15s
    _rule("lender_get", {"GET"}, ("/lender-status/",), 60, 60),                  # page polls every 15s
    _rule("lender_post", {"POST"}, ("/lender-status/",), 20, 60),
    _rule("checkin", None, ("/checkin/",), 30, 60),
    _rule("admin", None, ADMIN_PREFIXES, 60, 60),
]

# (statuses that count as a failure, path prefixes, failures allowed per window)
FAILURE_RULES = [
    {"name": "auth", "statuses": {401, 403}, "limit": 20, "window": 900,
     "prefixes": ("/bank-portal/login", "/bank-portal/activate", "/vault/", "/bank/api/") + ADMIN_PREFIXES},
    {"name": "links", "statuses": {404}, "limit": 30, "window": 900,
     "prefixes": ("/lender-status/", "/checkin/", "/widget/", "/vault/")},
]
for _f in FAILURE_RULES:
    _f["limiter"] = SlidingWindowLimiter(limit=_f["limit"], window_seconds=_f["window"], name=f"gf_{_f['name']}")

EXEMPT = ("/widget/embed.js",)


def _matches(path, prefixes):
    return any(path == p.rstrip("/") or path.startswith(p) for p in prefixes)


def _too_many(path, seconds):
    headers = {"Retry-After": str(int(seconds))}
    if path.startswith(("/lender-status/", "/checkin/", "/apply")) or path == "/bank":
        return Response("<!DOCTYPE html><html><body style='font-family:sans-serif;max-width:560px;margin:60px auto'>"
                        "<h2>Please wait a moment</h2><p>Too many requests came from your connection. "
                        "Try again in a few minutes.</p></body></html>",
                        status_code=429, media_type="text/html", headers=headers)
    return JSONResponse({"detail": "Too many requests. Please wait a few minutes and try again."},
                        status_code=429, headers=headers)


class RequestGuard(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        path = request.url.path
        if path.startswith(EXEMPT):
            return await call_next(request)
        ip = client_ip(request)

        for f in FAILURE_RULES:
            if _matches(path, f["prefixes"]) and f["limiter"].count(ip) >= f["limit"]:
                log.warning("request guard: %s blocked on %s after repeated failures", ip, f["name"])
                return _too_many(path, f["window"])

        for r in RATE_RULES:
            if (r["methods"] is None or request.method in r["methods"]) and _matches(path, r["prefixes"]):
                if not r["limiter"].allow(ip):
                    log.warning("request guard: %s over the %s limit", ip, r["limiter"].name)
                    return _too_many(path, r["limiter"].window)

        response = await call_next(request)

        for f in FAILURE_RULES:
            if response.status_code in f["statuses"] and _matches(path, f["prefixes"]):
                f["limiter"].record(ip)

        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response
