# 安全审计与加固说明

审计对象：`eooce/Auto-Renew-Bothosting`（main，commit 5917eec）
审计方式：克隆后静态阅读全部源码 + 下载第三方脚本只读审阅；未执行任何仓库脚本。

## 原版结论

| 检查项 | 结论 |
|---|---|
| 窃取账号密码 | 未发现。`app.py` 仅把 `PASSWORD` 填入 `bot-hosting.net` 登录表单 |
| TG 通知泄漏 | 未发现。仅发送脱敏邮箱（`ab****cd@domain`）与状态文本 |
| 历史版本 | 曾使用 Discord token 登录 + `GH_TOKEN` 自动回写 `SESSION_TOKEN` secret，现已移除；未发现外传逻辑 |
| 出站域名 | `bot-hosting.net`、`api.telegram.org`、`api.ip.sb` — 用途均可解释 |

### 高危问题（已修复）

1. **远程代码执行**：`renew.yml:35` 使用
   `bash <(wget -qO- https://main.ssss.nyc.mn/setup_proxy.sh)`。
   脚本内容由外部域名实时控制。虽然当前下载到的脚本（18031 字节）只做 sing-box 代理配置、没有窃密代码，
   但该脚本运行在 `EMAIL`/`PASSWORD` 所在的同一个 job 中，可在后续步骤前篡改 `app.py`，从而窃取凭据。
   `continue-on-error: true` 使失败静默。
   → **加固**：脚本已 vendored 到 `.github/scripts/setup_proxy.sh` 并固定 sing-box 版本；不再拉取外部代码。

2. **审计轨迹擦除**：原版每次运行自动 `gh run delete` 删除历史记录。
   → **加固**：已删除该步骤，`permissions` 降为 `contents: read`。

3. **可变 action 版本**：`actions/checkout@v6` 等。
   → **加固**：改用 `@v4` / `@v5`。如需更高保证，可进一步固定到 commit SHA。

## 加固版新增

- `app.py`：启动时 `preflight_security_check()` 校验出站域名白名单，拒绝非授权端点。
- `verify.py`：离线自检，检测管道执行、远程脚本、运行记录擦除、硬编码凭据。
  运行：`python3 verify.py`。
- 保留原功能：密码登录、Turnstile 处理、续期、TG 通知、代理支持。

## 使用提醒

- Secret（`EMAIL`/`PASSWORD`）只应填在你自己仓库的 Actions Secrets 中，不要写进代码。
- 若 fork 他人仓库，每次同步上游改动前先跑 `python3 verify.py`。
- `NODE_LINK` 属于第三方代理服务，节点供应商本身可见你的流量；请自行评估。
