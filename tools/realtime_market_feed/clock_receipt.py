"""Acquire one bounded HTTPS clock observation from an owner-pinned source."""
import json
import re
from secrets import token_hex
from time import monotonic_ns, time_ns
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from tools.realtime_market_feed.forward_research import _need

METHOD = "HTTPS_NONCE_TIME_V1"
MAX_OFFSET_US = 10_000
MAX_CLOCK_AGE_MS = 60_000


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, newurl):
        return None


def fetch(url, nonce):
    opener = build_opener(ProxyHandler({}), NoRedirect())
    request = Request(url + "?nonce=" + nonce, headers={"Cache-Control": "no-store"})
    deadline = monotonic_ns() + 1_000_000_000
    raw = bytearray()
    with opener.open(request, timeout=1) as response:
        while len(raw) < 513:
            _need(monotonic_ns() <= deadline, "CONTINUOUS_CLOCK_RESPONSE_TIMEOUT")
            chunk = response.read1(513 - len(raw))
            if not chunk:
                break
            raw.extend(chunk)
    _need(0 < len(raw) <= 512, "CONTINUOUS_CLOCK_RESPONSE_SCOPE")
    return json.loads(raw)


def validate_source(source):
    _need(type(source) is dict and set(source) == {"method", "url"}
          and source["method"] == METHOD and type(source["url"]) is str,
          "CONTINUOUS_CLOCK_SOURCE_SCOPE")
    _need(re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?/[A-Za-z0-9_./-]+",
                       source["url"]) is not None, "CONTINUOUS_CLOCK_SOURCE_SCOPE")
    _need(urlsplit(source["url"]).hostname is not None, "CONTINUOUS_CLOCK_SOURCE_SCOPE")


def acquire(source, grant_pin, source_pin, close_ms):
    validate_source(source)
    nonce = token_hex(32)
    start_mono = monotonic_ns()
    start_wall = time_ns()
    try:
        reply = fetch(source["url"], nonce)
    except (OSError, ValueError) as exc:
        raise ValueError("CONTINUOUS_CLOCK_MEASUREMENT_UNAVAILABLE") from exc
    end_wall = time_ns()
    elapsed = monotonic_ns() - start_mono
    _need(type(reply) is dict and set(reply) == {"nonce", "unix_time_us"}
          and reply["nonce"] == nonce and type(reply["unix_time_us"]) is int
          and 0 <= elapsed and 0 <= end_wall - start_wall <= elapsed
          and elapsed - (end_wall - start_wall) < 1_000_000,
          "CONTINUOUS_CLOCK_MEASUREMENT_INVALID")
    midpoint_us = (start_wall + end_wall) // 2000
    return dict(schema="aql.continuous-clock-receipt.v1", method=METHOD,
                grant_sha256=grant_pin, source_sha256=source_pin, close_ms=close_ms,
                nonce=nonce, measured_ms=end_wall // 1_000_000,
                offset_us=reply["unix_time_us"] - midpoint_us,
                uncertainty_us=(elapsed + 1999) // 2000 + 1000,
                orders=0, trading_authority="NONE")


def verify(receipt, *, grant_pin, source_pin, close_ms, issued_ms, now_ms):
    _need(type(receipt) is dict and receipt.get("schema") == "aql.continuous-clock-receipt.v1"
          and receipt.get("method") == METHOD and receipt.get("grant_sha256") == grant_pin
          and receipt.get("source_sha256") == source_pin and receipt.get("close_ms") == close_ms
          and receipt.get("orders") == 0 and receipt.get("trading_authority") == "NONE",
          "CONTINUOUS_CLOCK_RECEIPT_UNBOUND")
    measured = receipt.get("measured_ms")
    offset = receipt.get("offset_us")
    uncertainty = receipt.get("uncertainty_us")
    _need(type(measured) is int and issued_ms <= measured <= now_ms
          and (close_ms is None or measured >= close_ms)
          and type(offset) is int and type(uncertainty) is int and uncertainty > 0,
          "CONTINUOUS_CLOCK_MEASUREMENT_INVALID")
    _need(now_ms - measured <= MAX_CLOCK_AGE_MS, "CONTINUOUS_CLOCK_MEASUREMENT_STALE")
    _need(abs(offset) + uncertainty < MAX_OFFSET_US, "CONTINUOUS_CLOCK_OFFSET_TOO_HIGH")
