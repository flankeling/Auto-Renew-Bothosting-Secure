#!/usr/bin/env python3
"""离线安全自检：扫描仓库中的危险模式与未知出站域名。只读，不联网、不执行脚本。"""
import re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCAN = [p for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts
        and p.suffix in {".py", ".yml", ".yaml", ".sh", ".md"}]

DANGEROUS = [
    (r"bash\s*<\s*\(\s*(wget|curl)", "进程替换直接执行远程脚本"),
    (r"(curl|wget)[^\n|]*\|\s*(ba)?sh", "管道远程内容到 shell"),
    (r"\beval\s*\(|\bexec\s*\(", "动态执行代码"),
    (r"gh\s+run\s+delete", "自动删除工作流运行记录"),
    (r"(api_key|token|password)\s*=\s*[\"'][A-Za-z0-9_\-]{16,}", "疑似硬编码凭据"),
]
ALLOWED_HOSTS = {
    "bot-hosting.net", "api.telegram.org", "api.ip.sb", "api.ipify.org",
    "github.com", "api.github.com", "raw.githubusercontent.com",
    "pypi.org", "files.pythonhosted.org", "www.b2proxy.com",
    "127.0.0.1", "localhost",
}

findings = []
for path in SCAN:
    text = path.read_text(encoding="utf-8", errors="ignore")
    # 文档会引用危险模式作为说明，跳过模式检测
    if path.suffix == ".md":
        continue
    for i, line in enumerate(text.splitlines(), 1):
        for pat, desc in DANGEROUS:
            if re.search(pat, line, re.I):
                findings.append(("FAIL", f"{path.relative_to(ROOT)}:{i} {desc}"))
        for url in re.findall(r"https?://([^\s/\"'<>)]+)", line):
            host = url.split(":")[0].lower()
            if host and host not in ALLOWED_HOSTS:
                findings.append(("WARN", f"{path.relative_to(ROOT)}:{i} 未知域名 {host}"))

print(f"扫描文件: {len(SCAN)}")
for level, msg in findings:
    print(f"[{level}] {msg}")
if any(level == "FAIL" for level, _ in findings):
    print("❌ 自检未通过")
    sys.exit(1)
print("✅ 自检通过：无远程脚本执行、无运行记录擦除、无硬编码凭据" +
      ("（仅有未知域名提示，请人工确认）" if findings else ""))
