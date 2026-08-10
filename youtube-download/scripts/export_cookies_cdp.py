#!/usr/bin/env python3
"""通过 Chrome DevTools Protocol 导出 YouTube 登录态 cookies。

为什么用 CDP：本机 Chrome 151 启用了 App-Bound Encryption，
yt-dlp 的 --cookies-from-browser 无法解密磁盘上的 cookie 库
（Chrome 报 #7271，Edge 报 #10927）。CDP 直接从浏览器进程内存里
拿明文 cookie，完全不涉及解密，绕开整个问题。

用法:
    python export_cookies_cdp.py launch    # 起一个独立 profile 的 Chrome
    python export_cookies_cdp.py watch     # 轮询等待登录完成, 一登上就自动导出
    python export_cookies_cdp.py grab      # 立刻导出当前 cookies
    python export_cookies_cdp.py close     # 关掉这个 Chrome

用的是【独立的临时 user-data-dir】，不会碰你日常在用的 Chrome profile，
也不会读到你主账号的任何东西。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PORT = 9222
_LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
# 与 ytdl.py 保持一致的中立数据目录（本技能被多个 agent 共用）
YT_DIR = _LOCAL / "youtube-download-skill"
# 工作副本：yt-dlp 每次运行都会回写它，随时可能被中断的运行搞坏
COOKIES = YT_DIR / "cookies.txt"
# 主副本：只有本脚本和 ytdl.py 的成功运行会写它，用于灾后恢复
MASTER = YT_DIR / "cookies.master.txt"
PROFILE = Path(os.environ.get("TEMP", "/tmp")) / "yt-login-profile"
PIDFILE = PROFILE / ".chrome.pid"

CHROME_CANDIDATES = [
    Path(os.environ.get("ProgramFiles", "")) / "Google/Chrome/Application/chrome.exe",
    Path(os.environ.get("ProgramFiles(x86)", "")) / "Google/Chrome/Application/chrome.exe",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
]

# 判定登录态用的 cookie 名（与 ytdl.py 保持一致）
MODERN = ("__Secure-1PSID", "__Secure-3PSID", "__Secure-1PSIDTS", "LOGIN_INFO")
ESSENTIAL = ("SID", "HSID", "SSID", "APISID", "SAPISID")


def _utf8() -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def find_chrome() -> Path:
    for p in CHROME_CANDIDATES:
        if p.exists():
            return p
    sys.exit("找不到 chrome.exe")


# ── CDP 底层 ────────────────────────────────────────────────────
def cdp_ready() -> str | None:
    """返回浏览器级 websocket 地址，未就绪则 None。"""
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{PORT}/json/version", timeout=2
        ) as r:
            return json.load(r).get("webSocketDebuggerUrl")
    except (urllib.error.URLError, OSError, json.JSONDecodeError, TimeoutError):
        return None


def get_cookies() -> list[dict]:
    """调 Storage.getCookies 拿全部 cookie（浏览器级，不必附着到具体页面）。"""
    import websocket  # 延迟导入，launch 阶段不需要

    ws_url = cdp_ready()
    if not ws_url:
        sys.exit(f"CDP 没就绪（127.0.0.1:{PORT}）。先跑 launch。")

    ws = websocket.create_connection(ws_url, timeout=15, suppress_origin=True)
    try:
        ws.send(json.dumps({"id": 1, "method": "Storage.getCookies", "params": {}}))
        while True:
            msg = json.loads(ws.recv())
            if msg.get("id") == 1:
                if "error" in msg:
                    sys.exit(f"CDP 报错: {msg['error']}")
                return msg["result"]["cookies"]
    finally:
        ws.close()


# ── 转 Netscape 格式 ────────────────────────────────────────────
def to_netscape(cookies: list[dict]) -> tuple[str, dict[str, int]]:
    lines = [
        "# Netscape HTTP Cookie File",
        "# 由 export_cookies_cdp.py 通过 Chrome DevTools Protocol 导出",
        "# yt-dlp 运行时会自动回写刷新本文件，别手改。",
        "",
    ]
    kept: dict[str, int] = {}

    for c in cookies:
        domain = c.get("domain", "")
        if "youtube.com" not in domain and "google.com" not in domain:
            continue

        include_sub = "TRUE" if domain.startswith(".") else "FALSE"
        secure = "TRUE" if c.get("secure") else "FALSE"
        # CDP 用 -1 表示会话 cookie，Netscape 用 0
        expires = c.get("expires", -1)
        expiry = 0 if (expires is None or expires < 0) else int(expires)

        lines.append(
            "\t".join([domain, include_sub, c.get("path", "/"),
                       secure, str(expiry), c["name"], c.get("value", "")])
        )
        kept[c["name"]] = expiry

    return "\n".join(lines) + "\n", kept


def is_logged_in(names) -> bool:
    if any(n in names for n in MODERN):
        return True
    return all(n in names for n in ESSENTIAL)


# ── 命令 ────────────────────────────────────────────────────────
def cmd_launch() -> int:
    if cdp_ready():
        print(f"已经有一个调试 Chrome 在 {PORT} 上跑着，直接用它。")
        return 0

    chrome = find_chrome()
    PROFILE.mkdir(parents=True, exist_ok=True)

    proc = subprocess.Popen([
        str(chrome),
        f"--remote-debugging-port={PORT}",
        f"--user-data-dir={PROFILE}",       # 独立 profile，不碰日常那个
        "--remote-allow-origins=*",
        "--no-first-run",
        "--no-default-browser-check",
        "--new-window",
        "https://accounts.google.com/ServiceLogin?service=youtube",
    ])
    PIDFILE.write_text(str(proc.pid), encoding="utf-8")

    for _ in range(30):
        time.sleep(1)
        if cdp_ready():
            print(f"Chrome 已启动（pid {proc.pid}），CDP 就绪于 127.0.0.1:{PORT}")
            print(f"独立 profile: {PROFILE}")
            return 0

    print("Chrome 起来了但 CDP 30 秒内没就绪。", file=sys.stderr)
    return 1


def cmd_grab(quiet: bool = False) -> int:
    cookies = get_cookies()
    text, kept = to_netscape(cookies)

    if not kept:
        if not quiet:
            print("没抓到任何 youtube/google 域的 cookie —— 还没登录？")
        return 1

    if not is_logged_in(kept):
        if not quiet:
            print(f"抓到 {len(kept)} 条 cookie，但没有登录态（只是访客 cookie）。")
            print("请在打开的 Chrome 窗口里完成 YouTube 登录。")
        return 1

    COOKIES.parent.mkdir(parents=True, exist_ok=True)
    # 两份都写：工作副本给 yt-dlp 用，主副本留作灾后恢复
    COOKIES.write_text(text, encoding="utf-8")
    MASTER.write_text(text, encoding="utf-8")
    print(f"已导出 {len(kept)} 条 cookie -> {COOKIES}")
    print(f"主副本已备份 -> {MASTER}")
    print(f"登录态 cookie: {', '.join(n for n in kept if n in MODERN + ESSENTIAL)}")
    return 0


def cmd_watch(timeout_s: int = 600) -> int:
    print(f"等待登录中（最长 {timeout_s // 60} 分钟）… 在 Chrome 窗口里登录即可。", flush=True)
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if cdp_ready() and cmd_grab(quiet=True) == 0:
            print("检测到登录完成，cookies 已自动导出。")
            return 0
        time.sleep(3)
    print("超时，没等到登录完成。", file=sys.stderr)
    return 1


def cmd_close() -> int:
    if PIDFILE.exists():
        pid = PIDFILE.read_text(encoding="utf-8").strip()
        subprocess.run(["taskkill", "/PID", pid, "/T", "/F"],
                       capture_output=True)
        PIDFILE.unlink(missing_ok=True)
        print(f"已关闭调试 Chrome (pid {pid})")
    else:
        print("没有记录在案的调试 Chrome 进程")
    return 0


def main() -> int:
    _utf8()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "help"
    if cmd == "launch":
        return cmd_launch()
    if cmd == "watch":
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 600
        return cmd_watch(n)
    if cmd == "grab":
        return cmd_grab()
    if cmd == "close":
        return cmd_close()
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
