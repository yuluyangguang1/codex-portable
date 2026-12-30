#!/usr/bin/env python3
"""
Codex CLI Portable — 配置中心 (Config Center)

A self-contained, dependency-free (stdlib-only) local web config panel,
styled consistently with the OpenClaw / Hermes / Claude portable config centers.

Provider profiles live in our own JSON store at
data/.codex-portable/providers.json; the active provider is written to the
codex-native auth.json + config.toml at data/.codex/. Nothing outside the
portable folder is read or written. A legacy data/.cc-switch/cc-switch.db
from older versions is imported read-only, once, on first run.

Usage:
  python3 lib/config_server.py            # serve on 127.0.0.1:17590
"""
import json
import secrets
import os
import sqlite3
import sys
import time
import uuid
import re
import threading
import urllib.request
import urllib.error
from datetime import datetime, timezone
import webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path

SCRIPT_DIR = Path(__file__).parent.resolve()
PORTABLE_ROOT = SCRIPT_DIR.parent if SCRIPT_DIR.name == "lib" else SCRIPT_DIR
DATA_DIR = PORTABLE_ROOT / "data"

def _read_version():
    vf = PORTABLE_ROOT / "VERSION"
    try:
        return vf.read_text(encoding="utf-8").strip()
    except Exception:
        return "dev"

VERSION = _read_version()

PORT = 17590          # config-center port

# Per-process CSRF token (same design as claude-portable + openclaw).
SERVER_TOKEN = secrets.token_hex(32)

# ── Provider catalog ────────────────────────────────────────────────
# Codex CLI talks the OpenAI wire protocol (responses API or chat
# completions). Third-party providers must expose an OpenAI-compatible
# endpoint. The key is stored in auth.json as OPENAI_API_KEY, and the
# base_url + model go into config.toml.
# Models updated 2026-08-26 (verified via OpenRouter /api/v1/models).
PROVIDERS = [
    # ── 海外主流 ──
    {"id": "openai", "name": "OpenAI 官方", "base_url": "https://api.openai.com/v1",
     "models": ["gpt-5.6-sol-pro", "gpt-5.6-sol", "gpt-5.6-terra-pro", "gpt-5.6-terra",
                "gpt-5.6-luna-pro", "gpt-5.6-luna",
                "gpt-5.5-pro", "gpt-5.5"],
     "key_hint": "sk-...", "note": "官方直连，GPT-5.6 Sol/Terra/Luna 最新",
     "tags": ["hot"]},
    {"id": "anthropic", "name": "Anthropic (Claude)", "base_url": "https://api.anthropic.com/v1",
     "models": ["claude-fable-5", "claude-opus-5", "claude-opus-5-fast", "claude-opus-4-8-fast", "claude-opus-4-8",
                "claude-opus-4-7-fast", "claude-opus-4-7", "claude-opus-4-6-fast", "claude-opus-4-6", "claude-opus-4-5",
                "claude-sonnet-5", "claude-sonnet-4-6", "claude-haiku-latest", "claude-opus-4", "claude-haiku-4-5"],
     "key_hint": "sk-ant-...", "note": "Claude Fable 5 最新，需 Anthropic API Key",
     "tags": ["hot"]},
    {"id": "openrouter", "name": "OpenRouter (聚合)", "base_url": "https://openrouter.ai/api/v1",
     "models": ["openai/gpt-5.6-sol-pro", "openai/gpt-5.6-sol", "openai/gpt-5.6-luna-pro",
                "openai/gpt-5.5-pro", "openai/gpt-5.5",
                "anthropic/claude-fable-5", "anthropic/claude-opus-5", "anthropic/claude-opus-5-fast",
                "google/gemini-3.7-flash", "google/gemini-3.6-flash", "google/gemini-3.5-flash-lite",
                "deepseek/deepseek-v4-pro", "deepseek/deepseek-v4-pro-0813", "deepseek/deepseek-v4-flash",
                "x-ai/grok-4.6", "x-ai/grok-4.5", "x-ai/grok-4.3", "x-ai/grok-4.20-multi-agent",
                "qwen/qwen3.7-max", "qwen/qwen3.7-plus", "qwen/qwen3.7-flash",
                "meta-llama/llama-4-maverick", "meta-llama/llama-4-scout",
                "moonshotai/kimi-k3", "z-ai/glm-5.3", "z-ai/glm-5.2", "z-ai/glm-5.1",
                "minimax/minimax-m3", "minimax/minimax-m2.7", "mistralai/mistral-large"],
     "key_hint": "sk-or-...", "note": "聚合 100+ 模型，一个 Key 通用",
     "tags": ["hot", "cheap"]},    {"id": "xai", "name": "xAI (Grok)", "base_url": "https://api.x.ai/v1",
     "models": ["grok-4.6", "grok-4.5", "grok-4.3", "grok-4.20", "grok-4.20-multi-agent"],
     "key_hint": "xai-...", "note": "Grok 4.3 最新，多智能体模式",
     "tags": ["hot"]},
    {"id": "mistral", "name": "Mistral", "base_url": "https://api.mistral.ai/v1",
     "models": ["mistral-large-2512", "mistral-large-latest", "mistral-medium-latest",
                "mistral-small-latest", "codestral-latest", "pixtral-large-latest",
                "ministral-8b-latest"],
     "key_hint": "粘贴 Mistral API Key", "note": "Mistral Large 3 最新，Codestral 代码专精",
     "tags": ["hot"]},
    {"id": "deepseek", "name": "DeepSeek", "base_url": "https://api.deepseek.com/v1",
     "models": ["deepseek-v4-pro", "deepseek-v4-pro-0813", "deepseek-v4-flash", "deepseek-v4-flash-0731", "deepseek-r1",
                "deepseek-r1-0528", "deepseek-chat"],
     "key_hint": "sk-...", "note": "V4 系列 + R1 推理，性价比极高",
     "tags": ["hot", "cn", "cheap"]},
    {"id": "groq", "name": "Groq", "base_url": "https://api.groq.com/openai/v1",
     "models": ["llama-4-scout-17b-16e-instruct", "llama-4-maverick",
                "llama-3.3-70b-versatile", "deepseek-r1-distill-llama-70b",
                "qwen/qwen3-32b", "gemma2-9b-it"],
     "key_hint": "gsk_...", "note": "超快推理，Llama 4 / DeepSeek R1 蒸馏",
     "tags": ["fast", "free"]},
    {"id": "perplexity", "name": "Perplexity", "base_url": "https://api.perplexity.ai",
     "models": ["sonar-pro", "sonar-reasoning-pro", "sonar-deep-research",
                "sonar-reasoning", "sonar"],
     "key_hint": "pplx-...", "note": "联网搜索增强，Deep Research 深度研究",
     "tags": ["hot"]},
    {"id": "cohere", "name": "Cohere", "base_url": "https://api.cohere.com/v2",
     "models": ["command-a", "command-r-plus", "command-r"],
     "key_hint": "粘贴 Cohere API Key", "note": "Command A 最新，企业级 RAG",
     "tags": ["free"]},
    {"id": "amazon", "name": "Amazon (Nova)", "base_url": "https://bedrock-runtime.us-east-1.amazonaws.com/v1",
     "models": ["nova-premier-v1", "nova-pro-v1", "nova-lite-v1", "nova-micro-v1"],
     "key_hint": "粘贴 AWS Bedrock API Key", "note": "Amazon Nova 系列，AWS 原生",
     "tags": ["free"]},
    # ── 开源聚合 / 高速推理 ──
    {"id": "together", "name": "Together", "base_url": "https://api.together.xyz/v1",
     "models": ["meta-llama/Llama-4-Maverick-17B-128E-Instruct-FP8",
                "deepseek-ai/DeepSeek-V4-Pro", "Qwen/Qwen3-Coder-480B-A35B-Instruct",
                "moonshotai/Kimi-K2.6", "zai-org/GLM-5.1",
                "MiniMaxAI/MiniMax-M3"],
     "key_hint": "粘贴 Together API Key", "note": "开源模型托管，Llama 4 / V4 Pro",
     "tags": ["cheap"]},
    {"id": "fireworks", "name": "Fireworks", "base_url": "https://api.fireworks.ai/inference/v1",
     "models": ["accounts/fireworks/models/llama4-maverick-instruct-basic",
                "accounts/fireworks/models/llama4-scout-instruct-basic",
                "accounts/fireworks/models/deepseek-v4-pro",
                "accounts/fireworks/models/qwen3-coder-480b-a35b-instruct"],
     "key_hint": "粘贴 Fireworks API Key", "note": "高速推理，Llama 4 / V4 Pro",
     "tags": ["fast", "cheap"]},
    {"id": "deepinfra", "name": "DeepInfra", "base_url": "https://api.deepinfra.com/v1/openai",
     "models": ["deepseek-ai/DeepSeek-V4-Pro",
                "meta-llama/Llama-4-Maverick-17B-128E-Instruct",
                "Qwen/Qwen3-Coder", "zai-org/GLM-5.1",
                "moonshotai/Kimi-K2.6"],
     "key_hint": "粘贴 DeepInfra API Key", "note": "极低价格开源模型",
     "tags": ["cheap"]},
    {"id": "cerebras", "name": "Cerebras", "base_url": "https://api.cerebras.ai/v1",
     "models": ["llama-4-scout-17b-16e-instruct", "llama-4-maverick-17b-128e-instruct",
                "llama3.3-70b", "qwen-3-coder-480b", "qwen-3-32b",
                "deepseek-r1-distill-llama-70b"],
     "key_hint": "粘贴 Cerebras API Key", "note": "1500 tok/s 极速推理，免费额度",
     "tags": ["fast", "free"]},
    # ── 国产模型 ──
    {"id": "dashscope", "name": "通义千问 / 阿里", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "models": ["qwen3.7-max", "qwen3.7-plus", "qwen3.7-flash", "qwen3.6-max-preview", "qwen3.6-plus",
                "qwen3-coder-plus", "qwen3-coder", "qwen-max-latest", "qwen-plus-latest"],
     "key_hint": "sk-...", "note": "阿里云，Qwen 3.7 最新，Coder 代码专精",
     "tags": ["cn", "hot"]},
    {"id": "zhipu", "name": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4",
     "models": ["glm-5.3", "glm-5.2", "glm-5.1", "glm-5-turbo", "glm-5", "glm-4.7", "glm-4.7-flash",
                "glm-4.6", "glm-4.5-air"],
     "key_hint": "粘贴智谱 API Key", "note": "GLM-5.1 最新，全系列 OpenAI 兼容",
     "tags": ["cn", "hot"]},    {"id": "doubao", "name": "豆包 / 火山引擎", "base_url": "https://ark.cn-beijing.volces.com/api/v3",
     "models": ["doubao-seed-1.6", "doubao-seed-1.6-thinking", "doubao-1.5-pro-256k",
                "doubao-1.5-lite-32k"],
     "key_hint": "粘贴火山引擎 API Key", "note": "字节跳动，Seed 1.6 最新",
     "tags": ["cn", "cheap"]},
    {"id": "minimax", "name": "MiniMax (海螺)", "base_url": "https://api.minimaxi.com/v1",
     "models": ["MiniMax-M3", "MiniMax-M2.7", "MiniMax-M2.7-highspeed", "MiniMax-M2.5"],
     "key_hint": "粘贴 MiniMax API Key", "note": "M3 最新，OpenAI 兼容",
     "tags": ["cn"]},
    {"id": "stepfun", "name": "阶跃星辰 (Step)", "base_url": "https://api.stepfun.com/v1",
     "models": ["step-3.7-flash", "step-3.5-flash", "step-2-16k", "step-2-mini"],
     "key_hint": "粘贴阶跃星辰 API Key", "note": "Step 3.7 最新，速度快",
     "tags": ["cn", "fast"]},    {"id": "ernie", "name": "文心一言 / 百度", "base_url": "https://aip.baidubce.com/rpc/2.0/ai_custom/v1/wenxinworkshop/chat",
     "models": ["ernie-4.5-turbo-128k", "ernie-x1-turbo", "ernie-4.0-turbo",
                "ernie-4.0-8k", "ernie-3.5-8k"],
     "key_hint": "粘贴百度 API Key", "note": "百度文心，ERNIE 4.5 最新",
     "tags": ["cn"]},
    {"id": "siliconflow", "name": "SiliconFlow (硅基流动)", "base_url": "https://api.siliconflow.cn/v1",
     "models": ["deepseek-ai/DeepSeek-V4-Pro", "Qwen/Qwen3.7-Max",
                "moonshotai/Kimi-K2.6", "THUDM/GLM-5.1",
                "deepseek-ai/DeepSeek-R1"],
     "key_hint": "sk-...", "note": "国产聚合，多模型一站式",
     "tags": ["cn", "cheap"]},
    # ── 小米 MiMo ──
    # ── OpenCodex 集成: openai-chat 适配器 Provider ──
    {"id": "kimi", "name": "Kimi (月之暗面)", "base_url": "https://api.kimi.com/coding/v1",
     "models": ["kimi-k3", "kimi-k2.7-code", "kimi-k2.6", "kimi-k2.5", "moonshot-v1-128k"],
     "key_hint": "粘贴 Kimi API Key", "note": "Kimi K2.7 最新，代码专精",
     "tags": ["cn", "hot"]},
    {"id": "xiaomi", "name": "小米 MiMo", "base_url": "https://api.xiaomimimo.com/v1",
     "models": ["mimo-v2.5-pro", "mimo-v2.5"],
     "key_hint": "粘贴小米 API Key", "note": "MiMo v2.5 Pro 最新",
     "tags": ["cn"]},
    {"id": "huggingface", "name": "HuggingFace", "base_url": "https://router.huggingface.co/v1",
     "models": ["meta-llama/Llama-4-Scout-17B-16E-Instruct", "Qwen/Qwen3-235B-A22B",
                "deepseek-ai/DeepSeek-V4-Pro"],
     "key_hint": "hf_...", "note": "开源模型推理，免费额度",
     "tags": ["free"]},
    {"id": "nvidia", "name": "NVIDIA NIM", "base_url": "https://integrate.api.nvidia.com/v1",
     "models": ["meta/llama-4-scout-17b-16e-instruct", "nvidia/llama-3.1-nemotron-ultra-253b-v1"],
     "key_hint": "nvapi-...", "note": "NVIDIA 推理，免费额度",
     "tags": ["free", "fast"]},
    {"id": "sambanova", "name": "SambaNova", "base_url": "https://api.sambanova.ai/v1",
     "models": ["Meta-Llama-4-Scout-17B-16E-Instruct", "DeepSeek-V4-Pro"],
     "key_hint": "粘贴 SambaNova API Key", "note": "高速推理",
     "tags": ["fast"]},
    {"id": "ollama", "name": "Ollama (本地)", "base_url": "http://localhost:11434/v1",
     "models": ["llama3.3:70b", "qwen3:32b", "deepseek-v4:latest", "codellama:34b"],
     "key_hint": "通常无需 Key", "note": "本地模型，无需 API Key",
     "tags": ["local", "free"]},
    {"id": "vllm", "name": "vLLM (本地)", "base_url": "http://localhost:8000/v1",
     "models": [], "custom": True,
     "key_hint": "通常无需 Key", "note": "本地 vLLM 推理",
     "tags": ["local", "free"]},
    {"id": "lm-studio", "name": "LM Studio (本地)", "base_url": "http://localhost:1234/v1",
     "models": [], "custom": True,
     "key_hint": "无需 Key", "note": "本地 LM Studio",
     "tags": ["local", "free"]},
    {"id": "moonshot", "name": "Moonshot (Kimi API)", "base_url": "https://api.moonshot.ai/v1",
     "models": ["moonshot-v1-128k", "moonshot-v1-32k", "moonshot-v1-8k"],
     "key_hint": "sk-...", "note": "Moonshot API",
     "tags": ["cn"]},
    {"id": "cloudflare-workers-ai", "name": "Cloudflare Workers AI", "base_url": "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1",
     "models": ["@cf/meta/llama-3.3-70b-instruct-fp8-fast"],
     "key_hint": "粘贴 Cloudflare API Key", "note": "Cloudflare 推理，免费额度",
     "tags": ["free"]},
    {"id": "vercel-ai-gateway", "name": "Vercel AI Gateway", "base_url": "https://ai-gateway.vercel.sh/v1",
     "models": ["gpt-5.5", "claude-opus-5", "gemini-3.6-flash"],
     "key_hint": "粘贴 Vercel API Key", "note": "Vercel AI 网关",
     "tags": []},
    # ── 自定义 ──
    {"id": "custom", "name": "自定义 / 中转站", "base_url": "",
     "models": [], "custom": True,
     "key_hint": "粘贴中转站 API Key", "note": "填写中转站/自建网关的 base_url",
     "tags": []},
]

# ── Model catalog hot-update (ported from openclaw-portable v1.2.0) ──
# Catalog data lives in two places:
#   repo-root models-catalog.json          ← maintainer's single source (shipped)
#   data/.codex-portable/models-catalog.json  ← user-pulled cache (survives updates)
# Users pull the latest via POST /api/models/refresh, which walks a source
# list (jsDelivr → raw.githubusercontent → ghproxy mirror) so it works from
# both global and CN networks. Advanced users can override the source list by
# writing data/.codex-portable/catalog-sources.json.
CATALOG_USER = DATA_DIR / ".codex-portable" / "models-catalog.json"
CATALOG_SHIPPED = PORTABLE_ROOT / "models-catalog.json"
CATALOG_STALE_MS = 7 * 24 * 3600 * 1000
MODEL_CATALOG_FETCH_CAP = 2 * 1024 * 1024  # 2 MB — real catalogs are <300 KB
DEFAULT_CATALOG_SOURCES = [
    "https://cdn.jsdelivr.net/gh/yuluyangguang1/codex-portable@main/models-catalog.json",
    "https://raw.githubusercontent.com/yuluyangguang1/codex-portable/main/models-catalog.json",
    "https://ghproxy.net/https://raw.githubusercontent.com/yuluyangguang1/codex-portable/main/models-catalog.json",
]

_catalog_lock = threading.Lock()
_store_lock = threading.RLock()


def _read_catalog_file(file_path):
    """Parse + structurally validate a catalog file. Returns dict or None."""
    try:
        if not os.path.exists(file_path):
            return None
        j = json.loads(open(file_path, encoding="utf-8").read())
        if not isinstance(j, dict) or not isinstance(j.get("providers"), list):
            return None
        return j
    except Exception:
        return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _urlopen_noredirect(req, timeout=10, context=None):
    opener = urllib.request.build_opener(
        _NoRedirect,
        urllib.request.HTTPSHandler(context=context) if context
        else urllib.request.HTTPSHandler())
    return opener.open(req, timeout=timeout)


def _sanitize_catalog(raw):
    """Normalize + sanitize an untrusted catalog. Returns clean
    {version, updatedAt, providers} or None if too malformed.
    Everything the frontend interpolates flows through here first —
    length caps and charset restrictions keep the render path safe even
    though the frontend escapes as well (defense in depth)."""
    lst = raw if isinstance(raw, list) else (
        raw.get("providers") if isinstance(raw, dict) and isinstance(raw.get("providers"), list) else None)
    if not lst or len(lst) < 1 or len(lst) > 300:
        return None
    seen = set()
    out = []
    total_models = 0
    for item in lst:
        if not isinstance(item, dict):
            continue
        pid = item.get("id")
        pid = pid.strip()[:64] if isinstance(pid, str) else ""
        if not pid or re.search(r'[\r\n"\'\\<>/]', pid) or pid in seen:
            continue
        seen.add(pid)

        def clean_text(v, mx):
            return str(v).replace("<", "").replace(">", "").strip()[:mx] if v is not None else ""

        p = {"id": pid,
             "name": clean_text(item.get("name"), 80) or pid,
             "models": [], "tags": []}
        if isinstance(item.get("models"), list):
            p["models"] = [str(m).strip()[:200] for m in item["models"]
                           if isinstance(m, str) and m.strip()][:1000]
        total_models += len(p["models"])
        if total_models > 20000:
            return None
        if isinstance(item.get("tags"), list):
            p["tags"] = [t for t in item["tags"] if isinstance(t, str)
                         and re.match(r'^[a-z]{1,12}$', t)][:8]
        _base = item.get("base") or item.get("base_url")
        if isinstance(_base, str):
            p["base"] = _base.strip()[:500]
            p["base_url"] = p["base"]
        _desc = item.get("desc") or item.get("note")
        if isinstance(_desc, str):
            p["desc"] = clean_text(_desc, 200)
            p["note"] = p["desc"]
        p.setdefault("note", "")
        p.setdefault("base_url", "")
        p["key_hint"] = clean_text(item.get("key_hint"), 80) or "粘贴 API Key"
        p["custom"] = bool(item.get("custom") or item.get("isCustom"))
        link = item.get("link")
        if isinstance(link, str) and link.startswith("https://"):
            p["link"] = link[:300]
        if item.get("isLocal") is True:
            p["isLocal"] = True
        if item.get("isCustom") is True:
            p["isCustom"] = True
        out.append(p)
    # A real catalog has dozens of providers; a handful of valid entries
    # inside garbage means we parsed the wrong thing — reject.
    if len(out) < 3:
        return None
    version = raw.get("version", "unknown") if isinstance(raw, dict) else "unknown"
    updated = raw.get("updatedAt") if isinstance(raw, dict) else None
    return {
        "version": str(version)[:40],
        "updatedAt": str(updated)[:40] if updated else datetime.now(timezone.utc).isoformat(),
        "providers": out,
    }


def _write_user_catalog(catalog, source):
    os.makedirs(CATALOG_USER.parent, exist_ok=True)
    to_write = dict(catalog, fetchedAt=datetime.now(timezone.utc).isoformat(), source=source)
    tmp = str(CATALOG_USER) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(to_write, f, ensure_ascii=False)
    os.replace(tmp, CATALOG_USER)
    return to_write


def _fetch_catalog_sources():
    """Walk DEFAULT_CATALOG_SOURCES (or user override); return (catalog, source, errors)."""
    sources = list(DEFAULT_CATALOG_SOURCES)
    custom_path = DATA_DIR / ".codex-portable" / "catalog-sources.json"
    try:
        custom = json.loads(open(custom_path, encoding="utf-8").read())
        if isinstance(custom, list) and custom and all(
                isinstance(u, str) and u.startswith("http") for u in custom):
            sources = custom[:8]
    except Exception:
        pass
    errors = []
    for url in sources:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "CodexPortable"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                raw = resp.read(MODEL_CATALOG_FETCH_CAP + 1)
            if len(raw) > MODEL_CATALOG_FETCH_CAP:
                errors.append(url + " → too large")
                continue
            parsed = json.loads(raw.decode("utf-8"))
            clean = _sanitize_catalog(parsed)
            if not clean:
                errors.append(url + " → catalog invalid")
                continue
            return clean, url, errors
        except Exception as e:
            errors.append(f"{url} → {e}")
    return None, None, errors



# ═══════════════════════════════════════════════════════════════
#  Provider store (our own JSON; no cc-switch)
# ═══════════════════════════════════════════════════════════════
def _store_path():
    return DATA_DIR / ".codex-portable" / "providers.json"


def _legacy_db_path():
    return DATA_DIR / ".cc-switch" / "cc-switch.db"


def _empty_store():
    return {"version": 1, "current_id": None, "providers": []}


def _load_store():
    """Load providers.json; on first run, import legacy cc-switch DB
    read-only (old portable data) so existing users keep their keys."""
    path = _store_path()
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("providers"), list):
                data["providers"] = [
                    x for x in data["providers"]
                    if isinstance(x, dict) and x.get("id") and x.get("name")]
                return data
        except Exception:
            try:
                path.replace(path.with_suffix(
                    ".corrupt-%d.json" % int(time.time())))
            except Exception:
                pass
        return _empty_store()
    store = _import_legacy_cc_switch()
    if store["providers"]:
        _save_store(store)
    return store


def _import_legacy_cc_switch():
    store = _empty_store()
    if (DATA_DIR / ".codex-portable" / ".legacy-imported").exists():
        return store
    legacy = _legacy_db_path()
    if not legacy.exists():
        return store
    try:
        db = sqlite3.connect(f"file:{legacy}?mode=ro", uri=True, timeout=5.0)
        try:
            rows = db.execute(
                "SELECT id, name, settings_config, is_current FROM providers "
                "WHERE app_type='codex'").fetchall()
        finally:
            db.close()
    except Exception:
        return store
    for pid, name, settings, is_current in rows:
        try:
            env = (json.loads(settings or "{}") or {}).get("env", {})
        except Exception:
            continue
        base_url = (env.get("OPENAI_BASE_URL") or "").strip()
        api_key = (env.get("OPENAI_API_KEY") or "").strip()
        if not base_url or not api_key:
            continue
        store["providers"].append({
            "id": (pid if pid and all(c.isalnum() or c in "-_" for c in str(pid)) else str(uuid.uuid4())), "name": name or "Custom",
            "base_url": base_url, "api_key": api_key,
            "model": (env.get("CODEX_MODEL") or "").strip(),
            "created_at": int(time.time() * 1000),
        })
        if is_current:
            store["current_id"] = store["providers"][-1]["id"]
    if store["providers"] and not store["current_id"]:
        store["current_id"] = store["providers"][0]["id"]
    return store


def _save_store(store):
    with _store_lock:
        return _save_store_locked(store)


def _save_store_locked(store):
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, json.dumps(store, ensure_ascii=False, indent=2))


def read_current():
    """Return the currently-active provider as a dict, or None."""
    store = _load_store()
    for prov in store["providers"]:
        if prov.get("id") == store.get("current_id"):
            return dict(prov)
    return None


def list_providers():
    store = _load_store()
    out = [{"id": p["id"], "name": p["name"], "base_url": p.get("base_url", ""),
            "model": p.get("model", ""),
            "active": p["id"] == store.get("current_id")}
           for p in store["providers"]]
    out.sort(key=lambda p: (not p["active"], p["name"]))
    return out


def save_provider(name, base_url, api_key, model):
    """Save a provider profile, mark it current, and write the
    codex-native auth.json + config.toml under data/.codex/."""
    base_url = (base_url or "").strip().rstrip("/")
    api_key = (api_key or "").strip()
    model = (model or "").strip()
    if not base_url:
        raise ValueError("base_url 不能为空")
    store = _load_store()
    existing = next((x for x in store["providers"]
                     if x.get("base_url") == base_url
                     and x.get("name") == (name or "Custom")), None)
    if not api_key:
        if existing and existing.get("api_key"):
            api_key = existing["api_key"]
        else:
            raise ValueError("api_key 不能为空")
    if existing:
        pid = existing["id"]
        existing.update({"api_key": api_key, "model": model})
    else:
        pid = str(uuid.uuid4())
        store["providers"].append({
            "id": pid, "name": name or "Custom", "base_url": base_url,
            "api_key": api_key, "model": model,
            "created_at": int(time.time() * 1000),
        })
    store["current_id"] = pid
    _save_store(store)
    apply_current()
    return pid


# ── Settings (failover proxy etc.) ──────────────────────────────────
def _settings_path():
    return DATA_DIR / ".codex-portable" / "settings.json"


def load_settings():
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def save_settings(patch):
    settings = load_settings()
    settings.update(patch or {})
    _settings_path().parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(_settings_path(),
                  json.dumps(settings, ensure_ascii=False, indent=2))
    return settings


def _merge_config_toml(existing, name, base_url, model, extra=None):
    """Merge managed keys into an existing config.toml, preserving the
    user's comments, key order and unrelated sections (magpie-style).
    Only model / model_provider / model_reasoning_effort and the
    [model_providers.custom] block are managed."""
    is_custom = base_url != "https://api.openai.com/v1"
    top_updates = {}
    if is_custom:
        top_updates["model_provider"] = '"custom"'
        top_updates["model"] = f'"{_toml_escape(model or "gpt-5.6-sol")}"'
    elif model:
        top_updates["model"] = f'"{_toml_escape(model)}"'
    if extra and extra.get("model_reasoning_effort"):
        top_updates["model_reasoning_effort"] = \
            f'"{_toml_escape(extra["model_reasoning_effort"])}"'
    custom_updates = {}
    if is_custom:
        custom_updates = {
            "name": f'"{_toml_escape(name or "Custom")}"',
            "base_url": f'"{_toml_escape(base_url)}"',
            "wire_api": '"responses"',
            "env_key": '"OPENAI_API_KEY"',
        }
    lines = (existing or "").splitlines()
    out = []
    section = None            # None = top level
    seen_top = set()
    seen_custom = set()
    custom_header_idx = None  # index in out where custom section starts
    skipping_custom = False   # dropping stale custom block (OpenAI direct)

    def flush_missing_top():
        for k, v in top_updates.items():
            if k not in seen_top:
                out.append(f"{k} = {v}")
                seen_top.add(k)

    for line in lines:
        header = re.match(r'^\s*\[([^\]]+)\]\s*(#.*)?$', line)
        if header:
            if section is None:
                flush_missing_top()
            section = header.group(1).strip()
            skipping_custom = (section == "model_providers.custom"
                               and not is_custom)
            if skipping_custom:
                continue
            if section == "model_providers.custom":
                custom_header_idx = len(out)
            out.append(line)
            continue
        if skipping_custom:
            # Drop managed keys of the stale block; keep user comments
            # by moving them out as plain comments.
            if line.strip().startswith("#"):
                out.append(line)
            continue
        key_m = re.match(r'^(\s*)([A-Za-z0-9_-]+)\s*=', line)
        if key_m:
            key = key_m.group(2)
            if section is None and key in top_updates:
                out.append(f"{key} = {top_updates[key]}")
                seen_top.add(key)
                continue
            if section is None and key == "model_provider" and not is_custom:
                continue  # stale pointer to custom provider
            if section == "model_providers.custom" and key in custom_updates:
                out.append(f"{key} = {custom_updates[key]}")
                seen_custom.add(key)
                continue
        out.append(line)
    if section is None:
        flush_missing_top()
    if is_custom:
        missing = [k for k in custom_updates if k not in seen_custom]
        if custom_header_idx is None:
            if out and out[-1].strip():
                out.append("")
            out.append("[model_providers.custom]")
            for k in missing:
                out.append(f"{k} = {custom_updates[k]}")
        elif missing:
            # Insert missing keys right after the section header.
            insert_at = custom_header_idx + 1
            for k in reversed(missing):
                out.insert(insert_at, f"{k} = {custom_updates[k]}")
    text = "\n".join(out).strip("\n")
    return text + "\n" if text else ""


def _write_codex_config(name, base_url, api_key, model, extra=None):
    """Write auth.json + config.toml for codex CLI consumption.
    config.toml is merged (comments/order preserved), backed up and
    replaced atomically via _atomic_write (tmp + fsync + rename)."""
    codex_dir = DATA_DIR / ".codex"
    codex_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write(codex_dir / "auth.json",
                  json.dumps({"OPENAI_API_KEY": api_key},
                             ensure_ascii=False, indent=2))
    toml_path = codex_dir / "config.toml"
    existing = ""
    try:
        if toml_path.exists():
            raw = toml_path.read_bytes()
            try:
                existing = raw.decode("utf-8")
            except UnicodeDecodeError:
                # GBK etc.: back up original, decode losslessly-ish
                try:
                    toml_path.with_suffix(".toml.bak-encoding").write_bytes(raw)
                except Exception:
                    pass
                existing = raw.decode("gb18030", "replace")
    except Exception:
        existing = ""
    _atomic_write(toml_path,
                  _merge_config_toml(existing, name, base_url, model, extra))


def apply_current(model_override=None, extra=None):
    """Apply the current provider to auth.json/config.toml. When the
    failover proxy is enabled, codex points at the local proxy and
    auth.json holds only a placeholder (real keys stay in
    providers.json, used by the proxy)."""
    cur = read_current()
    if not cur:
        return False
    settings = load_settings()
    order = settings.get("failover_order") or []
    if settings.get("failover_enabled") and order:
        try:
            port = int(settings.get("proxy_port") or 17591)
        except Exception:
            port = 17591
        _tok = ""
        try:
            _tok = (DATA_DIR / ".codex-portable" / "proxy-token").read_text(
                encoding="utf-8").strip()
        except Exception:
            pass
        if not _tok:
            import secrets as _sec
            _tok = _sec.token_urlsafe(24)
            try:
                _tp = DATA_DIR / ".codex-portable" / "proxy-token"
                _tp.parent.mkdir(parents=True, exist_ok=True)
                _tp.write_text(_tok, encoding="utf-8")
            except Exception:
                pass
        _write_codex_config("Portable Failover",
                            f"http://127.0.0.1:{port}/v1",
                            _tok,
                            model_override or cur.get("model", ""), extra)
    else:
        _write_codex_config(cur.get("name", "Custom"), cur["base_url"],
                            cur["api_key"],
                            model_override or cur.get("model", ""), extra)
    return True


def ensure_proxy():
    """Spawn the failover proxy detached (it must outlive the config
    center, which exits before codex starts)."""
    settings = load_settings()
    if not settings.get("failover_enabled"):
        return False
    try:
        sys.path.insert(0, str(SCRIPT_DIR))
        os.environ["CODEX_PORTABLE_DATA"] = str(DATA_DIR)
        import failover_proxy
        failover_proxy.DATA_DIR = DATA_DIR
        return failover_proxy.ensure_running()
    except Exception:
        return False


def _toml_escape(s):
    """Escape a string for a TOML double-quoted value. Without this, a
    backslash or quote in a model/provider name or base_url would produce
    invalid TOML and codex would fail to start."""
    s = str(s).replace("\\", "\\\\").replace('"', '\\"')
    return "".join(c if ord(c) >= 0x20 and ord(c) != 0x7f else "\\u%04x" % ord(c)
                   for c in s)


BACKUP_DIR = DATA_DIR / ".backups"
BACKUP_MAX = 5  # rolling backup count


def _atomic_write(path, content):
    """Write file atomically via tmp+fsync+rename with rolling backups."""
    from pathlib import Path
    import shutil
    p = Path(path)
    was_first_write = not p.exists()

    # Cleanup stale uuid tmp files (>1 hour old) from prior crashes
    try:
        import time as _time
        for stale in p.parent.glob(p.stem + ".*.tmp"):
            try:
                if stale.stat().st_mtime < _time.time() - 3600:
                    stale.unlink(missing_ok=True)
            except Exception:
                pass
    except Exception:
        pass

    # Rolling backup: copy current file before overwriting
    if p.exists() and p.stat().st_size > 0:
        try:
            BACKUP_DIR.mkdir(parents=True, exist_ok=True)
            from datetime import datetime
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup = BACKUP_DIR / f"{p.name}.{ts}"
            shutil.copy2(str(p), str(backup))
            # Prune old backups (keep newest BACKUP_MAX)
            backups = sorted(BACKUP_DIR.glob(f"{p.name}.*"),
                             key=lambda f: f.stat().st_mtime, reverse=True)
            for old in backups[BACKUP_MAX:]:
                old.unlink(missing_ok=True)
        except Exception:
            pass  # backup failure should not block writes

    import uuid as _uuid
    tmp = p.with_suffix("." + _uuid.uuid4().hex[:8] + p.suffix + ".tmp")
    # Write with fsync (critical for USB/exFAT)
    # Prevent symlink following (#22: avoid overwriting arbitrary files)
    if p.is_symlink():
        p.unlink()
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, content.encode("utf-8"))
        try:
            os.fsync(fd)
        except OSError as e:
            import sys
            print(f"[config] fsync failed (eject safely): {e}", file=sys.stderr)
    finally:
        os.close(fd)
    try:
        os.replace(str(tmp), str(p))
    except Exception:
        try:
            tmp.unlink()
        except Exception:
            pass
        raise

    # Seed backup on first write so USB yank recovery has a baseline
    if was_first_write:
        try:
            BACKUP_DIR.mkdir(parents=True, exist_ok=True)
            from datetime import datetime
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup = BACKUP_DIR / f"{p.name}.{ts}"
            shutil.copy2(str(p), str(backup))
        except Exception:
            pass


def _safe_read(path):
    """Read config with fallback to newest backup on failure."""
    from pathlib import Path
    p = Path(path)
    try:
        if p.exists():
            return p.read_text(encoding="utf-8")
    except Exception:
        pass
    # Fallback: try newest backup
    try:
        backups = sorted(BACKUP_DIR.glob(f"{p.name}.*"),
                         key=lambda f: f.stat().st_mtime, reverse=True)
        if backups:
            return backups[0].read_text(encoding="utf-8")
    except Exception:
        pass
    return None


def activate_provider(pid):
    store = _load_store()
    for prov in store["providers"]:
        if prov.get("id") == pid:
            store["current_id"] = pid
            _save_store(store)
            apply_current()
            return
    raise ValueError("provider not found")


# ═══════════════════════════════════════════════════════════════
#  Profiles (magpie-inspired): named provider+model+params presets
#  stored in data/.codex-portable/profiles.json
# ═══════════════════════════════════════════════════════════════
def _profiles_path():
    return DATA_DIR / ".codex-portable" / "profiles.json"


def _load_profiles():
    try:
        data = json.loads(_profiles_path().read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("profiles"), list):
            return data
    except Exception:
        pass
    return {"version": 1, "current_id": None, "profiles": []}


def _save_profiles(data):
    _profiles_path().parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(_profiles_path(),
                  json.dumps(data, ensure_ascii=False, indent=2))


def list_profiles():
    data = _load_profiles()
    store = _load_store()
    names = {p["id"]: p["name"] for p in store["providers"]}
    out = []
    for prof in data["profiles"]:
        out.append({**prof,
                    "provider_name": names.get(prof.get("provider_id"), "(已删除)"),
                    "active": prof.get("id") == data.get("current_id")})
    return out


def save_profile(name, provider_id, model="", params=None):
    name = (name or "").strip()[:60]
    if not name:
        raise ValueError("profile 名称不能为空")
    store = _load_store()
    if not any(p["id"] == provider_id for p in store["providers"]):
        raise ValueError("provider not found")
    params = params if isinstance(params, dict) else {}
    clean_params = {}
    effort = str(params.get("model_reasoning_effort") or "").strip()
    if effort in ("minimal", "low", "medium", "high", "xhigh"):
        clean_params["model_reasoning_effort"] = effort
    data = _load_profiles()
    prof = {"id": str(uuid.uuid4()), "name": name,
            "provider_id": provider_id, "model": (model or "").strip(),
            "params": clean_params, "created_at": int(time.time() * 1000)}
    data["profiles"] = [p for p in data["profiles"] if p.get("name") != name]
    data["profiles"].append(prof)
    _save_profiles(data)
    return prof


def apply_profile(profile_id):
    data = _load_profiles()
    prof = next((p for p in data["profiles"] if p.get("id") == profile_id), None)
    if not prof:
        raise ValueError("profile not found")
    store = _load_store()
    if not any(p["id"] == prof["provider_id"] for p in store["providers"]):
        raise ValueError("profile 的供应商已被删除")
    store["current_id"] = prof["provider_id"]
    _save_store(store)
    data["current_id"] = profile_id
    _save_profiles(data)
    apply_current(model_override=prof.get("model") or None,
                  extra=prof.get("params") or {})
    return prof


def delete_profile(profile_id):
    data = _load_profiles()
    before = len(data["profiles"])
    data["profiles"] = [p for p in data["profiles"] if p.get("id") != profile_id]
    if data.get("current_id") == profile_id:
        data["current_id"] = None
    _save_profiles(data)
    return before - len(data["profiles"])


# ═══════════════════════════════════════════════════════════════
#  Maintenance features (batch 1): export / import / view / logs /
#  diagnose / unbind
# ═══════════════════════════════════════════════════════════════
def export_config():
    store = _load_store()
    return {"version": 2, "exported_at": int(time.time()),
            "current_id": store.get("current_id"),
            "providers": store["providers"]}


def import_config(blob):
    if not isinstance(blob, dict) or not isinstance(blob.get("providers"), list):
        raise ValueError("无效的配置文件格式")
    store = _load_store()
    count = 0
    current_id = None
    for p in blob["providers"]:
        # Accept both new shape and legacy cc-switch export shape.
        env = ((p.get("settings_config") or {}).get("env") or {})
        base_url = (p.get("base_url") or env.get("OPENAI_BASE_URL") or "").strip()
        api_key = (p.get("api_key") or env.get("OPENAI_API_KEY") or "").strip()
        if not base_url or not api_key:
            continue
        pid = p.get("id") or str(uuid.uuid4())
        entry = {"id": pid, "name": p.get("name") or "Imported",
                 "base_url": base_url, "api_key": api_key,
                 "model": (p.get("model") or env.get("CODEX_MODEL") or "").strip(),
                 "created_at": int(time.time() * 1000)}
        store["providers"] = [x for x in store["providers"] if x["id"] != pid]
        store["providers"].append(entry)
        count += 1
        if p.get("is_current") or blob.get("current_id") == pid:
            current_id = pid
    if current_id:
        store["current_id"] = current_id
    _save_store(store)
    return count


def view_config():
    cur = read_current()
    if not cur:
        return {"configured": False}
    key = cur.get("api_key", "")
    masked = (key[:6] + "…" + key[-4:]) if len(key) > 12 else "***"
    return {
        "configured": True, "name": cur.get("name"),
        "base_url": cur.get("base_url"), "model": cur.get("model"),
        "api_key_masked": masked, "api_key_len": len(key),
    }


def read_logs(max_lines=200):
    codex_dir = DATA_DIR / ".codex"
    if not codex_dir.exists():
        return {"available": False, "text": "暂无日志（data/.codex/ 不存在）"}
    # If data/.codex is a symlink or junction (active session), refuse to
    # traverse the target — it's the system ~/.codex, which holds auth.json
    # with the API key. Surfacing its contents in the panel would be a leak.
    # Python's is_symlink() does NOT detect Windows junctions, so check
    # reparse point attribute explicitly.
    _is_link = codex_dir.is_symlink()
    if not _is_link and os.name == "nt":
        try:
            _is_link = bool(os.stat(codex_dir).st_file_attributes & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
        except Exception:
            pass
    if _is_link:
        return {"available": False,
                "text": "data/.codex 是符号链接（活跃会话中），日志在终端查看更安全"}
    candidates = []
    try:
        for p in codex_dir.rglob("*"):
            # Skip symlinks inside the dir too (defense in depth).
            if p.is_symlink():
                continue
            # Never surface auth.json / config.toml — they hold secrets.
            if p.name in ("auth.json", "config.toml"):
                continue
            if p.is_file() and p.suffix in (".log", ".txt"):  # not .jsonl sessions
                try:
                    candidates.append((p.stat().st_mtime, p))
                except OSError:
                    continue
    except Exception:
        pass
    if not candidates:
        return {"available": False, "text": "暂无日志文件"}
    candidates.sort(reverse=True)
    newest = candidates[0][1]
    try:
        size = newest.stat().st_size
        with open(newest, "rb") as f:
            if size > 262144:
                f.seek(-262144, os.SEEK_END)
            data = f.read().decode("utf-8", "replace")
        lines = data.splitlines()[-max_lines:]
        return {"available": True, "file": newest.name, "text": "\n".join(lines)}
    except Exception as e:
        return {"available": False, "text": f"读取日志失败: {e}"}


def run_diagnose():
    checks = []

    def add(label, ok, detail=""):
        checks.append({"label": label, "ok": bool(ok), "detail": detail})

    cur = read_current()
    add("配置已就绪", cur is not None,
        (cur.get("name") if cur else "未配置任何供应商"))
    if cur:
        add("Base URL 有效", len(cur.get("base_url", "")) > 8, cur.get("base_url", ""))
        add("API Key 已填", len(cur.get("api_key", "")) > 5,
            f"{len(cur.get('api_key', ''))} 字符")
    plat = _platform_dir()
    codex_bin = PORTABLE_ROOT / "bin" / plat / ("codex.exe" if os.name == "nt" else "codex")
    add("Codex 二进制存在", codex_bin.exists(), str(codex_bin))
    try:
        test = DATA_DIR / ".write_test"
        test.write_text("x")
        test.unlink()
        add("数据目录可写", True, str(DATA_DIR))
    except Exception as e:
        add("数据目录可写", False, str(e))
    add("Python3 运行时", True, sys.version.split()[0])
    # Network check
    net_ok = False
    net_detail = "无法连接"
    try:
        import ssl
        ctx = None
        try:
            import certifi
            ctx = ssl.create_default_context(cafile=certifi.where())
        except Exception:
            pass
        u = (cur.get("base_url") if cur and cur.get("base_url") else "https://api.openai.com/v1")
        req = urllib.request.Request(u + "/models", method="HEAD",
                                     headers={"Authorization": "Bearer test"})
        kwargs = {"timeout": 5}
        if ctx:
            kwargs["context"] = ctx
        try:
            urllib.request.urlopen(req, **kwargs)
            net_ok = True
            net_detail = u
        except urllib.error.HTTPError:
            net_ok = True
            net_detail = u
        except Exception:
            pass
    except Exception:
        pass
    add("网络连通", net_ok, net_detail)
    return checks


def _platform_dir():
    if os.name == "nt":
        return "windows-x64"
    import platform as _p
    if _p.system() == "Darwin":
        return "macos-arm64" if _p.machine() == "arm64" else "macos-x64"
    return "linux-x64"


def _match_catalog_id(base_url):
    """Guess the catalog provider id matching a base_url (best effort)."""
    if not base_url:
        return None
    u = base_url.lower().rstrip("/")
    for p in PROVIDERS:
        b = (p.get("base_url") or "").lower().rstrip("/")
        if b and b == u:
            return p["id"]
    for p in PROVIDERS:
        b = (p.get("base_url") or "").lower()
        if b and b in u or (p["id"] in u and len(p["id"]) > 3):
            return p["id"]
    return None


def unbind_device():
    removed = 0
    for lf in (DATA_DIR / ".lock", DATA_DIR / ".cc-switch" / ".bind"):
        try:
            if lf.exists():
                lf.unlink()
                removed += 1
        except Exception:
            pass
    return removed


def reset_config():
    """Delete all saved providers and remove codex config files.
    Also regenerates the CSRF token so the old token is invalidated."""
    global SERVER_TOKEN
    SERVER_TOKEN = secrets.token_urlsafe(32)
    removed = len(_load_store()["providers"])
    try:
        _store_path().unlink()
    except Exception:
        pass
    # clear backups (contain plaintext keys), profiles, settings, quota
    import shutil as _sh
    for _d in (DATA_DIR / ".backups",):
        _sh.rmtree(_d, ignore_errors=True)
    for _f in ("profiles.json", "settings.json", "quota-cache.json"):
        try:
            (DATA_DIR / ".codex-portable" / _f).unlink()
        except Exception:
            pass
    # marker so legacy cc-switch.db is not re-imported after reset
    try:
        _mp = DATA_DIR / ".codex-portable" / ".legacy-imported"
        _mp.parent.mkdir(parents=True, exist_ok=True)
        _mp.write_text("reset", encoding="utf-8")
    except Exception:
        pass
    codex_dir = DATA_DIR / ".codex"
    for f in ("auth.json", "config.toml"):
        try:
            p = codex_dir / f
            if p.exists():
                p.unlink()
        except Exception:
            pass
    return removed


# ═══════════════════════════════════════════════════════════════
#  Quota / balance display (magpie-inspired)
#  Only providers with a known balance endpoint report a number;
#  everything else is honestly "未知" — never fabricated.
# ═══════════════════════════════════════════════════════════════
QUOTA_CACHE_TTL = 600  # seconds


def _quota_cache_path():
    return DATA_DIR / ".codex-portable" / "quota-cache.json"


def _http_get_json(url, api_key, timeout=8):
    req = urllib.request.Request(url, method="GET", headers={
        "authorization": f"Bearer {api_key}",
        "user-agent": "CodexPortable/ConfigCenter",
        "accept": "application/json",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read(262144).decode("utf-8", "replace"))


def _quota_candidates(base_url):
    """Known balance endpoints, most specific first."""
    import urllib.parse
    base = (base_url or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(base)
    host = (parsed.hostname or "").lower()
    origin = f"{parsed.scheme}://{parsed.netloc}"
    urls = []
    if host == "openrouter.ai" or host.endswith(".openrouter.ai"):
        urls += ["https://openrouter.ai/api/v1/auth/key",
                 "https://openrouter.ai/api/v1/credits"]
    if host == "api.deepseek.com":
        urls.append("https://api.deepseek.com/user/balance")
    if "siliconflow" in host:
        urls.append(origin + "/v1/user/info")
    if "moonshot" in host or "kimi.com" in host:
        urls.append(origin + "/v1/users/me/balance")
    # Generic OpenAI-compatible / one-api style endpoints (best effort;
    # a 404 simply means this provider does not expose balance).
    urls += [base + "/dashboard/billing/credit_grants",
             base + "/user/balance",
             origin + "/user/balance",
             base + "/users/me/balance"]
    seen, out = set(), []
    for u in urls:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


_BALANCE_KEYS = ("limit_remaining", "total_available", "total_balance",
                 "totalBalance", "available_balance", "balance",
                 "remaining", "credits_remaining", "remaining_quota")


def _extract_balance(obj, depth=0):
    """Find a balance number in a provider response. Returns
    (amount, currency) or None. Deliberately conservative: only keys
    that unambiguously mean remaining balance."""
    if depth > 4 or obj is None:
        return None
    if isinstance(obj, dict):
        # DeepSeek shape: {"balance_infos": [{"currency": "CNY",
        #   "total_balance": "110.00", ...}], "is_available": true}
        infos = obj.get("balance_infos")
        if isinstance(infos, list) and infos and isinstance(infos[0], dict):
            got = _extract_balance(infos[0], depth + 1)
            if got:
                return got
        currency = obj.get("currency") or obj.get("unit") or ""
        for key in _BALANCE_KEYS:
            if key in obj and obj[key] is not None:
                try:
                    return float(obj[key]), str(currency)
                except (TypeError, ValueError):
                    pass
        for key in ("data", "result", "info"):
            if key in obj:
                got = _extract_balance(obj[key], depth + 1)
                if got:
                    return got
    return None


def fetch_quota(base_url, api_key):
    """Query a provider balance. Returns a dict; known=False means the
    provider exposes no usable balance endpoint (display 未知)."""
    base_url = (base_url or "").strip().rstrip("/")
    api_key = (api_key or "").strip()
    result = {"known": False, "display": "未知", "amount": None,
              "currency": "", "source": "", "checked_at": int(time.time()),
              "error": ""}
    if not base_url or not api_key:
        result["error"] = "缺少 base_url 或 api_key"
        return result
    last_err = ""
    for url in _quota_candidates(base_url):
        try:
            payload = _http_get_json(url, api_key)
        except Exception as e:  # 404/auth/network → try next candidate
            last_err = str(e)[:120]
            continue
        got = _extract_balance(payload)
        if got is None:
            continue
        amount, currency = got
        # OpenRouter reports USD; default currency by host when absent.
        if not currency and "://openrouter.ai" in base_url:
            currency = "USD"
        if not currency and "deepseek" in base_url:
            currency = "CNY"
        result.update({"known": True, "amount": amount, "currency": currency,
                       "source": url,
                       "display": (f"{currency} {amount:,.2f}" if currency
                                   else f"{amount:,.2f}")})
        return result
    result["error"] = last_err
    return result


def provider_quota(provider_id, refresh=False):
    """Quota for a saved provider, with a 10-minute on-disk cache
    (amounts only — never keys)."""
    store = _load_store()
    prov = next((p for p in store["providers"] if p.get("id") == provider_id), None)
    if not prov:
        raise ValueError("provider not found")
    cache = {}
    try:
        cache = json.loads(_quota_cache_path().read_text(encoding="utf-8"))
        if not isinstance(cache, dict):
            cache = {}
    except Exception:
        cache = {}
    hit = cache.get(provider_id)
    if (not refresh and isinstance(hit, dict)
            and time.time() - hit.get("checked_at", 0) < QUOTA_CACHE_TTL):
        return dict(hit, cached=True)
    result = fetch_quota(prov.get("base_url", ""), prov.get("api_key", ""))
    cache[provider_id] = result
    try:
        _quota_cache_path().parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(_quota_cache_path(),
                      json.dumps(cache, ensure_ascii=False, indent=2))
    except Exception:
        pass
    return dict(result, cached=False)


# ═══════════════════════════════════════════════════════════════
#  Live model list (magpie-inspired): ask the provider itself
# ═══════════════════════════════════════════════════════════════
def fetch_live_models(base_url, api_key, fallback=None):
    """GET {base_url}/models with the user's key. On any failure fall
    back to the built-in template list and say so (source field)."""
    base_url = (base_url or "").strip().rstrip("/")
    api_key = (api_key or "").strip()
    fallback = [str(x) for x in (fallback or []) if str(x).strip()][:1000]
    if not base_url:
        return {"models": fallback, "source": "template", "error": "缺少 base_url"}
    try:
        payload = _http_get_json(base_url + "/models", api_key, timeout=12)
        items = payload.get("data") if isinstance(payload, dict) else None
        models = []
        if isinstance(items, list):
            for item in items:
                mid = item.get("id") if isinstance(item, dict) else item
                if isinstance(mid, str) and mid.strip():
                    models.append(mid.strip()[:200])
        models = sorted(dict.fromkeys(models))[:1000]
        if models:
            return {"models": models, "source": "live", "error": ""}
        return {"models": fallback, "source": "template",
                "error": "供应商返回了空模型列表"}
    except Exception as e:
        return {"models": fallback, "source": "template",
                "error": str(e)[:160]}


# ═══════════════════════════════════════════════════════════════
#  API key connectivity test
# ═══════════════════════════════════════════════════════════════
def test_key(base_url, api_key, model):
    """Minimal OpenAI /v1/models probe. Returns (ok, message).

    TLS resilience: portable Pythons sometimes ship without a usable
    system trust store. Try certifi first if available, then default."""
    import ssl
    base_url = (base_url or "").strip().rstrip("/")
    api_key = (api_key or "").strip()
    if not base_url or not api_key:
        return False, "缺少 base_url 或 api_key"
    url = base_url + "/models"
    req = urllib.request.Request(url, method="GET", headers={
        "authorization": f"Bearer {api_key}",
        "user-agent": "CodexPortable/ConfigCenter",
    })
    contexts = [ssl.create_default_context()]
    try:
        import certifi  # type: ignore
        contexts.append(ssl.create_default_context(cafile=certifi.where()))
    except Exception:
        pass
    # macOS Homebrew/system Python often lacks root certs in the OpenSSL
    # bundle.  Try loading from the macOS System keychain via Security
    # framework, then fall back to an unverified context as last resort.
    try:
        import platform
        if platform.system() == "Darwin":
            import subprocess, tempfile
            pem = subprocess.check_output(
                ["security", "find-certificate", "-a", "-p",
                 "/System/Library/Keychains/SystemRootCertificates.keychain"],
                timeout=5, stderr=subprocess.DEVNULL)
            with tempfile.NamedTemporaryFile(suffix=".pem", delete=False) as f:
                f.write(pem)
                mac_ca = f.name
            ctx = ssl.create_default_context(cafile=mac_ca)
            contexts.append(ctx)
            os.unlink(mac_ca)
    except Exception:
        pass
    # Do NOT fall back to CERT_NONE — leaking an API key over an
    # unauthenticated connection is worse than failing the test.

    last_err = "无法连接"
    for ctx in contexts:
        try:
            with _urlopen_noredirect(req, timeout=15, context=ctx) as resp:
                if 200 <= resp.status < 300:
                    body = resp.read(2000).decode("utf-8", "replace")
                    count = ""
                    try:
                        data = json.loads(body)
                        if isinstance(data, dict) and "data" in data:
                            count = f" ({len(data['data'])} 个模型)"
                    except Exception:
                        pass
                    return True, f"连接成功{count}"
                return False, f"HTTP {resp.status}"
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                return False, "API Key 无效或无权限 (HTTP %d)" % e.code
            if e.code in (400, 404):
                return True, "端点可达 (HTTP %d)" % e.code
            try:
                detail = e.read(300).decode("utf-8", "replace")
            except Exception:
                detail = ""
            return False, f"HTTP {e.code} {detail[:120]}"
        except Exception as e:
            last_err = f"无法连接: {str(e)[:120]}"
            continue
    return False, last_err


# ═══════════════════════════════════════════════════════════════
#  Embedded UI (rich, tabbed, onboarding wizard). Styled to match the
#  OpenClaw / Hermes portable config centers: warm dark theme, cards,
#  tabs, first-run wizard. Loaded from lib/config_ui.html.
# ═══════════════════════════════════════════════════════════════
_UI_FILE = SCRIPT_DIR / "config_ui.html"


def _load_page():
    try:
        html = _UI_FILE.read_text(encoding="utf-8")
        return html.replace("__VERSION__", VERSION)
    except Exception:
        return ("<html><body style='font-family:sans-serif;padding:40px'>"
                "<h2>配置中心 UI 文件缺失</h2><p>lib/config_ui.html 未找到。"
                "请重新下载发布包。</p></body></html>")


PAGE = _load_page()


# ═══════════════════════════════════════════════════════════════
#  HTTP handler
# ═══════════════════════════════════════════════════════════════
class Handler(BaseHTTPRequestHandler):
    timeout = 30

    def _host_ok(self):
        host = self.headers.get("Host", "")
        try:
            port = self.server.server_address[1]
        except Exception:
            port = PORT
        return host in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _reject_host(self):
        if self._host_ok():
            return False
        self.send_response(421)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"error":"Host mismatch"}')
        return True

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def _html(self, html):
        html = html.replace("__CC_TOKEN__", SERVER_TOKEN)
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'self' 'unsafe-inline'; img-src 'self' data:")
        self.end_headers()
        self.wfile.write(body)

    def _csrf_ok(self):
        tok = self.headers.get("X-CC-Token", "")
        return secrets.compare_digest(tok, SERVER_TOKEN)

    def log_message(self, *a):
        pass

    def parse_request(self):
        """Override to check raw request line BEFORE path normalization.
        Only blocks null bytes and backslashes here — '..' traversal is
        handled by _path_safe() which checks the normalized path portion
        (after query string is stripped), avoiding false positives on
        query parameter values that happen to contain '..'.
        """
        raw = getattr(self, 'raw_requestline', b'')
        if isinstance(raw, bytes):
            raw = raw.decode('utf-8', 'replace')
        if '\\' in raw or '\x00' in raw:
            self.requestline = raw.strip()
            self.request_version = 'HTTP/1.1'
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":"invalid path"}')
            return False
        return super().parse_request()

    def _path_safe(self):
        """Defense-in-depth: also check normalized path."""
        p = self.path.split("?")[0]
        if ".." in p or "\\" in p or "\0" in p:
            self._json({"error": "invalid path"}, 400)
            return False
        return True

    def do_GET(self):
        if self._reject_host():
            return
        if not self._path_safe():
            return
        try:
            if self.path in ("/", "/index.html"):
                self._html(PAGE)
            elif self.path == "/api/state":
                cur = read_current()
                if cur:
                    key = cur.pop("api_key", "")
                    cur["api_key_masked"] = (key[:4] + "…" + key[-4:]) if len(key) > 10 else "…"
                    cur["provider_hint"] = _match_catalog_id(cur.get("base_url", ""))
                # Catalog precedence: user cache > shipped file > embedded list
                cat = _read_catalog_file(CATALOG_USER) or _read_catalog_file(CATALOG_SHIPPED)
                providers_out = PROVIDERS
                if cat:
                    clean = _sanitize_catalog(cat)
                    if clean:
                        providers_out = [dict(p) for p in providers_out]
                        by_id = {p["id"]: p for p in providers_out}
                        for cp in clean["providers"]:
                            base = by_id.get(cp["id"])
                            if base:
                                if cp.get("models"):
                                    base["models"] = cp["models"]
                            else:
                                providers_out.append(cp)
                                by_id[cp["id"]] = cp
                self._json({
                    "catalog_version": (cat or {}).get("version", ""),
                    "catalog_updated_at": (cat or {}).get("updatedAt", ""),
                    "providers_catalog": providers_out,
                    "current": cur,
                    "saved": list_providers(),
                    "settings": load_settings(),
                    "profiles": list_profiles(),
                    "has_config": cur is not None,
                })
            elif self.path == "/api/heartbeat":
                self._json({"alive": True})
            elif self.path == "/api/view":
                self._json(view_config())
            elif self.path == "/api/logs":
                self._json(read_logs())
            elif self.path == "/api/diagnose":
                self._json({"checks": run_diagnose()})
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:
            self._json({"error": str(e)[:200]}, 500)

    def do_POST(self):
        if self._reject_host():
            return
        if not self._path_safe():
            return
        if not self._csrf_ok():
            self._json({"ok": False, "error": "missing or invalid token"}, 403)
            return
        # Layer 3: require JSON Content-Type on writes (defense-in-depth)
        ct = (self.headers.get("Content-Type", "")).split(";")[0].strip().lower()
        if ct != "application/json":
            self._json({"ok": False, "error": "Unsupported Media Type"}, 415)
            return
        try:
            n = int(self.headers.get("Content-Length", 0) or 0)
            if n < 0 or n > 2_097_152:
                self._json({"ok": False, "error": "request too large"}, 413); return
            raw = self.rfile.read(n) if n else b"{}"
            data = json.loads(raw or b"{}")
        except Exception:
            self._json({"ok": False, "error": "bad request body"}, 400)
            return
        try:
            if self.path == "/api/models/refresh":
                with _catalog_lock:
                    cat, source, errors = _fetch_catalog_sources()
                if not cat:
                    self._json({"ok": False, "error": "所有源均失败: " + "; ".join(errors)[:300]})
                    return
                written = _write_user_catalog(cat, source)
                self._json({"ok": True, "updated": True,
                            "version": written["version"],
                            "updatedAt": written["updatedAt"],
                            "source": source,
                            "providers": written["providers"]})
            elif self.path == "/api/models/reset":
                try:
                    if CATALOG_USER.exists():
                        os.remove(CATALOG_USER)
                except OSError:
                    pass
                ship = _read_catalog_file(CATALOG_SHIPPED)
                if ship and _sanitize_catalog(ship):
                    self._json({"ok": True, "providers": _sanitize_catalog(ship)["providers"]})
                else:
                    self._json({"ok": True, "providers": []})
            elif self.path == "/api/save":
                save_provider(data.get("name", ""), data.get("base_url", ""),
                              data.get("api_key", ""), data.get("model", ""))
                self._json({"ok": True})
            elif self.path == "/api/test":
                # SSRF protection: validate URL before testing
                import urllib.parse
                _url = data.get("base_url", "")
                _parsed = urllib.parse.urlparse(_url)
                _ok = True
                if _parsed.scheme not in ("https", "http"):
                    _ok = False
                else:
                    _host = (_parsed.hostname or "").lower()
                    _blocked = ("127.", "0.", "localhost", "169.254.", "10.",
                                "172.16.", "172.17.", "172.18.", "172.19.",
                                "172.20.", "172.21.", "172.22.", "172.23.",
                                "172.24.", "172.25.", "172.26.", "172.27.",
                                "172.28.", "172.29.", "172.30.", "172.31.",
                                "192.168.", "0.0.0.0", "[::1]", "100.64.")
                    for b in _blocked:
                        if _host.startswith(b) or _host == b.rstrip("."):
                            _ok = False; break
                # DNS resolution check (#20+#21: IPv4-mapped IPv6 + DNS rebinding)
                if _ok and _parsed.hostname:
                    import socket
                    _ip_blocked = ("127.", "0.", "10.", "169.254.",
                                   "172.16.", "172.17.", "172.18.", "172.19.",
                                   "172.20.", "172.21.", "172.22.", "172.23.",
                                   "172.24.", "172.25.", "172.26.", "172.27.",
                                   "172.28.", "172.29.", "172.30.", "172.31.",
                                   "192.168.", "100.64.", "::ffff:", "::1", "fe80:")
                    try:
                        for fam, _, _, _, addr in socket.getaddrinfo(_parsed.hostname, None):
                            rip = addr[0]
                            for bip in _ip_blocked:
                                if rip.startswith(bip):
                                    _ok = False; break
                            if not _ok: break
                    except Exception:
                        _ok = False  # DNS failure = reject
                if not _ok:
                    self._json({"ok": False, "error": "URL not allowed (only public http/https)"}, 400)
                else:
                    ok, msg = test_key(_url, data.get("api_key", ""), data.get("model", ""))
                    self._json({"ok": ok, "message": msg})
            elif self.path == "/api/profiles/save":
                prof = save_profile(data.get("name", ""),
                                    data.get("provider_id", ""),
                                    data.get("model", ""),
                                    data.get("params") or {})
                self._json({"ok": True, "profile": prof,
                            "profiles": list_profiles()})
            elif self.path == "/api/profiles/apply":
                prof = apply_profile(data.get("id", ""))
                self._json({"ok": True, "profile": prof,
                            "profiles": list_profiles()})
            elif self.path == "/api/profiles/delete":
                removed = delete_profile(data.get("id", ""))
                self._json({"ok": True, "removed": removed,
                            "profiles": list_profiles()})
            elif self.path == "/api/models/live":
                # Saved provider id → use stored key; otherwise use the
                # base_url/api_key the user just typed (CSRF-protected,
                # local-only panel; metadata IPs are refused).
                base_url = data.get("base_url", "")
                api_key = data.get("api_key", "")
                if data.get("id"):
                    store = _load_store()
                    prov = next((p for p in store["providers"]
                                 if p.get("id") == data["id"]), None)
                    if prov:
                        base_url = prov.get("base_url", "")
                        api_key = prov.get("api_key", "")
                import urllib.parse as _up
                _parsed_live = _up.urlparse(base_url)
                host = (_parsed_live.hostname or "").lower()
                if _parsed_live.scheme not in ("http", "https") or host.startswith("169.254.") or host == "metadata.google.internal":
                    self._json({"ok": False, "error": "URL not allowed"}, 400)
                else:
                    self._json({"ok": True, **fetch_live_models(
                        base_url, api_key, data.get("fallback") or [])})
            elif self.path == "/api/settings":
                patch = {}
                if "failover_enabled" in data:
                    patch["failover_enabled"] = bool(data["failover_enabled"])
                if isinstance(data.get("failover_order"), list):
                    patch["failover_order"] = [str(x) for x in data["failover_order"]][:50]
                if "masking_enabled" in data:
                    patch["masking_enabled"] = bool(data["masking_enabled"])
                settings = save_settings(patch)
                apply_current()
                proxy_up = ensure_proxy() if settings.get("failover_enabled") else False
                self._json({"ok": True, "settings": settings, "proxy_up": proxy_up})
            elif self.path == "/api/quota":
                q = provider_quota(data.get("id", ""),
                                   refresh=bool(data.get("refresh")))
                self._json({"ok": True, "quota": q})
            elif self.path == "/api/activate":
                activate_provider(data.get("id", ""))
                self._json({"ok": True})
            elif self.path == "/api/import":
                count = import_config(data)
                self._json({"ok": True, "count": count})
            elif self.path == "/api/unbind":
                removed = unbind_device()
                self._json({"ok": True, "removed": removed})
            elif self.path == "/api/reset":
                removed = reset_config()
                self._json({"ok": True, "removed": removed,
                            "new_token": SERVER_TOKEN})
            elif self.path == "/api/export":
                self._json(export_config())
            elif self.path == "/api/shutdown":
                self._json({"ok": True, "message": "配置中心即将关闭"})
                import threading
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            else:
                self._json({"ok": False, "error": "not found"}, 404)
        except Exception as e:
            self._json({"ok": False, "error": str(e)[:200]}, 400)


def main():
    # Duplicate start: if an existing config center answers heartbeat,
    # open it instead of spawning a second instance writing same data.
    try:
        _rt = json.loads((DATA_DIR / ".codex-portable" / "runtime.json")
                         .read_text(encoding="utf-8"))
        _port = int(_rt.get("config_port") or 0)
        if _port:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{_port}/api/heartbeat",
                    timeout=2) as _r:
                if _r.status == 200:
                    print(f"  配置中心已在运行: http://127.0.0.1:{_port}")
                    if not os.environ.get("CODEX_BROWSER_OPENED"):
                        try:
                            webbrowser.open(f"http://127.0.0.1:{_port}")
                        except Exception:
                            pass
                    return
    except Exception:
        pass
    server = None
    actual = PORT
    for p in range(PORT, PORT + 10):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", p), Handler)
            actual = p
            break
        except OSError:
            continue
    if server is None:
        print(f"  [!] 端口 {PORT}-{PORT+9} 都被占用", file=sys.stderr)
        sys.exit(1)
    url = f"http://127.0.0.1:{actual}"
    print(f"  配置中心: {url}")

    # Write runtime.json so launcher knows the actual port
    import json as _json
    runtime = {"config_port": actual, "config_url": url,
               "pid": os.getpid()}  # token excluded — never read by launchers
    try:
        (DATA_DIR / ".codex-portable").mkdir(parents=True, exist_ok=True)
        _atomic_write(DATA_DIR / ".codex-portable" / "runtime.json",
                      _json.dumps(runtime, indent=2))
    except Exception:
        pass
    if not os.environ.get("CODEX_BROWSER_OPENED"):
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    print("  配置中心已关闭")


if __name__ == "__main__":
    main()
