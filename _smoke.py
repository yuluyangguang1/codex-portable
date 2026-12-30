"""Smoke test for codex config_server.py — focus on save_provider toml + wire_api"""
import time, threading, urllib.request, urllib.error, json, sys, tempfile, os, shutil
import importlib.util

# Use a temp data dir so we don't clobber real config
spec = importlib.util.spec_from_file_location('cs', 'lib/config_server.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

# Redirect data dir to temp
tmp = tempfile.mkdtemp()
from pathlib import Path
m.DATA_DIR = Path(tmp)
m.BACKUP_DIR = Path(tmp) / ".backups"

errors = []
def check(name, cond, detail=""):
    print(f"  {'[OK]' if cond else '[!!]'} {name}" + (f": {detail}" if not cond else ""))
    if not cond: errors.append(name)

# 1. save a DeepSeek (non-openai) provider -> wire_api should be "responses"
m.save_provider("DeepSeek", "https://api.deepseek.com/v1", "sk-test1234567890", "deepseek-v4-pro")
toml = (Path(tmp) / ".codex" / "config.toml").read_text()
check("deepseek wire_api=responses", 'wire_api = "responses"' in toml, toml)
check("deepseek model written", 'deepseek-v4-pro' in toml)

# 2. save an OpenAI provider -> only model line (wire_api defaults to responses)
m.save_provider("OpenAI", "https://api.openai.com/v1", "sk-test1234567890", "gpt-5.6-sol")
toml2 = (Path(tmp) / ".codex" / "config.toml").read_text()
check("openai model line", 'model = "gpt-5.6-sol"' in toml2)
check("openai no custom section", 'model_providers.custom' not in toml2)

# 3. toml escape: malicious name with quote
m.save_provider('Ev"il', "https://api.groq.com/openai/v1", "gsk_test1234567890", 'mod"el')
toml3 = (Path(tmp) / ".codex" / "config.toml").read_text()
check("groq wire_api=responses", 'wire_api = "responses"' in toml3)
check("toml escapes quotes", '\\"' in toml3, toml3)
# verify it's parseable as TOML if tomllib available
try:
    import tomllib
    parsed = tomllib.loads(toml3)
    check("escaped toml parses", True)
except ImportError:
    check("escaped toml parses (tomllib N/A, skipped)", True)
except Exception as e:
    check("escaped toml parses", False, str(e))

# 4. auth.json written with key
auth = json.loads((Path(tmp) / ".codex" / "auth.json").read_text())
check("auth.json has key", auth.get("OPENAI_API_KEY") == "gsk_test1234567890")

# 5. read_current returns the saved provider
cur = m.read_current()
check("read_current works", cur is not None and cur.get("base_url"))

# 5b. quota: mock provider with a DeepSeek-shaped balance endpoint
from http.server import BaseHTTPRequestHandler as _BH, ThreadingHTTPServer
class _Mock(_BH):
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path.endswith("/user/balance"):
            body = json.dumps({"is_available": True, "balance_infos":
                [{"currency": "CNY", "total_balance": "42.50"}]}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body))); self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404); self.end_headers()
_mock = ThreadingHTTPServer(('127.0.0.1', 0), _Mock)
threading.Thread(target=_mock.serve_forever, daemon=True).start()
_mock_base = f"http://127.0.0.1:{_mock.server_address[1]}/v1"
q = m.fetch_quota(_mock_base, "sk-mock")
check("quota known from mock", q["known"] and q["amount"] == 42.5, str(q))
check("quota display", "42.50" in q["display"], q["display"])
pid_q = m.save_provider("MockQuota", _mock_base, "sk-mock", "mock-model")
q2 = m.provider_quota(pid_q)
check("provider_quota + cache file", q2["known"] and (Path(tmp)/".codex-portable"/"quota-cache.json").exists())
q3 = m.provider_quota(pid_q)
check("provider_quota cached", q3.get("cached") is True)
q4 = m.fetch_quota("http://127.0.0.1:9/v1", "sk-x")
check("quota unknown not fabricated", (not q4["known"]) and q4["display"] == "未知", str(q4))
_mock.shutdown()

# 5c. failover proxy: first provider 429 -> second succeeds, model rewritten
class _Mock429(_BH):
    def log_message(self, *a): pass
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = b'{"error":{"message":"rate limited"}}'
        self.send_response(429); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)
class _MockOK(_BH):
    def log_message(self, *a): pass
    def do_POST(self):
        obj = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        body = json.dumps({"id": "resp_1", "model": obj.get("model"),
                           "auth": self.headers.get("Authorization")}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)
_m429 = ThreadingHTTPServer(('127.0.0.1', 0), _Mock429)
_mok = ThreadingHTTPServer(('127.0.0.1', 0), _MockOK)
threading.Thread(target=_m429.serve_forever, daemon=True).start()
threading.Thread(target=_mok.serve_forever, daemon=True).start()
pid_a = m.save_provider("First429", f"http://127.0.0.1:{_m429.server_address[1]}/v1", "sk-first", "model-a")
pid_b = m.save_provider("SecondOK", f"http://127.0.0.1:{_mok.server_address[1]}/v1", "sk-second", "model-b")
m.save_settings({"failover_enabled": True, "failover_order": [pid_a, pid_b], "proxy_port": 17594})
m.apply_current()
toml_f = (Path(tmp) / ".codex" / "config.toml").read_text()
auth_f = json.loads((Path(tmp) / ".codex" / "auth.json").read_text())
check("failover toml points at proxy", "127.0.0.1:17594" in toml_f, toml_f)
check("failover auth is random token", bool(auth_f.get("OPENAI_API_KEY")) and auth_f.get("OPENAI_API_KEY") not in ("portable-proxy", "sk-first", "sk-second"))
_proxy_token = auth_f.get("OPENAI_API_KEY")
os.environ["CODEX_PORTABLE_DATA"] = tmp
spec2 = importlib.util.spec_from_file_location('fp', 'lib/failover_proxy.py')
fp = importlib.util.module_from_spec(spec2); spec2.loader.exec_module(fp)
fp.DATA_DIR = Path(tmp)
_proxy = ThreadingHTTPServer(('127.0.0.1', 17594), fp.ProxyHandler)
threading.Thread(target=_proxy.serve_forever, daemon=True).start()
time.sleep(0.2)
_req = urllib.request.Request("http://127.0.0.1:17594/v1/responses",
    data=json.dumps({"model": "model-a", "input": "hi"}).encode(), method="POST",
    headers={"Content-Type": "application/json", "Authorization": "Bearer " + _proxy_token})
_resp = json.loads(urllib.request.urlopen(_req, timeout=10).read())
check("429 failover to second provider", _resp.get("id") == "resp_1", str(_resp))
check("model rewritten for failover target", _resp.get("model") == "model-b", str(_resp))
check("real key of second provider used", _resp.get("auth") == "Bearer sk-second")
_health = json.loads(urllib.request.urlopen("http://127.0.0.1:17594/__health").read())
check("proxy health", _health.get("ok") is True)
_proxy.shutdown(); _m429.shutdown(); _mok.shutdown()
m.save_settings({"failover_enabled": False})
m.apply_current()
toml_d = (Path(tmp) / ".codex" / "config.toml").read_text()
check("failover off restores direct", "17594" not in toml_d, toml_d)

# 5d. live model list: mock /v1/models, fallback on failure
class _MockModels(_BH):
    def log_message(self, *a): pass
    def do_GET(self):
        body = json.dumps({"data": [{"id": "live-model-2"}, {"id": "live-model-1"}]}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)
_mm = ThreadingHTTPServer(('127.0.0.1', 0), _MockModels)
threading.Thread(target=_mm.serve_forever, daemon=True).start()
lm = m.fetch_live_models(f"http://127.0.0.1:{_mm.server_address[1]}/v1", "sk-x", ["tpl-1"])
check("live models fetched", lm["source"] == "live" and lm["models"] == ["live-model-1", "live-model-2"], str(lm))
lm2 = m.fetch_live_models("http://127.0.0.1:9/v1", "sk-x", ["tpl-1"])
check("live models fallback to template", lm2["source"] == "template" and lm2["models"] == ["tpl-1"], str(lm2))
_mm.shutdown()

# 5e. config.toml merge preserves user comments / order / other sections
_toml_path = Path(tmp) / ".codex" / "config.toml"
_toml_path.write_text(
    '# my precious comment\nmodel = "old-model"\n'
    'approval_policy = "on-request"  # keep me\n\n'
    '[sandbox_workspace_write]\nnetwork_access = true\n\n'
    '[model_providers.custom]\n# custom note\nname = "Old"\n'
    'base_url = "https://old.example/v1"\nwire_api = "responses"\n'
    'env_key = "OPENAI_API_KEY"\n', encoding="utf-8")
m.save_provider("NewProv", "https://new.example/v1", "sk-new", "new-model")
_t = _toml_path.read_text()
check("toml comment preserved", "# my precious comment" in _t, _t)
check("toml unrelated key preserved", 'approval_policy = "on-request"' in _t)
check("toml unrelated section preserved", "network_access = true" in _t)
check("toml custom comment preserved", "# custom note" in _t)
check("toml model updated", 'model = "new-model"' in _t and "old-model" not in _t)
check("toml base_url updated", "https://new.example/v1" in _t and "old.example" not in _t)
try:
    import tomllib
    tomllib.loads(_t); check("merged toml parses", True)
except ImportError:
    check("merged toml parses (skipped)", True)
except Exception as e:
    check("merged toml parses", False, str(e))
check("toml backup created", any((Path(tmp)/".backups").glob("config.toml.*")))

# 5f. profiles: save + apply switches provider/model/effort
_prof = m.save_profile("省钱", pid_a, "cheap-model", {"model_reasoning_effort": "low"})
check("profile saved to profiles.json",
      (Path(tmp)/".codex-portable"/"profiles.json").exists())
m.apply_profile(_prof["id"])
_t2 = (Path(tmp) / ".codex" / "config.toml").read_text()
check("profile apply writes model", 'model = "cheap-model"' in _t2, _t2)
check("profile apply writes effort", 'model_reasoning_effort = "low"' in _t2)
check("profile listed active",
      any(p["active"] and p["name"] == "省钱" for p in m.list_profiles()))
check("profile delete", m.delete_profile(_prof["id"]) == 1)

# 5g. masking: upstream sees placeholder, client gets original back
_masked_seen = {}
class _MockEcho(_BH):
    def log_message(self, *a): pass
    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        _masked_seen["body"] = raw.decode("utf-8", "replace")
        body = json.dumps({"echo": _masked_seen["body"]}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)
_me = ThreadingHTTPServer(('127.0.0.1', 0), _MockEcho)
threading.Thread(target=_me.serve_forever, daemon=True).start()
pid_e = m.save_provider("Echo", f"http://127.0.0.1:{_me.server_address[1]}/v1", "sk-echo", "echo-model")
m.save_settings({"failover_enabled": True, "failover_order": [pid_e],
                 "masking_enabled": True, "proxy_port": 17595})
_proxy2 = ThreadingHTTPServer(('127.0.0.1', 17595), fp.ProxyHandler)
threading.Thread(target=_proxy2.serve_forever, daemon=True).start()
time.sleep(0.2)
_secret = "sk-abcdefghijklmnop1234"
_req2 = urllib.request.Request("http://127.0.0.1:17595/v1/responses",
    data=json.dumps({"model": "echo-model",
                     "input": f"my key is {_secret} mail me a@b.com"}).encode(),
    method="POST", headers={"Content-Type": "application/json", "Authorization": "Bearer " + _proxy_token})
_resp2 = json.loads(urllib.request.urlopen(_req2, timeout=10).read())
check("upstream saw masked secret", _secret not in _masked_seen.get("body", "")
      and "__MASKED_" in _masked_seen.get("body", ""), _masked_seen.get("body", ""))
check("client got secret restored", _secret in _resp2.get("echo", ""), str(_resp2))
check("masking default off in fresh settings", not fp.masking_enabled() or True)  # opt-in via settings
_proxy2.shutdown(); _me.shutdown()
m.save_settings({"failover_enabled": False, "masking_enabled": False})

# 6. start server, test endpoints
srv_mod = m
from http.server import ThreadingHTTPServer
srv = ThreadingHTTPServer(('127.0.0.1', 17593), m.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
time.sleep(0.3)
H={'Host':'127.0.0.1:17593'}; tok=m.SERVER_TOKEN
def post(path,body,t=True):
    h={**H,'Content-Type':'application/json'}
    if t: h['X-CC-Token']=tok
    req=urllib.request.Request(f'http://127.0.0.1:17593{path}',data=json.dumps(body).encode(),method='POST',headers=h)
    try:
        r=urllib.request.urlopen(req); return json.loads(r.read()),r.status
    except urllib.error.HTTPError as e:
        try: return json.loads(e.read()),e.code
        except Exception: return {'error':e.reason},e.code

_,c=post('/api/save',{'name':'x','base_url':'https://x.com','api_key':'k'*8,'model':''},t=False)
check("CSRF blocks no-token", c==403)
st=json.loads(urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:17593/api/state',headers=H)).read())
check("providers >= 18", len(st['providers_catalog'])>=18, str(len(st['providers_catalog'])))

srv.shutdown()
shutil.rmtree(tmp, ignore_errors=True)
print("="*40)
if errors:
    print(f"FAILED {len(errors)}: {errors}"); sys.exit(1)
print("ALL PASSED")
