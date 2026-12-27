"""
The visitor's real address, for request limits and logs.

Railway's edge replaces X-Real-IP (and X-Forwarded-For) on every request it forwards, so a
visitor can't choose their own value. Railway's guidance is to key limits on X-Real-IP. We fall
back to the first X-Forwarded-For entry, then the socket address (local runs and tests).
"""
from fastapi import Request


def client_ip(request: Request) -> str:
    real = (request.headers.get("x-real-ip") or "").strip()
    if real:
        return real
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        first = fwd.split(",")[0].strip()
        if first:
            return first
    return request.client.host if request.client else "unknown"
