# Codex Portable

把 [OpenAI Codex CLI](https://github.com/openai/codex)（终端编程 AI Agent）打包成便携版。插上 U 盘即可在任意电脑上运行，无需安装任何依赖。

Pack [OpenAI Codex CLI](https://github.com/openai/codex) into a portable edition. Plug in a USB drive and run on any computer with zero dependencies.

---

## 特性

- **零安装** — 不需要 Node.js、Rust 或任何运行时（Codex CLI 是 Rust 编译的单二进制）
- **零痕迹** — 不读写宿主 `~/.codex` 等系统目录，拔走 U 盘后电脑上不留任何数据
- **跨平台** — macOS (Apple Silicon + Intel) / Linux x64 / Windows x64
- **网页配置中心** — 本地网页（127.0.0.1:17590）配置第三方 OpenAI 兼容 API（中转站、one-api、Azure、DeepSeek 等）
- **设备绑定** — 防复制保护，便携包只能在原始 U 盘上运行
- **数据随身** — 对话历史、配置全部存在便携包内
- **`CODEX_HOME` 隔离** — 启动时显式指向便携目录，与系统 `~/.codex` 隔离
- **额度显示** — 配置中心供应商卡片显示剩余额度（查不到标未知）
- **故障自动切换** — 本地代理按优先级队列转发，429/401/5xx 自动切下一家
- **动态模型列表** — 填 Key 后实时拉取供应商模型
- **Profiles** — 命名预设一键切换供应商+模型
- **密钥脱敏（实验）** — 请求发出前打码疑似密钥，回复还原

---

## 快速开始

### 使用发布包（推荐）

从 [Releases](https://github.com/yuluyangguang1/codex-portable/releases) 下载 zip，解压到 U 盘或任意目录。

| 平台 | 启动方式 |
|------|----------|
| macOS | 双击 `CodexPortable.command` |
| Windows | 双击 `CodexPortable.bat` |
| Linux | 运行 `./CodexPortable.sh` |

启动后网页配置中心自动打开 → 选供应商、填 Key、保存 → 点击「启动 Codex CLI」。

### macOS 首次运行

macOS 可能提示"无法验证开发者"。解决方法：

1. 右键点击 `CodexPortable.command` → 选择"打开" → 弹窗中点"打开"
2. 或终端执行：`xattr -cr /path/to/codex-portable`

---

## 目录结构

```
codex-portable/
  CodexPortable.command    macOS 启动器
  CodexPortable.bat        Windows 启动器
  CodexPortable.sh         Linux 启动器
  bin/                     各平台二进制（CI 构建时下载）
    macos-arm64/codex
    macos-x64/codex
    linux-x64/codex
    windows-x64/codex.exe
  data/                    用户数据（gitignore）
    .codex-portable/       配置中心供应商库（providers.json）
    .codex/                Codex CLI 配置和历史（auth.json + config.toml）
    .lock                  设备绑定锁
  lib/
    config_server.py       网页配置中心（127.0.0.1:17590）
    config_ui.html         配置中心页面
    adapters/              协议适配
    binding.sh             设备绑定（macOS/Linux）
    binding.ps1            设备绑定（Windows）
    check-config.ps1       配置检查（Windows）
  models-catalog.json      供应商/模型目录
  installers/              各平台安装器外壳
  docs/                    设计文档
  .github/workflows/
    build.yml              CI 构建 + 发布
```

---

## API 配置

Codex CLI 通过便携包内 `data/.codex/auth.json` + `data/.codex/config.toml` 管理配置（启动器以 `CODEX_HOME` 指向该目录），网页配置中心自动写入这两个文件，不碰宿主系统目录。

### 通过网页配置中心（推荐）

启动后配置中心在浏览器打开（http://127.0.0.1:17590）：

- **OpenAI 官方** — 直接填 API Key
- **第三方中转站** — 填 base_url + API Key
- **DeepSeek / Kimi / GLM** — 选择对应模板
- **Azure OpenAI** — 填 endpoint + key + deployment 名

保存后自动生成 `data/.codex/auth.json` 和 `data/.codex/config.toml`，供应商库存在 `data/.codex-portable/providers.json`。旧版本 `data/.cc-switch/cc-switch.db` 里的供应商会在首次运行时只读导入，之后不再使用。

### 配置中心进阶功能

在「供应商」页：

- **额度显示** — 已保存供应商卡片显示剩余额度（调供应商余额接口，缓存 10 分钟，可手动刷新；供应商不提供余额接口时显示「未知」，不编造数字）。
- **故障自动切换** — 开启后 Codex 走本地代理（127.0.0.1:17591，`lib/failover_proxy.py`，零依赖）：按设定顺序调用供应商，遇限流/额度不足/5xx 自动切下一个并换成该供应商的模型名，流式透传。真实 Key 只在 `providers.json`，`auth.json` 里是占位符；关闭即恢复直连。
- **密钥脱敏（实验，默认关）** — 代理在请求发出前把疑似 API Key/密码/邮箱打码、回复还原；开启后响应整段返回（不流式）。
- **Profiles** — 「供应商 + 模型 + 推理强度」存成命名预设（如省钱/主力）一键切换，存 `data/.codex-portable/profiles.json`。

在「模型」页可**从供应商实时拉取模型列表**（`/v1/models`），拉不到回退内置模板并标注来源。写 `config.toml` 时保留你手写的注释、顺序和无关段落，写前备份、原子替换。

### 手动配置

也可以直接编辑：

`data/.codex/auth.json`：
```json
{
  "OPENAI_API_KEY": "sk-..."
}
```

`data/.codex/config.toml`：
```toml
model_provider = "custom"
model = "gpt-5.6-sol"
model_reasoning_effort = "high"

[model_providers.custom]
name = "Custom Provider"
base_url = "https://your-provider/v1"
wire_api = "responses"
env_key = "OPENAI_API_KEY"
```

---

## 设备绑定

首次成功运行后自动绑定到当前 U 盘。复制到其他设备将无法运行。

解绑（原始所有者）：
```bash
# macOS
./CodexPortable.command --unlock

# Linux
./CodexPortable.sh --unlock

# Windows
CodexPortable.bat --unlock
```

---

## 构建

CI 自动从 [openai/codex releases](https://github.com/openai/codex/releases) 下载预编译二进制。

手动触发构建：
```
GitHub → Actions → Build Codex Portable → Run workflow
```

打 tag 自动发布：
```bash
git tag v0.1.0
git push --tags
```

本地构建：
```bash
bash setup.sh             # 当前平台
bash setup.sh --all       # 所有平台（U 盘版）
```

会自动下载 codex 二进制到对应的 `bin/` 目录。

---

## 上游项目

- **Codex CLI**：[openai/codex](https://github.com/openai/codex) — Rust 编写的终端编程 Agent，MIT 协议
- **姊妹项目**：[claude-portable](https://github.com/yuluyangguang1/claude-portable) · [openclaw-portable](https://github.com/yuluyangguang1/openclaw-portable) · [hermes-portable](https://github.com/yuluyangguang1/hermes-portable)

Portable 版本的工作：
- 打包 Rust 编译的 codex 二进制（每个平台独立）
- 自研网页配置中心自动写入 `auth.json` + `config.toml`
- 适配 U 盘便携场景（`CODEX_HOME` 重定向、数据隔离，不碰宿主目录）
- 设备绑定防复制

---

## License

MIT
