## Bot-hosting 自动续期（安全加固版）

基于 GitHub Actions 的定时续期脚本。相对原版 `eooce/Auto-Renew-Bothosting`：
**移除了外部域名远程脚本执行与运行记录自动删除**，代理脚本已本地化并固定版本，
新增出站域名白名单预检和离线自检工具。详见 [SECURITY.md](SECURITY.md)。

⚠️ 有 CF 盾，机房节点可能过不了，建议使用较干净的节点。

### Secrets 配置

| Secret | 必填 | 说明 |
|---|---|---|
| EMAIL | ✅ | 登录邮箱 |
| PASSWORD | ✅ | 控制台右上角头像处设置的密码 |
| NODE_LINK | ❌ | 代理链接（vless/vmess/trojan/hysteria2/tuic/anytls/socks5） |
| TG_BOT_TOKEN | ❌ | Telegram Bot Token |
| TG_CHAT_ID | ❌ | Telegram Chat ID（需与 token 同时填写） |

### 部署

1. Fork 本仓库，在 Actions 菜单启用工作流。
2. Settings → Secrets and variables → Actions 添加上表 Secret。
3. Actions 菜单手动试运行；按服务到期时间调整 `renew.yml` 中的 cron。

### 自检

```bash
python3 verify.py     # 离线扫描危险模式与未知域名
```

`app.py` 每次运行还会执行域名白名单预检，失败即终止。

### 免责声明

仅供学习使用，请遵守部署地及用户所在地法律法规。作者不对使用者行为负责。
