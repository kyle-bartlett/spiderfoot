"""Focused, on-demand lookups with explicit per-source coverage."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

import dns.resolver
import phonenumbers
import requests
from phonenumbers import carrier, geocoder

_DOMAIN_RE = re.compile(
    r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)
_USERNAME_RE = re.compile(r"[a-z0-9_.-]{1,128}$")
_EMAIL_RE = re.compile(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@([a-z0-9.-]+\.[a-z]{2,63})$")
_SOCIAL_DOMAINS = {
    "behance.net", "bsky.app", "dribbble.com", "facebook.com", "flickr.com",
    "github.com", "gitlab.com", "instagram.com", "kaggle.com", "keybase.io",
    "leetcode.com", "mastodon.social", "medium.com", "npmjs.com", "pinterest.com",
    "producthunt.com", "pypi.org", "quora.com", "reddit.com", "snapchat.com",
    "soundcloud.com", "stackoverflow.com", "steamcommunity.com", "substack.com",
    "t.me", "threads.com", "threads.net", "tiktok.com", "tumblr.com", "twitch.tv",
    "twitter.com", "vimeo.com", "x.com", "youtube.com",
}
_SOCIAL_PREFIXES = {"profile", "photos", "user", "users", "orgs", "groups"}


_SOURCE_STATUSES = ("found", "not_found", "failed", "blocked", "not_checked", "pending")
_BLOCKED_HTTP_STATUSES = {401, 403, 407, 408, 409, 423, 425, 429, 451}
_CHALLENGE_MARKERS = (
    "just a moment", "verify you are human", "checking your browser", "cf-chl",
    "captcha", "anti-bot", "request blocked", "too many requests", "attention required",
)


def _is_challenge(content: str) -> bool:
    lowered = (content or "").lower()
    return any(marker in lowered for marker in _CHALLENGE_MARKERS)


def classify_api_response(status_code: int, content: str, missing_statuses: tuple[int, ...] = ()) -> str:
    """Classify an API response without turning errors into misses."""
    if status_code in _BLOCKED_HTTP_STATUSES:
        return "blocked"
    if _is_challenge(content):
        return "blocked"
    if status_code in missing_statuses:
        return "not_found"
    if status_code < 200 or status_code >= 400:
        return "failed"
    return "found"


def classify_wmn_response(site: dict, status_code: int, content: str) -> str:
    """Apply WhatsMyName's existence/missing signatures conservatively."""
    if status_code in _BLOCKED_HTTP_STATUSES:
        return "blocked"
    if _is_challenge(content):
        return "blocked"
    expected_code = int(site.get("e_code", 200))
    missing_code = int(site.get("m_code", 404))
    expected_string = site.get("e_string") or ""
    missing_string = site.get("m_string") or ""
    has_expected = bool(expected_string) and expected_string in content
    has_missing = bool(missing_string) and missing_string in content
    expected_redirect = expected_code in {301, 302} and not expected_string

    if status_code == expected_code and (has_expected or expected_redirect) and not has_missing:
        return "found"
    missing_is_definitive = (expected_code != missing_code or expected_string) and not (
        expected_code == missing_code and not missing_string
    )
    if status_code == missing_code and (not missing_string or has_missing) and missing_is_definitive:
        return "not_found"
    return "failed"


_FAST_WMN_NAMES = {
    "Behance", "Bluesky Username", "Docker Hub (User)", "Dribbble", "Facebook",
    "Flickr", "GitHub (User)", "Gravatar", "Hacker News", "Instagram", "Kaggle",
    "Keybase", "LeetCode", "Mastodon API", "Medium", "Pinterest", "Producthunt",
    "Quora", "Reddit", "Snapchat", "SoundCloud", "Spotify", "StackOverflow", "Steam",
    "Substack", "Telegram", "Threads", "TikTok", "Twitch", "Vimeo", "X",
    "YouTube User2", "npm", "pypi", "tumblr",
}


def select_wmn_sites(sites: list[dict], mode: str) -> list[dict]:
    """Select a curated fast profile set or every valid WhatsMyName site."""
    if mode not in {"fast", "full"}:
        raise ValueError("Lookup mode must be fast or full")
    valid_sites = [site for site in sites if site.get("valid", True) is not False]
    if mode == "full":
        return valid_sites
    return [site for site in valid_sites if site.get("name") in _FAST_WMN_NAMES]


class RequestsHttpClient:
    """Small requests adapter used by all remote source connectors."""

    def request(self, method: str, url: str, **kwargs):
        return requests.request(method, url, **kwargs)


class PhoneConnector:
    """Offline phone number validation and metadata."""

    def check(self, value: str) -> SourceOutcome:
        started = time.monotonic()
        try:
            number = phonenumbers.parse(value, None)
            valid = phonenumbers.is_valid_number(number)
            data = {
                "valid": valid,
                "region": geocoder.description_for_number(number, "en"),
                "carrier": carrier.name_for_number(number, "en"),
            }
            return SourceOutcome(
                source="Phone Validation",
                status="found" if valid else "not_found",
                detail="Offline phone validation",
                elapsed_ms=int((time.monotonic() - started) * 1000),
                data=data,
            )
        except Exception as exc:  # noqa: BLE001
            return SourceOutcome(
                source="Phone Validation",
                status="failed",
                detail=str(exc),
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )


class DnsConnector:
    """DNS A lookup with NXDOMAIN/NoAnswer as definitive misses."""

    def __init__(self, domain: str, resolver=None):
        self.domain = domain
        self.resolver = resolver or dns.resolver.Resolver()

    def check(self) -> SourceOutcome:
        started = time.monotonic()
        try:
            answers = self.resolver.resolve(self.domain, "A")
            records = [str(answer) for answer in answers]
            return SourceOutcome(
                source="DNS",
                status="found",
                detail="DNS A records returned",
                elapsed_ms=int((time.monotonic() - started) * 1000),
                data={"records": records},
            )
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer) as exc:
            return SourceOutcome(
                source="DNS",
                status="not_found",
                detail=type(exc).__name__,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
        except Exception as exc:  # noqa: BLE001
            return SourceOutcome(
                source="DNS",
                status="failed",
                detail=f"{type(exc).__name__}: {exc}"[:500],
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )


class HttpResourceConnector:
    """HTTP/URL response check with explicit challenge and error states."""

    def __init__(self, source: str, url: str, http_client=None, timeout: float = 5):
        self.source = source
        self.url = url
        self.http_client = http_client or RequestsHttpClient()
        self.timeout = timeout

    def check(self) -> SourceOutcome:
        started = time.monotonic()
        response = self.http_client.request(
            "GET",
            self.url,
            headers={"User-Agent": "SpiderFoot QuickLookup"},
            timeout=self.timeout,
            allow_redirects=True,
        )
        content = response.text or ""
        status = classify_api_response(response.status_code, content, missing_statuses=(404, 410))
        evidence_url = getattr(response, "url", self.url) if status == "found" else None
        return SourceOutcome(
            source=self.source,
            status=status,
            evidence_url=evidence_url,
            http_status=response.status_code,
            detail=f"HTTP resource response: {status}",
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )


class IpApiConnector:
    """ip-api geolocation source with its JSON status discriminator."""

    def __init__(self, ip: str, http_client=None, timeout: float = 5):
        self.ip = ip
        self.http_client = http_client or RequestsHttpClient()
        self.timeout = timeout

    def check(self) -> SourceOutcome:
        started = time.monotonic()
        url = f"http://ip-api.com/json/{quote(self.ip, safe='')}"
        response = self.http_client.request(
            "GET", url, headers={"Accept": "application/json"}, timeout=self.timeout,
        )
        content = response.text or ""
        status = classify_api_response(response.status_code, content)
        data = None
        if status == "found":
            try:
                data = json.loads(content)
                if not isinstance(data, dict) or data.get("status") != "success":
                    status = "failed"
            except (TypeError, ValueError):
                status = "failed"
        return SourceOutcome(
            source="ip-api",
            status=status,
            evidence_url=url if status == "found" else None,
            http_status=response.status_code,
            detail=(data or {}).get("message") if isinstance(data, dict) else f"ip-api response: {status}",
            elapsed_ms=int((time.monotonic() - started) * 1000),
            data=data if status == "found" else None,
        )


class JsonApiConnector:
    """A JSON source with explicit missing, block, and schema handling."""

    def __init__(
        self,
        source: str,
        url: str,
        http_client=None,
        timeout: float = 5,
        missing_statuses: tuple[int, ...] = (),
        required_keys: tuple[str, ...] = (),
        headers: dict | None = None,
    ):
        self.source = source
        self.url = url
        self.http_client = http_client or RequestsHttpClient()
        self.timeout = timeout
        self.missing_statuses = missing_statuses
        self.required_keys = required_keys
        self.headers = headers

    def check(self) -> SourceOutcome:
        started = time.monotonic()
        headers = {"Accept": "application/json", "User-Agent": "SpiderFoot QuickLookup"}
        headers.update(self.headers or {})
        response = self.http_client.request(
            "GET", self.url, headers=headers, timeout=self.timeout, allow_redirects=True,
        )
        content = response.text or ""
        status = classify_api_response(response.status_code, content, self.missing_statuses)
        data = None
        if status == "found":
            try:
                data = json.loads(content)
            except (TypeError, ValueError):
                status = "failed"
            if not isinstance(data, dict) or self.required_keys and not any(key in data for key in self.required_keys):
                status = "failed"
        return SourceOutcome(
            source=self.source,
            status=status,
            evidence_url=self.url if status == "found" else None,
            http_status=response.status_code,
            detail=f"JSON API response: {status}",
            elapsed_ms=int((time.monotonic() - started) * 1000),
            data=data if status == "found" else None,
        )


class WhatsMyNameConnector:
    """One WhatsMyName site check, including its native matching rules."""

    def __init__(self, site: dict, http_client=None, timeout: float = 5):
        self.site = site
        self.http_client = http_client or RequestsHttpClient()
        self.timeout = timeout

    def check(self, handle: str) -> SourceOutcome:
        account = handle.replace(self.site.get("strip_bad_char", ""), "") if self.site.get("strip_bad_char") else handle
        url = self.site["uri_check"].format(account=account)
        evidence_url = self.site.get("uri_pretty", url).format(account=account)
        post_body = self.site.get("post_body")
        headers = {"User-Agent": "SpiderFoot QuickLookup"}
        headers.update(self.site.get("headers") or {})
        started = time.monotonic()
        response = self.http_client.request(
            "POST" if post_body else "GET",
            url,
            headers=headers,
            data=post_body.replace("{account}", account) if post_body else None,
            timeout=self.timeout,
            allow_redirects=False,
        )
        content = response.text or ""
        status = classify_wmn_response(self.site, response.status_code, content)
        data = None
        if status == "found":
            try:
                parsed = json.loads(content)
                if isinstance(parsed, dict):
                    data = parsed
            except (TypeError, ValueError):
                pass
        return SourceOutcome(
            source=self.site["name"],
            status=status,
            evidence_url=evidence_url if status == "found" else None,
            http_status=response.status_code,
            detail=f"WhatsMyName match: {status}",
            elapsed_ms=int((time.monotonic() - started) * 1000),
            data=data,
        )


@dataclass(frozen=True)
class SourceOutcome:
    """The complete, serializable outcome of one source check."""

    source: str
    status: str
    evidence_url: str | None = None
    http_status: int | None = None
    detail: str | None = None
    elapsed_ms: int | None = None
    data: dict | None = None

    def __post_init__(self) -> None:
        if self.status not in _SOURCE_STATUSES:
            raise ValueError(f"Unsupported source status: {self.status}")
        if not self.source:
            raise ValueError("A source name is required")

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "status": self.status,
            "evidence_url": self.evidence_url,
            "http_status": self.http_status,
            "detail": self.detail,
            "elapsed_ms": self.elapsed_ms,
            "data": self.data,
        }


def summarize_results(results: list[dict]) -> dict:
    """Account for every source state without hiding incomplete coverage."""
    counts = {status: 0 for status in _SOURCE_STATUSES}
    for result in results:
        status = result["status"]
        if status not in counts:
            raise ValueError(f"Unsupported source status: {status}")
        counts[status] += 1
    checked = counts["found"] + counts["not_found"]
    return {
        "counts": counts,
        "coverage_complete": bool(results) and checked == len(results),
        "total": len(results),
        "checked": checked,
    }


class QuickLookupStore:
    """Small SQLite store for lookup jobs and their per-source outcomes."""

    def __init__(self, database_path: str | Path):
        self.database_path = str(database_path)
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS quicklookup_jobs (
                    id TEXT PRIMARY KEY,
                    target_json TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    completed_at TEXT
                );
                CREATE TABLE IF NOT EXISTS quicklookup_results (
                    job_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    status TEXT NOT NULL,
                    evidence_url TEXT,
                    http_status INTEGER,
                    detail TEXT,
                    elapsed_ms INTEGER,
                    data_json TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (job_id, source),
                    FOREIGN KEY (job_id) REFERENCES quicklookup_jobs(id)
                );
                """
            )
            self._finalize_interrupted_jobs(connection)

    def _finalize_interrupted_jobs(self, connection: sqlite3.Connection) -> None:
        now = self._now()
        connection.execute(
            """
            UPDATE quicklookup_results SET
                status = 'not_checked',
                detail = 'Lookup interrupted by Quick Lookup service restart',
                updated_at = ?
            WHERE status = 'pending'
              AND job_id IN (SELECT id FROM quicklookup_jobs WHERE status = 'running')
            """,
            (now,),
        )
        connection.execute(
            "UPDATE quicklookup_jobs SET status = 'complete', completed_at = ? WHERE status = 'running'",
            (now,),
        )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    def create_job(self, target: Target, sources: list[str], mode: str = "fast") -> str:
        job_id = uuid.uuid4().hex
        now = self._now()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO quicklookup_jobs VALUES (?, ?, ?, 'running', ?, NULL)",
                (job_id, json.dumps(asdict(target)), mode, now),
            )
            connection.executemany(
                """
                INSERT INTO quicklookup_results (
                    job_id, source, status, updated_at
                ) VALUES (?, ?, 'pending', ?)
                """,
                [(job_id, source, now) for source in sources],
            )
        return job_id

    def save_result(self, job_id: str, outcome: SourceOutcome) -> None:
        data = outcome.to_dict()
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE quicklookup_results SET
                    status = ?, evidence_url = ?, http_status = ?, detail = ?,
                    elapsed_ms = ?, data_json = ?, updated_at = ?
                WHERE job_id = ? AND source = ?
                """,
                (
                    data["status"], data["evidence_url"], data["http_status"], data["detail"],
                    data["elapsed_ms"], json.dumps(data["data"]), self._now(), job_id, data["source"],
                ),
            )
            if cursor.rowcount != 1:
                raise KeyError(f"Unknown job/source: {job_id}/{data['source']}")

    def finish_job(self, job_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE quicklookup_jobs SET status = 'complete', completed_at = ? WHERE id = ?",
                (self._now(), job_id),
            )

    def _results(self, connection: sqlite3.Connection, job_id: str) -> list[dict]:
        rows = connection.execute(
            "SELECT * FROM quicklookup_results WHERE job_id = ? ORDER BY rowid",
            (job_id,),
        ).fetchall()
        return [
            {
                "source": row["source"],
                "status": row["status"],
                "evidence_url": row["evidence_url"],
                "http_status": row["http_status"],
                "detail": row["detail"],
                "elapsed_ms": row["elapsed_ms"],
                "data": json.loads(row["data_json"]) if row["data_json"] else None,
            }
            for row in rows
        ]

    def get_job(self, job_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM quicklookup_jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            results = self._results(connection, job_id)
            return {
                "id": row["id"],
                "target": json.loads(row["target_json"]),
                "mode": row["mode"],
                "status": row["status"],
                "created_at": row["created_at"],
                "completed_at": row["completed_at"],
                "results": results,
                "summary": summarize_results(results),
            }

    def list_history(self, limit: int = 20) -> list[dict]:
        with self._connect() as connection:
            ids = [
                row["id"]
                for row in connection.execute(
                    "SELECT id FROM quicklookup_jobs ORDER BY created_at DESC LIMIT ?",
                    (max(1, min(int(limit), 100)),),
                ).fetchall()
            ]
        history = []
        for job_id in ids:
            job = self.get_job(job_id)
            job.pop("results")
            history.append(job)
        return history


class QuickLookupExecutor:
    """Run source callbacks with a hard concurrency bound and durable outcomes."""

    def __init__(self, store: QuickLookupStore, max_concurrency: int = 8, source_semaphore=None):
        self.store = store
        self.max_concurrency = max(1, min(int(max_concurrency), 8))
        self.source_semaphore = source_semaphore

    def run(self, job_id: str, checks: dict[str, callable]) -> None:
        def execute(name, check):
            with (self.source_semaphore or nullcontext()):
                started = time.monotonic()
                try:
                    outcome = check()
                    if not isinstance(outcome, SourceOutcome):
                        raise TypeError("Source check did not return SourceOutcome")
                    return outcome
                except Exception as exc:  # noqa: BLE001
                    return SourceOutcome(
                        source=name,
                        status="failed",
                        detail=f"{type(exc).__name__}: {exc}"[:500],
                        elapsed_ms=int((time.monotonic() - started) * 1000),
                    )

        try:
            with ThreadPoolExecutor(max_workers=self.max_concurrency) as pool:
                futures = {pool.submit(execute, name, check): name for name, check in checks.items()}
                for future in as_completed(futures):
                    self.store.save_result(job_id, future.result())
        finally:
            self.store.finish_job(job_id)


@dataclass(frozen=True)
class Target:
    """A normalized lookup target and values derived from it."""

    kind: str
    value: str
    domain: str | None = None
    handle: str | None = None


def _social_handle(hostname: str, path: str) -> str | None:
    hostname = hostname.removeprefix("www.")
    if hostname not in _SOCIAL_DOMAINS:
        return None
    parts = [part for part in path.split("/") if part]
    if not parts:
        return None
    if parts[0].lower() in _SOCIAL_PREFIXES:
        parts = parts[1:]
    if not parts:
        return None
    handle = parts[0].lstrip("@~").lower()
    if handle in {"about", "explore", "login", "settings", "status"}:
        return None
    return handle if _USERNAME_RE.fullmatch(handle) else None


def _normalize_url(raw: str) -> Target:
    parsed = urlsplit(raw)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Unsupported URL")
    hostname = parsed.hostname.lower().rstrip(".")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Unsupported URL") from exc
    netloc = hostname
    if ":" in hostname:
        netloc = f"[{hostname}]"
    if port:
        netloc = f"{netloc}:{port}"
    handle = _social_handle(hostname, parsed.path)
    path = parsed.path
    if handle:
        prefix = path[: path.lower().find(handle)]
        path = f"{prefix}{handle}{path[path.lower().find(handle) + len(handle):]}"
    value = urlunsplit((parsed.scheme.lower(), netloc, path, parsed.query, parsed.fragment))
    return Target(kind="url", value=value, domain=hostname, handle=handle)


def normalize_target(raw_target: str) -> Target:
    """Detect and normalize a supported target, retaining useful derived values."""
    if not isinstance(raw_target, str):
        raise ValueError("A lookup target is required")  # noqa: TRY004
    raw = raw_target.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        raw = raw[1:-1].strip()
    if not raw or len(raw) > 2048:
        raise ValueError("A lookup target is required")

    try:
        ip = ipaddress.ip_address(raw)
        return Target(kind="ip", value=str(ip))
    except ValueError:
        pass

    if raw.startswith("+") or (raw.startswith("00") and any(char.isdigit() for char in raw)):
        try:
            number = phonenumbers.parse(raw, None)
            if phonenumbers.is_valid_number(number):
                value = phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)
                return Target(kind="phone", value=value)
        except phonenumbers.NumberParseException:
            pass

    lowered = raw.lower()
    email_match = _EMAIL_RE.fullmatch(lowered)
    if email_match:
        local_part, domain = lowered.rsplit("@", 1)
        valid_local = (
            len(local_part) <= 64
            and not local_part.startswith(".")
            and not local_part.endswith(".")
            and ".." not in local_part
        )
        if valid_local and len(lowered) <= 254 and _DOMAIN_RE.fullmatch(domain):
            return Target(
                kind="email",
                value=lowered,
                domain=domain,
                handle=local_part,
            )

    if "://" in raw:
        return _normalize_url(raw)

    if _DOMAIN_RE.fullmatch(lowered):
        return Target(kind="domain", value=lowered, domain=lowered)

    if re.fullmatch(r"[0-9.]+", lowered):
        raise ValueError("Invalid IP address")

    handle = lowered.lstrip("@")
    if _USERNAME_RE.fullmatch(handle):
        return Target(kind="username", value=handle)

    raise ValueError("Target must be a username, email, domain, URL, IP address, or phone number")


def _add_json(checks, source, url, http_client, **kwargs):
    checks[source] = JsonApiConnector(source=source, url=url, http_client=http_client, **kwargs).check


def _add_domain_checks(checks, domain, http_client, include_http=True):
    quoted = quote(domain, safe="")
    _add_json(
        checks, "Domain RDAP", f"https://rdap.org/domain/{quoted}", http_client,
        missing_statuses=(404,),
    )
    checks["DNS"] = DnsConnector(domain).check
    if include_http:
        checks["Domain HTTP"] = HttpResourceConnector("Domain HTTP", f"https://{domain}", http_client).check
    _add_json(
        checks,
        "AlienVault OTX",
        f"https://otx.alienvault.com/api/v1/indicators/domain/{quoted}/general",
        http_client,
        required_keys=("validation", "pulse_info"),
    )


def build_source_checks(target: Target, mode: str, wmn_sites: list[dict], http_client) -> dict[str, callable]:
    """Build exactly the approved source set for a normalized target."""
    if mode not in {"fast", "full"}:
        raise ValueError("Lookup mode must be fast or full")
    checks = {}
    if target.kind == "domain":
        _add_domain_checks(checks, target.value, http_client)
    elif target.kind == "email":
        checks["Email Syntax"] = lambda: SourceOutcome(
            source="Email Syntax", status="found", detail="Valid email syntax", data={"valid": True},
        )
        checks["DNS"] = DnsConnector(target.domain).check
        email_hash = hashlib.md5(target.value.encode("utf-8")).hexdigest()  # noqa: DUO130
        _add_json(
            checks, "Gravatar Email", f"https://secure.gravatar.com/{email_hash}.json", http_client,
            missing_statuses=(404,), required_keys=("entry",),
        )
        _add_json(checks, "EmailRep", f"https://emailrep.io/{quote(target.value, safe='')}", http_client)
        _add_json(
            checks, "DeBounce", f"https://disposable.debounce.io?{urlencode({'email': target.value})}",
            http_client, required_keys=("disposable",),
        )
    elif target.kind == "ip":
        quoted = quote(target.value, safe="")
        _add_json(checks, "IP RDAP", f"https://rdap.org/ip/{quoted}", http_client, missing_statuses=(404,))
        checks["ip-api"] = IpApiConnector(target.value, http_client).check
    elif target.kind == "phone":
        checks["Phone Validation"] = lambda: PhoneConnector().check(target.value)
    elif target.kind == "url":
        checks["URL Response"] = HttpResourceConnector("URL Response", target.value, http_client).check
        _add_domain_checks(checks, target.domain, http_client)

    handle = target.value if target.kind == "username" else target.handle
    if handle:
        for site in select_wmn_sites(wmn_sites, mode):
            connector = WhatsMyNameConnector(site, http_client)
            checks[site["name"]] = lambda connector=connector: connector.check(handle)
    return checks


class QuickLookupEngine:
    """On-demand lookup service; no work or catalog fetch occurs before submission."""

    WMN_CATALOG_URL = "https://raw.githubusercontent.com/WebBreacher/WhatsMyName/main/wmn-data.json"

    def __init__(self, store: QuickLookupStore, wmn_sites=None, http_client=None, max_concurrency: int = 8):
        self.store = store
        self._wmn_sites = wmn_sites
        self.http_client = http_client or RequestsHttpClient()
        self.max_concurrency = max_concurrency
        self.source_semaphore = threading.BoundedSemaphore(max(1, min(int(max_concurrency), 8)))

    def _load_wmn_sites(self) -> list[dict]:
        response = self.http_client.request(
            "GET",
            self.WMN_CATALOG_URL,
            headers={"Accept": "application/json", "User-Agent": "SpiderFoot QuickLookup"},
            timeout=10,
            allow_redirects=True,
        )
        content = response.text or ""
        if classify_api_response(response.status_code, "") != "found":
            raise RuntimeError(f"WhatsMyName catalog HTTP {response.status_code}")
        try:
            sites = json.loads(content)["sites"]
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("Invalid WhatsMyName catalog") from exc
        if not isinstance(sites, list):
            raise RuntimeError("Invalid WhatsMyName catalog")  # noqa: TRY004
        return sites

    def start(self, raw_target: str, mode: str = "fast") -> str:
        target = normalize_target(raw_target)
        if mode not in {"fast", "full"}:
            raise ValueError("Lookup mode must be fast or full")
        handle = target.value if target.kind == "username" else target.handle
        catalog_error = None
        if handle and self._wmn_sites is None:
            try:
                self._wmn_sites = self._load_wmn_sites()
            except Exception as exc:  # noqa: BLE001
                catalog_error = f"{type(exc).__name__}: {exc}"[:500]
        checks = build_source_checks(target, mode, self._wmn_sites or [], self.http_client)
        if catalog_error:
            checks["WhatsMyName Catalog"] = lambda: SourceOutcome(
                source="WhatsMyName Catalog", status="failed", detail=catalog_error,
            )
        job_id = self.store.create_job(target, list(checks), mode=mode)
        executor = QuickLookupExecutor(self.store, self.max_concurrency, self.source_semaphore)
        thread = threading.Thread(target=executor.run, args=(job_id, checks), daemon=True)
        thread.start()
        return job_id

    def get_job(self, job_id: str) -> dict | None:
        return self.store.get_job(job_id)

    def history(self, limit: int = 20) -> list[dict]:
        return self.store.list_history(limit)
