#!/usr/bin/env python3
"""
Codex CLI Portable — 本地故障切换代理 (failover proxy)

Stdlib-only, binds 127.0.0.1 only. Codex points its base_url here;
each request is forwarded to the saved providers in the order chosen
in the config center. On 402/403/429/5xx or a network error the next
provider is tried automatically (model name is rewritten to that
provider's configured model). Streaming responses are passed through.

Real API keys stay in data/.codex-portable/providers.json; auth.json
only holds a placeholder while failover is on. Logs record provider
name + status only — never keys, never request/response bodies.

Usage:
  python3 lib/failover_proxy.py            # run in foreground
  python3 lib/failover_proxy.py --ensure   # spawn detached if enabled
                                           # and not already running
"""
import hashlib
import json
import os
import secrets
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT_DIR = Path(__file__).parent.resolve()
PORTABLE_ROOT = SCRIPT_DIR.parent if SCRIPT_DIR.name == "lib" else SCRIPT_DIR
DATA_DIR = Path(os.environ.get("CODEX_PORTABLE_DATA") or (PORTABLE_ROOT / "data"))
DEFAULT_PORT = 17591
MAX_BODY = 64 * 1024 * 1024
RETRY_STATUSES = {400, 401, 402, 403, 404, 408, 429, 500, 502, 503, 504, 529}


def _settings_path():
    return DATA_DIR / ".codex-portable" / "settings.json"


def _providers_path():
    return DATA_DIR / ".codex-portable" / "providers.json"


def _pid_path():
    return DATA_DIR / ".codex-portable" / "proxy.pid"


def _token_path():
    return DATA_DIR / ".codex-portable" / "proxy-token"


def proxy_token(create=False):
    try:
        tok = _token_path().read_text(encoding="utf-8").strip()
        if tok:
            return tok
    except Exception:
        pass
    if not create:
        return ""
    tok = secrets.token_urlsafe(24)
    try:
        _token_path().parent.mkdir(parents=True, exist_ok=True)
        _token_path().write_text(tok, encoding="utf-8")
        os.chmod(_token_path(), 0o600)
    except Exception:
        pass
    return tok


def _instance_id():
    return hashlib.sha256(str(DATA_DIR.resolve()).encode()).hexdigest()[:16]


def load_settings():
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def proxy_port():
    try:
        return int(load_settings().get("proxy_port") or DEFAULT_PORT)
    except Exception:
        return DEFAULT_PORT


def ordered_providers():
    """Saved providers in failover order (settings order first, then
    any remaining saved providers). Re-read per request so config
    center changes take effect without restarting the proxy."""
    try:
        store = json.loads(_providers_path().read_text(encoding="utf-8"))
        providers = [p for p in store.get("providers", [])
                     if p.get("base_url") and p.get("api_key")]
    except Exception:
        return []
    order = load_settings().get("failover_order") or []
    by_id = {p.get("id"): p for p in providers}
    if not order:
        return providers
    seen, out = set(), []
    for i in order:
        if i in by_id and i not in seen:
            seen.add(i); out.append(by_id[i])
    return out

# ── Secret masking (experimental, off by default) ───────────────────
# Conservative patterns only: known key prefixes, Bearer tokens,
# key=value style secrets and emails. When enabled, responses are
# buffered (not streamed) so placeholders can be restored reliably.
_MASK_PATTERNS = [
    re.compile(r'(?i)("(?:api[_-]?key|access[_-]?token|secret|password)"\s*:\s*")[^"]{8,}(")'),
    re.compile(r'\b(?:AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AIza[A-Za-z0-9_\-]{20,})\b'),
    re.compile(r'\b(?:sk-ant-|sk-proj-|sk-|gsk_|xai-|pplx-|hf_|nvapi-|sk-or-)[A-Za-z0-9_\-]{12,}'),
    re.compile(r'\bBearer\s+[A-Za-z0-9_\-\.]{16,}'),
    re.compile(r"(?i)\b(?:api[_-]?key|password|passwd|secret|access[_-]?token)\s*[:=]\s*[^\s\"',}]{8,}"),
    re.compile(r'\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b'),
]


def mask_text(text):
    """Replace likely secrets with __MASKED_n__ placeholders.
    Returns (masked_text, {placeholder: original})."""
    mapping = {}
    _mask_nonce = secrets.token_hex(4)
    while f"__MASKED_{_mask_nonce}_" in text:
        _mask_nonce = secrets.token_hex(4)

    def repl(m):
        original = m.group(0)
        for ph, orig in mapping.items():
            if orig == original:
                return ph
        ph = f"__MASKED_{_mask_nonce}_{len(mapping) + 1}__"
        mapping[ph] = original
        return ph

    for pat in _MASK_PATTERNS:
        text = pat.sub(repl, text)
    return text, mapping


def unmask_text(text, mapping):
    for ph, orig in mapping.items():
        text = text.replace(ph, orig)
    return text


def masking_enabled():
    return bool(load_settings().get("masking_enabled"))


def _upstream_url(base_url, path):
    base = base_url.rstrip("/")
    # Codex calls {proxy}/v1/responses; provider base usually already
    # ends with /v1 (or /v4 etc.) — avoid duplicating the version seg.
    if re.search(r"/v\d+$", base) and path.startswith("/v1/"):
        return base + path[3:]
    if path.startswith("/v1/") and base.endswith("/v1"):
        return base + path[3:]
    return base + path


def _log(msg):
    # Provider name + status only. Never keys or bodies.
    try:
        print(f"[proxy] {msg}", file=sys.stderr, flush=True)
    except Exception:
        pass


class ProxyHandler(BaseHTTPRequestHandler):
    timeout = 600
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send_json(self, code, obj):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return False
        tok = proxy_token()
        if not tok:
            return False
        auth = self.headers.get("Authorization") or ""
        return secrets.compare_digest(auth, "Bearer " + tok)

    def do_GET(self):
        if self.path == "/__health":
            self._send_json(200, {"ok": True, "instance": _instance_id()})
            return
        if not self._authorized():
            self._send_json(401, {"error": "unauthorized"})
            return
        self._forward(b"")

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except Exception:
            n = 0
        if n < 0 or n > MAX_BODY:
            self._send_json(413, {"error": "request too large"})
            return
        body = self.rfile.read(n) if n else b""
        if not self._authorized():
            self._send_json(401, {"error": "unauthorized"})
            return
        self._forward(body)

    def _forward(self, body):
        providers = ordered_providers()
        if not providers:
            self._send_json(503, {"error": {"message":
                "failover proxy: no providers configured"}})
            return
        path = self.path
        mask_map = {}
        if body and masking_enabled():
            try:
                masked, mask_map = mask_text(body.decode("utf-8"))
                if mask_map:
                    body = masked.encode("utf-8")
                    _log(f"masked {len(mask_map)} secret(s)")
            except Exception:
                self._send_json(400, {"error": {"message":
                    "masking enabled but request is not UTF-8; refused"}})
                return
        last_status, last_body, last_ctype = 502, b"", "application/json"
        _deadline = time.time() + 900
        for prov in providers:
            if time.time() > _deadline:
                break
            payload = body
            # Rewrite model to this provider's configured model so a
            # failover target with different model names still works.
            if body and prov.get("model"):
                try:
                    obj = json.loads(body.decode("utf-8"))
                    if isinstance(obj, dict) and "model" in obj:
                        obj["model"] = prov["model"]
                        payload = json.dumps(obj).encode("utf-8")
                except Exception:
                    payload = body
            headers = {"authorization": f"Bearer {prov['api_key']}",
                       "content-type": self.headers.get(
                           "Content-Type", "application/json"),
                       "accept": self.headers.get("Accept", "*/*"),
                       "user-agent": "CodexPortable/FailoverProxy"}
            if self.headers.get("Idempotency-Key"):
                headers["idempotency-key"] = self.headers["Idempotency-Key"]
            req = urllib.request.Request(
                _upstream_url(prov["base_url"], path),
                data=payload if self.command == "POST" else None,
                method=self.command, headers=headers)
            try:
                resp = urllib.request.urlopen(req, timeout=300)
            except urllib.error.HTTPError as e:
                last_status = e.code
                try:
                    last_body = e.read(65536)
                except Exception:
                    last_body = b""
                last_ctype = e.headers.get("Content-Type", "application/json") \
                    if e.headers else "application/json"
                _log(f"{prov.get('name', '?')} -> HTTP {e.code}"
                     + (" (failover)" if e.code in RETRY_STATUSES else ""))
                if e.code in RETRY_STATUSES:
                    continue
                break
            except Exception as e:
                last_status, last_body = 502, json.dumps(
                    {"error": {"message": f"upstream unreachable: {type(e).__name__}"}}
                ).encode("utf-8")
                _log(f"{prov.get('name', '?')} -> network error (failover)")
                continue
            # Success (or non-retryable handled above): stream through.
            _log(f"{prov.get('name', '?')} -> HTTP {resp.status}")
            if mask_map:
                # Buffered path: restore placeholders before returning.
                try:
                    raw = resp.read(MAX_BODY)
                finally:
                    resp.close()
                restored = unmask_text(
                    raw.decode("utf-8", "replace"), mask_map).encode("utf-8")
                self.send_response(resp.status)
                ctype = resp.headers.get("Content-Type")
                if ctype:
                    self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(restored)))
                self.end_headers()
                self.wfile.write(restored)
                return
            self.send_response(resp.status)
            ctype = resp.headers.get("Content-Type")
            if ctype:
                self.send_header("Content-Type", ctype)
            length = resp.headers.get("Content-Length")
            if length:
                self.send_header("Content-Length", length)
            else:
                self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                while True:
                    chunk = resp.read(16384)
                    if not chunk:
                        break
                    if length:
                        self.wfile.write(chunk)
                    else:
                        self.wfile.write(b"%X\r\n%s\r\n" % (len(chunk), chunk))
                    self.wfile.flush()
                if not length:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                resp.close()
            return
        # All providers failed (or non-retryable): return last error.
        self.send_response(last_status)
        self.send_header("Content-Type", last_ctype)
        self.send_header("Content-Length", str(len(last_body)))
        self.end_headers()
        if last_body:
            self.wfile.write(last_body)


def health_ok(port=None):
    port = port or proxy_port()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/__health")
        with urllib.request.urlopen(req, timeout=2) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8", "replace"))
            return data.get("instance") == _instance_id()
    except Exception:
        return False


def ensure_running():
    """Spawn the proxy detached if failover is enabled and it is not
    already up. Returns True when the proxy is (or should be) up."""
    settings = load_settings()
    if not settings.get("failover_enabled"):
        return False
    port = proxy_port()
    proxy_token(create=True)
    if health_ok(port):
        return True
    log_path = DATA_DIR / ".codex-portable" / "proxy.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        logf = open(log_path, "ab")
    except Exception:
        logf = subprocess.DEVNULL
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": logf, "stderr": logf,
              "cwd": str(PORTABLE_ROOT)}
    if os.name == "nt":
        kwargs["creationflags"] = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                                   | getattr(subprocess, "DETACHED_PROCESS", 0))
    else:
        kwargs["start_new_session"] = True
    env = dict(os.environ)
    env["CODEX_PORTABLE_DATA"] = str(DATA_DIR)
    subprocess.Popen([sys.executable, str(Path(__file__).resolve())],
                     env=env, **kwargs)
    for _ in range(50):
        if health_ok(port):
            return True
        time.sleep(0.1)
    return False


def main():
    if "--ensure" in sys.argv:
        ok = ensure_running()
        print("proxy up" if ok else "proxy not enabled / not up")
        if not ok and load_settings().get("failover_enabled"):
            print("[proxy] WARNING: failover enabled but proxy failed "
                  "to start; codex will not be able to connect",
                  file=sys.stderr)
            return 1
        return 0
    port = proxy_port()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), ProxyHandler)
    except OSError as e:
        print(f"[proxy] port {port} unavailable: {e}", file=sys.stderr)
        return 1
    try:
        _pid_path().parent.mkdir(parents=True, exist_ok=True)
        _pid_path().write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass
    _log(f"listening on 127.0.0.1:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
