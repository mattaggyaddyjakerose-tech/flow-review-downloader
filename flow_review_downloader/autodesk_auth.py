"""Interactive Autodesk ID browser sign-in for Autodesk Flow Production Tracking.

Purpose:
    Acquires a valid Flow `session_token` (`_session_id`) via browser-based
    Autodesk ID / SSO login so users never type passwords or Personal Access
    Tokens into Settings. Supports two strategies:
    1. Flow App Session Launcher (`/internal_api/app_session_request`), opening
       the user's default browser and polling until approved.
    2. Isolated Edge/Chrome `--app=<site>/auth/renew?product=toolkit` window
       monitored over loopback Chrome DevTools Protocol (pure stdlib WebSocket)
       to capture the HttpOnly `_session_id` cookie and user hints.
    Also exchanges/verifies session tokens and resolves the signed-in HumanUser.

Connections:
    - Invoked by `ui.AutodeskSignInDialog` and `ui.SettingsDialog`.
    - Identity resolution (`resolve_session_reviewer`) is used by `flow_client.py`
      and `ui.py` to auto-select the signed-in reviewer.
    - Captured tokens are persisted via `settings.store_secret()`.
    - Verified by `tests/test_autodesk_auth.py`.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import platform
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import unquote_plus, urljoin, urlparse

import requests

from . import APP_NAME, __version__
from .models import ReviewerInfo

log = logging.getLogger(__name__)

# Product identifier required by Flow v8.x /auth/renew (matches Autodesk tk-core).
_RENEW_PRODUCT_IDENTIFIER = "toolkit"
_USER_AGENT = f"FlowReviewDownloader/{__version__} Python/{platform.python_version()}"


# Base exception raised when interactive Autodesk ID sign-in fails.
class AutodeskAuthError(Exception):
    """Base error for Autodesk ID interactive sign-in."""


# Raised when the user cancels sign-in or closes the login browser window early.
class AutodeskAuthCancelled(AutodeskAuthError):
    """User cancelled or closed the browser sign-in flow."""


# Holds the request ID and browser approval URL returned by Flow's App Session Launcher.
@dataclass
class AppSessionPending:
    site_url: str
    request_id: str
    approve_url: str


# Returned on successful sign-in with the captured Flow session token and optional user hints.
# References: ui.AutodeskSignInDialog, flow_client.LiveFlowClient.
@dataclass
class AutodeskAuthResult:
    site_url: str
    session_token: str
    user_login: str = ""
    user_id: Optional[int] = None
    user_name: str = ""
    method_used: str = ""  # "app_session_launcher" | "browser_webview"


# Normalize a user-entered Flow site URL down to its origin (scheme://host[:port]).
# References: ui.SettingsDialog, build_renew_url(), start_app_session_request().
def normalize_site_url(site_url: str) -> str:
    """Normalize a Flow Production Tracking URL to its origin (scheme://host[:port]).

    Flow sites always live at the origin root; stripping any accidentally pasted
    project/page path prevents 404 errors on /internal_api and /auth endpoints.
    """
    raw = (site_url or "").strip()
    if not raw:
        raise AutodeskAuthError(
            "Enter your Flow site URL first (for example https://yourstudio.shotgrid.autodesk.com)."
        )
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise AutodeskAuthError(
            f"Invalid Flow site URL {site_url!r}. "
            "Use a full URL such as https://yourstudio.shotgrid.autodesk.com."
        )
    return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")


# Ensure a server-supplied browser approval URL belongs to the Flow site or trusted Autodesk domains.
def _is_safe_approve_url(approve_url: str, site_url: str) -> bool:
    parsed = urlparse(approve_url)
    site_parsed = urlparse(site_url)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    site_host = (site_parsed.hostname or "").lower()
    if host == site_host:
        return True
    allowed_suffixes = (".autodesk.com", ".shotgrid.autodesk.com", ".shotgunstudio.com")
    return any(host.endswith(suf) for suf in allowed_suffixes)


# --- Strategy 1: Flow App Session Launcher -----------------------------------


# Request a pending browser-approval session from Flow's internal App Session Launcher endpoint.
# References: sign_in_with_autodesk_id(), poll_app_session_request().
def start_app_session_request(
    site_url: str,
    app_name: str = APP_NAME,
    machine_id: Optional[str] = None,
    timeout: float = 15.0,
    session: Optional[requests.Session] = None,
) -> Optional[AppSessionPending]:
    """Request a browser-approved session from Flow's App Session Launcher.

    Returns AppSessionPending when the site supports the launcher, or None when
    the endpoint is unavailable so callers can fall back to /auth/renew.
    """
    site = normalize_site_url(site_url)
    endpoint = f"{site}/internal_api/app_session_request"
    client = session or requests
    try:
        resp = client.post(
            endpoint,
            data={
                "appName": app_name,
                "machineId": machine_id or platform.node() or "workstation",
            },
            headers={
                "Accept": "application/json",
                "User-Agent": _USER_AGENT,
            },
            allow_redirects=False,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise AutodeskAuthError(f"Could not reach {site}: {exc}") from exc

    if resp.status_code != 200:
        log.info(
            "App Session Launcher unavailable on %s (HTTP %s); falling back to browser login.",
            site,
            resp.status_code,
        )
        return None

    try:
        payload = resp.json()
    except ValueError:
        log.info(
            "App Session Launcher on %s returned non-JSON; falling back to browser login.",
            site,
        )
        return None

    if not isinstance(payload, dict):
        return None

    sid = str(payload.get("sessionRequestId") or "").strip()
    if not sid:
        return None

    raw_url = str(payload.get("url") or "").strip()
    if raw_url:
        approve_url = urljoin(f"{site}/", raw_url)
    else:
        approve_url = f"{site}/app_session_request/{sid}"

    if not _is_safe_approve_url(approve_url, site):
        raise AutodeskAuthError(
            f"Refusing to open unexpected authentication URL returned by server: {approve_url}"
        )
    return AppSessionPending(site_url=site, request_id=sid, approve_url=approve_url)


# Best-effort DELETE cleanup of an unapproved or cancelled App Session Launcher request.
def _cleanup_app_session_request(
    pending: AppSessionPending,
    client: Any,
    timeout: float = 5.0,
) -> None:
    delete_fn = getattr(client, "delete", None)
    if not callable(delete_fn):
        return
    try:
        delete_fn(
            f"{pending.site_url}/internal_api/app_session_request/{pending.request_id}",
            headers={"User-Agent": _USER_AGENT},
            allow_redirects=False,
            timeout=timeout,
        )
    except Exception:
        pass


# Poll Flow's App Session Launcher endpoint until the user approves, denies, or cancels.
# References: sign_in_with_autodesk_id().
def poll_app_session_request(
    pending: AppSessionPending,
    cancel_event: Optional[threading.Event] = None,
    poll_interval: float = 1.5,
    max_wait_seconds: float = 315.0,
    request_timeout: float = 15.0,
    session: Optional[requests.Session] = None,
) -> AutodeskAuthResult:
    """Poll PUT /internal_api/app_session_request/<id> until approved."""
    endpoint = f"{pending.site_url}/internal_api/app_session_request/{pending.request_id}"
    client = session or requests
    deadline = time.monotonic() + max_wait_seconds
    approved_result: Optional[AutodeskAuthResult] = None

    try:
        while time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                raise AutodeskAuthCancelled("Autodesk ID sign-in was cancelled.")

            try:
                resp = client.put(
                    endpoint,
                    headers={
                        "Accept": "application/json",
                        "User-Agent": _USER_AGENT,
                    },
                    allow_redirects=False,
                    timeout=request_timeout,
                )
            except requests.RequestException as exc:
                log.warning("Transient error polling Flow session approval: %s", exc)
                _sleep_interruptible(poll_interval, cancel_event)
                continue

            if resp.status_code == 404:
                raise AutodeskAuthError(
                    "The sign-in request was denied or timed out in the browser. "
                    "Click 'Sign in with Autodesk ID' to try again."
                )

            if resp.status_code == 200:
                try:
                    data = resp.json()
                except ValueError:
                    data = {}
                if isinstance(data, dict) and data.get("approved") and data.get("sessionToken"):
                    approved_result = AutodeskAuthResult(
                        site_url=pending.site_url,
                        session_token=str(data["sessionToken"]),
                        user_login=str(data.get("userLogin") or "").strip(),
                        method_used="app_session_launcher",
                    )
                    return approved_result

            _sleep_interruptible(poll_interval, cancel_event)

        raise AutodeskAuthError(
            "Timed out waiting for Autodesk ID approval in your browser. Please try again."
        )
    finally:
        if approved_result is None:
            _cleanup_app_session_request(pending, client)


# Sleep up to `seconds`, waking immediately if `cancel_event` is set.
def _sleep_interruptible(seconds: float, cancel_event: Optional[threading.Event]) -> None:
    if cancel_event is None:
        time.sleep(seconds)
        return
    cancel_event.wait(timeout=seconds)


# --- Strategy 2: Chromium / Edge App-Window (/auth/renew -> /auth/landing) ---


# Locate an installed Microsoft Edge or Google Chrome executable on Windows, macOS, or Linux.
# References: sign_in_via_browser_window().
def find_chromium_browser() -> Optional[str]:
    """Find Microsoft Edge or Google Chrome on this machine."""
    candidates: list[str] = []
    if sys.platform.startswith("win"):
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        local = os.environ.get("LOCALAPPDATA", "")
        candidates.extend(
            [
                str(Path(pf86) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                str(Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                str(Path(local) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                str(Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe"),
                str(Path(pf86) / "Google" / "Chrome" / "Application" / "chrome.exe"),
                str(Path(local) / "Google" / "Chrome" / "Application" / "chrome.exe"),
            ]
        )
        for name in ("msedge", "chrome"):
            found = shutil.which(name)
            if found:
                candidates.append(found)
    elif sys.platform == "darwin":
        candidates.extend(
            [
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            ]
        )
    else:
        for name in (
            "microsoft-edge",
            "microsoft-edge-stable",
            "google-chrome",
            "google-chrome-stable",
            "chromium",
            "chromium-browser",
        ):
            found = shutil.which(name)
            if found:
                candidates.append(found)

    for path in candidates:
        if path and Path(path).is_file():
            return path
    return None


# Ask the OS kernel for an unused localhost TCP port for Chrome DevTools Protocol.
def _pick_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# Read exactly `n` bytes from a blocking socket into/out of a shared bytearray buffer.
def _recv_exact(sock: socket.socket, n: int, buf: bytearray) -> bytes:
    while len(buf) < n:
        chunk = sock.recv(max(4096, n - len(buf)))
        if not chunk:
            raise ConnectionError("WebSocket closed unexpectedly")
        buf.extend(chunk)
    out = bytes(buf[:n])
    del buf[:n]
    return out


# Encode a masked RFC 6455 client WebSocket frame (zero external websocket dependencies).
def _ws_build_client_frame(payload: bytes, opcode: int = 0x1) -> bytes:
    """Build a masked RFC 6455 client frame."""
    header = bytearray([0x80 | (opcode & 0x0F)])
    length = len(payload)
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    mask = os.urandom(4)
    header.extend(mask)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return bytes(header) + masked


# Decode one RFC 6455 WebSocket frame from the CDP socket and return (fin, opcode, payload).
def _ws_read_frame(sock: socket.socket, buf: bytearray) -> tuple[bool, int, bytes]:
    """Read one RFC 6455 frame and return (fin, opcode, payload)."""
    b1, b2 = _recv_exact(sock, 2, buf)
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", _recv_exact(sock, 2, buf))[0]
    elif length == 127:
        length = struct.unpack("!Q", _recv_exact(sock, 8, buf))[0]
    mask = _recv_exact(sock, 4, buf) if masked else b""
    data = _recv_exact(sock, length, buf) if length else b""
    if masked:
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    return fin, opcode, data


# Execute a single Chrome DevTools Protocol RPC over a loopback-only WebSocket connection.
# References: _read_flow_cookies_via_cdp().
def _cdp_call(
    ws_url: str,
    method: str,
    params: Optional[dict[str, Any]] = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Send one Chrome DevTools Protocol command over loopback WebSocket."""
    parsed = urlparse(ws_url)
    host = parsed.hostname or "127.0.0.1"
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise AutodeskAuthError(f"Refusing non-loopback CDP WebSocket host: {host}")
    port = parsed.port or 80
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    key = base64.b64encode(os.urandom(16)).decode("ascii")
    expected_accept = base64.b64encode(
        hashlib.sha1(
            (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
        ).digest()
    ).decode("ascii")

    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(req.encode("ascii"))

        raw_headers = bytearray()
        while b"\r\n\r\n" not in raw_headers:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("CDP WebSocket handshake closed")
            raw_headers.extend(chunk)
        header_end = raw_headers.index(b"\r\n\r\n") + 4
        header_text = raw_headers[:header_end].decode("iso-8859-1", errors="replace")
        if "101" not in header_text.splitlines()[0] or expected_accept not in header_text:
            raise ConnectionError(
                f"Unexpected CDP handshake response: {header_text.splitlines()[0]}"
            )

        recv_buf = bytearray(raw_headers[header_end:])
        cmd_id = 1
        body = json.dumps({"id": cmd_id, "method": method, "params": params or {}}).encode("utf-8")
        sock.sendall(_ws_build_client_frame(body, opcode=0x1))

        deadline = time.monotonic() + timeout
        fragments = bytearray()
        while time.monotonic() < deadline:
            fin, opcode, payload = _ws_read_frame(sock, recv_buf)
            if opcode == 0x9:  # ping -> pong
                sock.sendall(_ws_build_client_frame(payload, opcode=0xA))
                continue
            if opcode == 0x8:  # close
                break
            if opcode in (0x1, 0x2, 0x0):
                fragments.extend(payload)
                if fin:
                    msg = json.loads(fragments.decode("utf-8"))
                    fragments.clear()
                    if msg.get("id") == cmd_id:
                        if "error" in msg:
                            raise AutodeskAuthError(f"CDP error: {msg['error']}")
                        return msg.get("result") or {}
        raise AutodeskAuthError(f"Timed out waiting for CDP response to {method}")


# Check whether a browser cookie domain matches the target Flow site host (exact or subdomain).
def _cookie_matches_host(domain_raw: str, target_host: str) -> tuple[bool, bool]:
    """Return (matches, is_exact) for a cookie domain against site_host."""
    domain = str(domain_raw or "").lstrip(".").lower()
    if not domain:
        return True, False
    if domain == target_host:
        return True, True
    if target_host.endswith("." + domain) or domain.endswith("." + target_host):
        return True, False
    return False, False


# Pick the best matching `_session_id` cookie value for `site_host` (preferring exact host match).
def _extract_session_cookie(cookies: list[dict[str, Any]], site_host: str) -> Optional[str]:
    target_host = site_host.lower()
    best: Optional[str] = None
    for c in cookies:
        if c.get("name") != "_session_id":
            continue
        val = str(c.get("value") or "").strip()
        if not val:
            continue
        matches, exact = _cookie_matches_host(c.get("domain") or "", target_host)
        if exact:
            return val
        if matches:
            best = val
    return best


# Extract (_session_id, user_login, user_id) from Flow browser cookies for auto-selecting the reviewer.
# References: _read_flow_cookies_via_cdp(), tests/test_autodesk_auth.py.
def _extract_flow_cookies(
    cookies: list[dict[str, Any]], site_host: str
) -> tuple[Optional[str], str, Optional[int]]:
    """Extract (_session_id, user_login, user_id) from Flow browser cookies."""
    target_host = site_host.lower()
    session_token = _extract_session_cookie(cookies, target_host)
    user_login = ""
    user_id: Optional[int] = None

    for c in cookies:
        matches, _ = _cookie_matches_host(c.get("domain") or "", target_host)
        if not matches:
            continue
        name = str(c.get("name") or "")
        val = str(c.get("value") or "").strip()
        if not name:
            continue
        if name == "shotgun_current_user_login" and val:
            user_login = unquote_plus(val)
        elif not user_login and name.startswith("shotgun_sso_session_userid_u") and val:
            user_login = unquote_plus(val)
        elif name.startswith("csrf_token_u"):
            suffix = name[len("csrf_token_u") :]
            if suffix.isdigit():
                user_id = int(suffix)

    return session_token, user_login, user_id


# Construct Flow's Unified Login renew URL (`?product=toolkit` prevents Flow v8.x 404 after SSO).
# References: sign_in_via_browser_window(), tests/test_autodesk_auth.py.
def build_renew_url(site_url: str, product: str = _RENEW_PRODUCT_IDENTIFIER) -> str:
    """Build Flow Production Tracking's Unified Login Flow renew URL.

    Flow's /auth/renew endpoint requires ?product=toolkit (matching Autodesk tk-core);
    omitting product causes Flow v8.x to show a 404 Page not found error after login.
    """
    site = normalize_site_url(site_url)
    return f"{site}/auth/renew?product={product}"


# Validate a captured Flow `_session_id` via REST /api/v1/auth/access_token (with shotgun_api3 fallback).
# References: sign_in_via_browser_window().
def verify_session_token(
    site_url: str,
    session_token: str,
    timeout: float = 8.0,
    session: Optional[requests.Session] = None,
) -> tuple[bool, Optional[int]]:
    """Verify whether a Flow _session_id cookie is accepted as an authenticated session.

    Returns (is_valid, human_user_id_or_none).
    """
    if not site_url or not session_token:
        return False, None
    site = normalize_site_url(site_url)
    client = session or requests
    try:
        resp = client.post(
            f"{site}/api/v1/auth/access_token",
            data={"grant_type": "session_token", "session_token": session_token},
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "User-Agent": _USER_AGENT,
            },
            allow_redirects=False,
            timeout=timeout,
        )
        if resp.status_code == 200:
            access_token = str(resp.json().get("access_token") or "")
            claims = decode_jwt_payload_unverified(access_token)
            user_claim = claims.get("user")
            uid: Optional[int] = None
            if isinstance(user_claim, dict) and user_claim.get("type") == "HumanUser":
                raw_id = user_claim.get("id")
                if isinstance(raw_id, int):
                    uid = raw_id
                elif isinstance(raw_id, str) and raw_id.isdigit():
                    uid = int(raw_id)
            return True, uid
        if resp.status_code in (400, 401):
            return False, None
    except Exception as exc:
        log.debug("REST session verification failed, trying shotgun_api3 fallback: %s", exc)

    # Fallback when REST access_token is unavailable or disabled on the site.
    try:
        import shotgun_api3

        sg = shotgun_api3.Shotgun(site, session_token=session_token)
        sg.find("Project", [], ["id"], limit=1)
        return True, None
    except Exception:
        return False, None


# Launch an isolated Edge/Chrome app window to Flow's login page and capture `_session_id` via CDP.
# References: sign_in_with_autodesk_id(), settings.auth_browser_profile_dir().
def sign_in_via_browser_window(
    site_url: str,
    profile_dir: Path,
    cancel_event: Optional[threading.Event] = None,
    on_status: Optional[Callable[[str], None]] = None,
    max_wait_seconds: float = 300.0,
) -> AutodeskAuthResult:
    """Open Edge/Chrome to <site>/auth/renew?product=toolkit and capture _session_id."""
    site = normalize_site_url(site_url)
    site_host = (urlparse(site).hostname or "").lower()
    browser = find_chromium_browser()
    if not browser:
        raise AutodeskAuthError(
            "Could not find Microsoft Edge or Google Chrome to open the Autodesk ID login window."
        )

    profile_dir.mkdir(parents=True, exist_ok=True)
    port = _pick_free_loopback_port()
    renew_url = build_renew_url(site)
    cmd = [
        browser,
        f"--app={renew_url}",
        f"--user-data-dir={str(profile_dir)}",
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        "--remote-allow-origins=*",
        "--window-size=600,780",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
    ]
    log.info("Launching browser login window for %s/auth/renew?product=toolkit", site)
    if on_status:
        on_status("Opening Autodesk ID login window…")

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        # Wait for the loopback DevTools HTTP endpoint to begin answering requests.
        cdp_base = f"http://127.0.0.1:{port}"
        ready = False
        start_deadline = time.monotonic() + 12.0
        while time.monotonic() < start_deadline:
            if cancel_event is not None and cancel_event.is_set():
                raise AutodeskAuthCancelled("Autodesk ID sign-in was cancelled.")
            if proc.poll() is not None:
                break
            try:
                r = requests.get(f"{cdp_base}/json/list", timeout=1.0)
                if r.status_code == 200:
                    ready = True
                    break
            except requests.RequestException:
                pass
            _sleep_interruptible(0.25, cancel_event)

        if not ready:
            raise AutodeskAuthError(
                "The Autodesk ID browser window could not connect back to the app "
                "(Edge/Chrome remote debugging may be disabled by workstation policy)."
            )

        if on_status:
            on_status("Complete Autodesk ID sign-in in the popup window…")

        # Poll open tabs until Flow lands on /auth/landing or holds a verified _session_id cookie.
        deadline = time.monotonic() + max_wait_seconds
        saw_page = False
        last_logged_loc = ""
        rejected_tokens: set[str] = set()
        last_fallback_probe = 0.0

        while time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                raise AutodeskAuthCancelled("Autodesk ID sign-in was cancelled.")
            if proc.poll() is not None:
                raise AutodeskAuthCancelled(
                    "Autodesk ID login window was closed before sign-in finished."
                )

            try:
                targets = requests.get(f"{cdp_base}/json/list", timeout=2.0).json()
            except Exception:
                if proc.poll() is not None:
                    raise AutodeskAuthCancelled(
                        "Autodesk ID login window was closed before sign-in finished."
                    )
                _sleep_interruptible(0.4, cancel_event)
                continue

            pages = [t for t in targets if t.get("type") == "page"]
            if pages:
                saw_page = True
            elif saw_page:
                raise AutodeskAuthCancelled(
                    "Autodesk ID login window was closed before sign-in finished."
                )

            for page in pages:
                page_url = str(page.get("url") or "")
                parsed = urlparse(page_url)
                host = (parsed.hostname or "").lower()
                path = parsed.path or "/"
                loc = f"{host}{path}"
                if loc and loc != last_logged_loc:
                    log.info("Autodesk ID login window navigated to %s", loc)
                    last_logged_loc = loc

                if host != site_host:
                    continue

                ws_url = str(page.get("webSocketDebuggerUrl") or "")

                # Primary completion signal (matches Autodesk tk-core): /auth/landing.
                if path.startswith("/auth/landing"):
                    token, user_login, user_id = _read_flow_cookies_via_cdp(
                        cdp_base, ws_url, site, site_host, page_url=page_url
                    )
                    if token:
                        return AutodeskAuthResult(
                            site_url=site,
                            session_token=token,
                            user_login=user_login,
                            user_id=user_id,
                            method_used="browser_webview",
                        )

                # Safety net: if Flow redirected elsewhere after SSO, verify whether _session_id is valid.
                now = time.monotonic()
                if now - last_fallback_probe >= 1.5:
                    last_fallback_probe = now
                    token, user_login, user_id = _read_flow_cookies_via_cdp(
                        cdp_base, ws_url, site, site_host, page_url=page_url
                    )
                    if token and token not in rejected_tokens:
                        valid, verified_uid = verify_session_token(site, token)
                        if valid:
                            return AutodeskAuthResult(
                                site_url=site,
                                session_token=token,
                                user_login=user_login,
                                user_id=user_id or verified_uid,
                                method_used="browser_webview",
                            )
                        rejected_tokens.add(token)

            _sleep_interruptible(0.4, cancel_event)

        raise AutodeskAuthError("Timed out waiting for Autodesk ID sign-in to complete.")
    finally:
        # Always terminate the temporary login browser window once done or cancelled.
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except Exception:
            pass


# Try Network.getCookies -> page Storage.getCookies -> browser Storage.getCookies over CDP.
def _read_flow_cookies_via_cdp(
    cdp_base: str,
    page_ws_url: str,
    site: str,
    site_host: str,
    page_url: str = "",
) -> tuple[Optional[str], str, Optional[int]]:
    """Read Flow session and identity cookies via Chrome DevTools Protocol."""
    urls = [site, f"{site}/", f"{site}/auth/landing", f"{site}/auth/renew"]
    if page_url and page_url not in urls:
        urls.append(page_url)

    if page_ws_url:
        try:
            res = _cdp_call(page_ws_url, "Network.getCookies", {"urls": urls})
            extracted = _extract_flow_cookies(res.get("cookies") or [], site_host)
            if extracted[0]:
                return extracted
        except Exception as exc:
            log.debug("Network.getCookies failed, trying Storage.getCookies: %s", exc)
        try:
            res = _cdp_call(page_ws_url, "Storage.getCookies", {})
            extracted = _extract_flow_cookies(res.get("cookies") or [], site_host)
            if extracted[0]:
                return extracted
        except Exception as exc:
            log.debug("Page Storage.getCookies failed, trying browser target: %s", exc)

    try:
        ver = requests.get(f"{cdp_base}/json/version", timeout=2.0).json()
        browser_ws = str(ver.get("webSocketDebuggerUrl") or "")
        if browser_ws:
            res = _cdp_call(browser_ws, "Storage.getCookies", {})
            return _extract_flow_cookies(res.get("cookies") or [], site_host)
    except Exception as exc:
        log.debug("Browser Storage.getCookies failed: %s", exc)
    return None, "", None


# Backward-compatible helper returning only the `_session_id` cookie token via CDP.
def _read_session_cookie_via_cdp(
    cdp_base: str, page_ws_url: str, site: str, site_host: str
) -> Optional[str]:
    token, _, _ = _read_flow_cookies_via_cdp(cdp_base, page_ws_url, site, site_host)
    return token


# --- Identity resolution from session_token ----------------------------------


# Decode the Base64URL payload segment of a JWT access token to read the HumanUser claim.
def decode_jwt_payload_unverified(token: str) -> dict[str, Any]:
    """Decode the middle JSON payload segment of a JWT without logging it."""
    parts = (token or "").split(".")
    if len(parts) != 3:
        return {}
    seg = parts[1]
    pad = "=" * (-len(seg) % 4)
    try:
        raw = base64.urlsafe_b64decode(seg + pad)
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


# Exchange a Flow session_token at /api/v1/auth/access_token and extract the HumanUser ID from the JWT.
def resolve_user_id_from_session_token(
    site_url: str,
    session_token: str,
    timeout: float = 15.0,
    session: Optional[requests.Session] = None,
) -> Optional[int]:
    """Exchange a Flow session_token at /api/v1/auth/access_token and read user.id."""
    if not site_url or not session_token:
        return None
    site = normalize_site_url(site_url)
    client = session or requests
    try:
        resp = client.post(
            f"{site}/api/v1/auth/access_token",
            data={"grant_type": "session_token", "session_token": session_token},
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            timeout=timeout,
        )
        if resp.status_code != 200:
            return None
        access_token = str(resp.json().get("access_token") or "")
        claims = decode_jwt_payload_unverified(access_token)
        user_claim = claims.get("user")
        if isinstance(user_claim, dict) and user_claim.get("type") == "HumanUser":
            uid = user_claim.get("id")
            if isinstance(uid, int):
                return uid
            if isinstance(uid, str) and uid.isdigit():
                return int(uid)
    except Exception as exc:
        log.debug("Could not resolve HumanUser id via REST access_token: %s", exc)
    return None


# Resolve the signed-in Flow HumanUser using cookie user_id, login/email hint, or JWT exchange.
# References: flow_client.LiveFlowClient.connect(), ui.AutodeskSignInDialog.
def resolve_session_reviewer(
    site_url: str,
    session_token: str,
    sg: Any,
    hint_login: str = "",
    hint_user_id: Optional[int] = None,
) -> Optional[ReviewerInfo]:
    """Look up the signed-in HumanUser for a session_token."""
    if hint_user_id is not None and sg is not None:
        try:
            row = sg.find_one(
                "HumanUser",
                [["id", "is", hint_user_id]],
                ["id", "name", "login"],
            )
            if row:
                return ReviewerInfo(
                    id=row["id"], name=row.get("name") or "", login=row.get("login")
                )
        except Exception as exc:
            log.debug("HumanUser lookup by hint_user_id failed: %s", exc)

    login = (hint_login or "").strip()
    if login and sg is not None:
        try:
            row = sg.find_one(
                "HumanUser",
                {
                    "filter_operator": "or",
                    "filters": [
                        ["login", "is", login],
                        ["email", "is", login],
                    ],
                },
                ["id", "name", "login"],
            )
            if row:
                return ReviewerInfo(
                    id=row["id"], name=row.get("name") or "", login=row.get("login")
                )
        except Exception as exc:
            log.debug("HumanUser lookup by hint_login failed: %s", exc)

    uid = resolve_user_id_from_session_token(site_url, session_token)
    if uid is not None and sg is not None:
        try:
            row = sg.find_one(
                "HumanUser",
                [["id", "is", uid]],
                ["id", "name", "login"],
            )
            if row:
                return ReviewerInfo(
                    id=row["id"], name=row.get("name") or "", login=row.get("login")
                )
        except Exception as exc:
            log.debug("HumanUser lookup by JWT user id failed: %s", exc)

    return None


# --- High-level orchestrator -------------------------------------------------


# Entry point for interactive Autodesk ID sign-in: try App Session Launcher first, then browser fallback.
# References: ui.AutodeskSignInDialog._worker().
def sign_in_with_autodesk_id(
    site_url: str,
    profile_dir: Path,
    cancel_event: Optional[threading.Event] = None,
    on_status: Optional[Callable[[str], None]] = None,
    on_approve_url: Optional[Callable[[str], None]] = None,
    open_browser: Callable[[str], Any] = lambda url: webbrowser.open(url, new=2),
) -> AutodeskAuthResult:
    """Summon Autodesk ID login for a Flow site and return a valid session_token."""
    site = normalize_site_url(site_url)
    if on_status:
        on_status(f"Contacting {urlparse(site).hostname}…")

    pending = start_app_session_request(site)
    if pending is not None:
        if on_approve_url:
            on_approve_url(pending.approve_url)
        if on_status:
            on_status(
                "Opened your browser — sign in with your Autodesk ID and click Approve…"
            )
        try:
            open_browser(pending.approve_url)
        except Exception as exc:
            log.warning("webbrowser.open failed: %s", exc)
        return poll_app_session_request(pending, cancel_event=cancel_event)

    # Site does not enable App Session Launcher; fall back to Edge/Chrome /auth/renew.
    return sign_in_via_browser_window(
        site,
        profile_dir=profile_dir,
        cancel_event=cancel_event,
        on_status=on_status,
    )
