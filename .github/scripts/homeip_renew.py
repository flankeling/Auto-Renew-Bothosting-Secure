#!/usr/bin/env python3
"""Windows 家宽隧道续期编排（替代 homeip_renew.sh）。

学自未加固版的设计，逐项落点：
1. 名单并发测活：fetch_nodes + probe_all（12 线程、5 秒超时），只留连通，
   TCP 优先、纯净度降序（sort_key）。
2. 逐台建隧道先验出口：try_node 里 start_tunnel 后 exit_ip() 与基线对比，
   真变化才 run_app；子进程 env 置 NODE_FAILOVER=1。
3. 失败换台：FAIL_PATTERNS 命中（disconnect/未到达账单页/Turnstile/登录失败等）
   或隧道/出口验证失败，换下一台，最多 MAX_TRIES=3 台。
4. 真成功判定：judge() 看 app.py 日志的续期成功/到期日变化/冷却倒计时，
   不看退出码绿色；无证据不算成功，失败路径绝不假成功（最终 exit 1）。
5. 日志 IP 打码 mask_ip/mask_text；兜底通知 notify()，TG 未配跳过不报错。
清理：每台结束 kill_openvpn() 杀进程恢复网络。不删运行记录。
"""
import os, re, shutil, socket, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import requests, yaml

HOMEIP_URL = os.environ.get("HOMEIP_URL", "https://cleanip.15yu.kdns.fr/homeip.yaml")
OVPN_URL = os.environ.get("OVPN_URL", "https://cleanip.15yu.kdns.fr/homeip.ovpn?proto=tcp&p=80")
OVPN_USER = os.environ.get("OVPN_USER", "vpn")
OVPN_PASS = os.environ.get("OVPN_PASS", "vpn")
MAX_TRIES = 3          # 最多试 3 台（用户确认）
PROBE_WORKERS = 12     # 并发测活线程数
PROBE_TIMEOUT = 5      # 单节点 TCP 超时秒
# 官方 Windows 安装包（MSI，静默参数 /qn；旧 NSIS .exe 的 /S 已随 2.7 停发）
OPENVPN_MSI_URL = "https://build.openvpn.net/downloads/releases/OpenVPN-2.7.7-I001-amd64.msi"
OPENVPN_CANDIDATES = [
    r"C:\Program Files\OpenVPN\bin\openvpn.exe",
    r"C:\Program Files (x86)\OpenVPN\bin\openvpn.exe",
]
FAIL_PATTERNS = [
    "error=disconnect", "未到达账单页", "Turnstile 验证未通过",
    "登录失败", "登录超时", "未进入账单", "账单页加载失败",
    "error=login", "AUTH_FAILED", "Turnstile 验证最终未通过", "自动续期被站点拒绝",
]
COOLDOWN_PATTERNS = ["冷却", "倒计时", "尚未到期", "未到续期", "还不能续期", "无需续期"]
IP_RE = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.\d{1,3}\.\d{1,3}\b")


def log(msg):
    print(msg, flush=True)


def mask_ip(ip):
    m = IP_RE.search(ip or "")
    return f"{m.group(1)}.{m.group(2)}.x.x" if m else "(未知)"


def mask_text(s):
    return IP_RE.sub(lambda m: f"{m.group(1)}.{m.group(2)}.x.x", s or "")


def http():
    s = requests.Session(); s.trust_env = False; return s


def exit_ip():
    for url in ("https://api.ipify.org", "https://icanhazip.com", "https://ifconfig.me/ip"):
        try:
            r = http().get(url, timeout=10)
            ip = r.text.strip()
            if r.ok and IP_RE.fullmatch(ip):
                return ip
        except Exception:
            continue
    return ""


def notify(text):
    """兜底通知：TG 未配就跳过不报错。"""
    token, chat = os.environ.get("TG_BOT_TOKEN", ""), os.environ.get("TG_CHAT_ID", "")
    if not token or not chat:
        log("TG 未配置，跳过兜底通知")
        return
    try:
        http().post(f"https://api.telegram.org/bot{token}/sendMessage",
                    data={"chat_id": chat, "text": mask_text(text)}, timeout=15)
        log("已发送 TG 兜底通知")
    except Exception as e:
        log(f"TG 兜底通知失败（不影响结果）: {e}")


def purity(node):
    for k in ("purity", "score", "cleanliness", "clean", "quality"):
        v = node.get(k)
        if isinstance(v, (int, float)):
            return float(v)
        if isinstance(v, str):
            m = re.search(r"[\d.]+" , v)
            if m: return float(m.group())
    m = re.search(r"(\d+(?:\.\d+)?)\s*%", str(node.get("name", "")))
    return float(m.group(1)) if m else 0.0


def is_tcp(node):
    blob = " ".join(str(node.get(k, "")) for k in ("type", "proto", "protocol", "network")).lower()
    if "tcp" in blob: return 0
    if "udp" in blob: return 2
    return 1


def fetch_nodes():
    r = http().get(HOMEIP_URL, timeout=30); r.raise_for_status()
    data = yaml.safe_load(r.text) or {}
    proxies = data.get("proxies") or data.get("proxy") or []
    nodes, seen = [], set()
    for p in proxies:
        if not isinstance(p, dict): continue
        server = str(p.get("server") or p.get("host") or "").strip()
        try: port = int(p.get("port") or 80)
        except Exception: continue
        if not server or (server, port) in seen: continue
        seen.add((server, port))
        nodes.append({"name": str(p.get("name", server)), "server": server,
                      "port": port, "purity": purity(p), "tcp_rank": is_tcp(p)})
    return nodes


def probe(node):
    try:
        with socket.create_connection((node["server"], node["port"]), timeout=PROBE_TIMEOUT):
            return True
    except Exception:
        return False


def probe_all(nodes):
    """12 并发、5 秒超时一次测完，只留连通，TCP 优先、纯净度降序。"""
    with ThreadPoolExecutor(max_workers=PROBE_WORKERS) as ex:
        alive = [n for n, ok in zip(nodes, ex.map(probe, nodes)) if ok]
    alive.sort(key=lambda n: (n["tcp_rank"], -n["purity"]))
    return alive


def find_openvpn():
    p = shutil.which("openvpn")
    if p: return p
    for c in OPENVPN_CANDIDATES:
        if Path(c).exists(): return c
    return ""


def ensure_openvpn():
    exe = find_openvpn()
    if exe:
        log(f"已找到 OpenVPN: {exe}")
        return exe
    log("未找到 openvpn.exe，下载官方 Windows 安装包静默安装…")
    t0 = time.time()
    msi = Path(tempfile.gettempdir()) / "OpenVPN-amd64.msi"
    with http().get(OPENVPN_MSI_URL, timeout=180, stream=True) as r:
        r.raise_for_status()
        with open(msi, "wb") as f:
            for chunk in r.iter_content(1 << 20): f.write(chunk)
    # MSI 静默安装（等价旧 /S）；带 TAP/DCO 驱动，runner 为管理员
    rc = subprocess.run(["msiexec", "/i", str(msi), "/qn", "/norestart",
                         "ALLUSERS=1", "/l*v", str(Path(tempfile.gettempdir()) / "openvpn-msi.log")],
                        timeout=600).returncode
    log(f"OpenVPN 安装退出码 {rc}，耗时 {time.time()-t0:.1f} 秒")
    exe = find_openvpn()
    if not exe:
        raise RuntimeError("OpenVPN 安装后仍找不到 openvpn.exe")
    log(f"验证 openvpn.exe 存在: {exe}")
    return exe


def build_ovpn(template, node, workdir):
    lines = []
    for ln in template.splitlines():
        s = ln.strip().lower()
        if s.startswith(("remote ", "remote-", "proto ", "auth-user-pass",
                         "http-proxy", "socks-proxy", "connect-retry", "resolv-retry")):
            continue
        lines.append(ln)
    lines += [f"remote {node['server']} {node['port']}", "proto tcp",
              "auth-user-pass auth.txt", "auth-nocache",
              "connect-timeout 15", "connect-retry 1", "connect-retry-max 1",
              "resolv-retry 0", "verb 3"]
    cfg = Path(workdir) / "homeip.ovpn"
    cfg.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (Path(workdir) / "auth.txt").write_text(f"{OVPN_USER}\n{OVPN_PASS}\n", encoding="utf-8")
    return cfg


def kill_openvpn(proc=None):
    if proc and proc.poll() is None:
        proc.terminate()
        try: proc.wait(timeout=10)
        except Exception: proc.kill()
    if os.name == "nt":
        subprocess.run(["taskkill", "/IM", "openvpn.exe", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(3)  # 等路由恢复


def start_tunnel(exe, cfg, workdir):
    logfile = Path(workdir) / "openvpn.log"
    proc = subprocess.Popen([exe, "--config", str(cfg), "--log", str(logfile)],
                            cwd=workdir, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 75
    while time.time() < deadline:
        text = logfile.read_text(errors="ignore") if logfile.exists() else ""
        if "Initialization Sequence Completed" in text:
            return proc, text
        if any(k in text for k in ("AUTH_FAILED", "TLS Error", "Exiting due to fatal error")):
            return proc, text
        if proc.poll() is not None:
            return proc, text
        time.sleep(2)
    return proc, (logfile.read_text(errors="ignore") if logfile.exists() else "")


def run_app():
    env = dict(os.environ)
    env["NODE_FAILOVER"] = "1"
    for k in ("PROXY_URL", "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env.pop(k, None)  # 隧道整机生效，直连
    proc = subprocess.Popen([sys.executable, "app.py"], env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            encoding="utf-8", errors="replace")
    out = []
    try:
        for line in proc.stdout:
            out.append(line); print(mask_text(line), end="", flush=True)
        rc = proc.wait(timeout=60)
    except subprocess.TimeoutExpired:
        proc.kill(); rc = -1; out.append("app.py 超时被终止")
    return rc, "".join(out)


def judge(rc, output):
    """真成功：看到期日/冷却原文，不看绿色√；无证据不算成功。"""
    hit = [p for p in FAIL_PATTERNS if p in output]
    if hit:
        return False, f"命中失败标志 {hit}"
    dates = re.findall(r"到期日(?:期)?[^0-9]*(\d{4}[-/]\d{2}[-/]\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?)", output)
    if "续期成功" in output:
        return True, f"日志有续期成功，到期日记录 {dates}"
    if len(dates) >= 2:
        try:
            fmt = "%Y-%m-%d %H:%M:%S" if len(dates[-1]) > 16 else ("%Y-%m-%d %H:%M" if len(dates[-1]) > 10 else "%Y-%m-%d")
            if datetime.strptime(dates[-1].replace("T", " "), fmt) > datetime.strptime(dates[0].replace("T", " "), fmt[:len(dates[0])] if False else fmt):
                return True, f"到期日已延后 {dates[0]} -> {dates[-1]}"
        except Exception:
            if dates[-1] > dates[0]:
                return True, f"到期日已延后 {dates[0]} -> {dates[-1]}"
    if (dates and any(p in output for p in COOLDOWN_PATTERNS)) or ("登录成功,当前已到达账单页" in output and (re.search(r"\d{1,2}:\d{2}:\d{2}", output) or re.search(r"\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{4}|\d{4}年\d{1,2}月\d{1,2}日|\d{4}[-/]\d{2}[-/]\d{2}", output))):  # 登录到达账单页+冷却倒计时/到期日期即成功，冷却中不换台
        return True, f"已到账单页且处于冷却/未到期（登录链路通，冷却中不换台），到期日记录 {dates}"
    return False, f"无真成功证据（rc={rc}，到期日记录 {dates}）"


def main():
    if not HOMEIP_URL:
        log("未配置 HOMEIP_URL，直连跑 app.py")
        rc, out = run_app(); ok, why = judge(rc, out); log(why)
        return 0 if ok else 1
    baseline = exit_ip()
    log(f"隧道前出口 IP: {mask_ip(baseline)}")
    nodes = fetch_nodes()
    log(f"名单节点 {len(nodes)} 台，开始并发测活（{PROBE_WORKERS} 线程 / {PROBE_TIMEOUT}s 超时）")
    alive = probe_all(nodes)
    log(f"预检通过 {len(alive)} 台，取排序前 {MAX_TRIES} 台逐台试")
    for n in alive[:MAX_TRIES]:
        log(f"  候选 {mask_text(n['name'])} {mask_ip(n['server'])}:{n['port']} 纯净度 {n['purity']}")
    if not alive:
        notify("家宽续期失败：名单无连通节点")
        log("无连通节点，失败退出（不假成功）")
        return 1
    template = http().get(OVPN_URL, timeout=30).text
    if "remote" not in template and "client" not in template:
        log("ovpn 模板异常，失败退出"); return 1
    exe = ensure_openvpn()
    last = ""
    for i, node in enumerate(alive[:MAX_TRIES], 1):
        log(f"=== 第 {i}/{MAX_TRIES} 台 {mask_text(node['name'])} {mask_ip(node['server'])}:{node['port']} ===")
        proc = None
        with tempfile.TemporaryDirectory() as td:
            try:
                cfg = build_ovpn(template, node, td)
                proc, ovpn_log = start_tunnel(exe, cfg, td)
                if "Initialization Sequence Completed" not in ovpn_log:
                    last = "隧道未建起: " + mask_text(ovpn_log.strip().splitlines()[-1] if ovpn_log.strip() else "无日志")
                    log(last); continue
                log("隧道已建起，验证出口 IP…")
                now = ""
                for _ in range(3):
                    now = exit_ip()
                    if now and now != baseline: break
                    time.sleep(3)
                log(f"出口 IP {mask_ip(baseline)} -> {mask_ip(now)}")
                if not now or now == baseline:
                    last = "出口 IP 未变化，换下一台"; log(last); continue
                rc, out = run_app()
                ok, why = judge(rc, out)
                log(f"判定: {'真成功' if ok else '未成功'} — {why}")
                if ok:
                    return 0
                last = why
            except Exception as e:
                last = f"异常: {e}"; log(last)
            finally:
                kill_openvpn(proc)
                log("已杀 openvpn 进程，网络恢复")
    notify(f"家宽续期失败：已试 {min(MAX_TRIES, len(alive))} 台，最后卡点：{last}")
    log(f"全部 {MAX_TRIES} 台未真成功，失败退出（不假成功）。最后卡点：{last}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
