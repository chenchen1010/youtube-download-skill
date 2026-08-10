#!/usr/bin/env python3
"""YouTube 下载包装器 — 四种用途一个入口，外加 cookies 体检。

用法:
    python ytdl.py doctor [URL]      # 体检: cookies 健康度 + 真实连通性
    python ytdl.py audio  URL...     # 抽音频做转写 (m4a)
    python ytdl.py video  URL...     # 下完整视频存档 (mp4)
    python ytdl.py subs   URL...     # 只下字幕/自动字幕 (srt)
    python ytdl.py batch  URL...     # 整频道/播放列表批量 (带断点归档)

常用参数:
    --out DIR         输出目录 (默认 ~/Downloads/youtube/<模式>)
    --quality N       video/batch 的最高分辨率, 如 1080 / 1440 / 2160 / best
    --lang L1,L2      subs 的字幕语言优先级 (默认 zh-Hans,zh,zh-CN,en)
    --limit N         batch 只取最新 N 个
    --audio-format F  audio 的输出格式 (默认 m4a; 转写场景可用 wav)
    -- <额外参数>      -- 之后的一切原样透传给 yt-dlp

设计要点见同目录 ../SKILL.md
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

# ── 固定路径 ────────────────────────────────────────────────────
_LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
# 中立的数据目录：本技能被 Claude Code / Codex / Hermes 共用，
# 状态不该存在任何单一 agent 的目录下。
YT_DIR = _LOCAL / "youtube-download-skill"
# 工作副本：yt-dlp 每次运行结束都会回写它。运行被中断（Ctrl+C、管道提前关闭、
# 进程被杀）时，可能停在「已 truncate 但还没写入」的状态，文件当场变 0 字节。
COOKIES = YT_DIR / "cookies.txt"
# 主副本：yt-dlp 永远碰不到，只有 CDP 导出器和「成功运行后的同步」会写。
# 工作副本一坏就从这里自愈，避免每次中断都要重新登录。
MASTER = YT_DIR / "cookies.master.txt"
ARCHIVE = YT_DIR / "archive.txt"
DEFAULT_OUT = Path.home() / "Downloads" / "youtube"

# yt-dlp 需要一个【带沙箱的】JS 运行时来解 YouTube 的 n challenge —— 它明确拒绝
# 用裸 node 执行不可信 JS（node 会被报成 unavailable）。没有它，YouTube 只下发
# storyboard 缩略图，一个真实音视频格式都拿不到，而报错却含糊成
# "Requested format is not available"，极难定位。
BIN_CANDIDATES = [YT_DIR / "bin", _LOCAL / "hermes" / "bin"]


def ensure_path() -> None:
    """把可能放着 Deno 的目录塞进 PATH，子进程（yt-dlp）才找得到它。

    正常情况下 Deno 已在用户 PATH 上，which 就能找到；这里是装在非标准
    位置时的兜底，多个候选目录是为了兼容早期装在 hermes/bin 的机器。
    """
    extra = [str(p) for p in BIN_CANDIDATES if p.exists()]
    if extra:
        os.environ["PATH"] = os.pathsep.join(extra + [os.environ.get("PATH", "")])

# YouTube 登录态的关键 cookie。缺了这些说明导出的是未登录会话。
ESSENTIAL = ("SID", "HSID", "SSID", "APISID", "SAPISID")
# 这些任一存在即视为有现代登录态（Google 近年主推 __Secure-* 系列）
MODERN = ("__Secure-1PSID", "__Secure-3PSID", "__Secure-1PSIDTS", "LOGIN_INFO")

# 纯访客 cookie —— 未登录访问 YouTube 就会拿到这些。
# 关键：yt-dlp 每次运行都会把服务器下发的 cookie 回写到 --cookies 文件，
# 所以「文件非空」根本不能说明有登录态，必须按名字判定。
VISITOR_ONLY = {
    "PREF", "SOCS", "GPS", "YSC", "VISITOR_INFO1_LIVE",
    "VISITOR_PRIVACY_METADATA", "__Secure-YNID", "__Secure-ROLLOUT_TOKEN",
    "CONSENT", "DEVICE_INFO", "wide",
}


def is_logged_in(jar: dict[str, int]) -> bool:
    """判断 cookie 罐里是否真有登录态，而不只是访客 cookie。"""
    if any(c in jar for c in MODERN):
        return True
    return all(c in jar for c in ESSENTIAL)


def is_youtube(url: str) -> bool:
    """只有 YouTube 才强制登录态，别拦住其它站点。"""
    u = url.lower()
    return "youtube.com" in u or "youtu.be" in u


def heal_cookies() -> str | None:
    """运行前：工作副本坏了就从主副本恢复。返回一句说明，没动过则 None。"""
    if not MASTER.exists():
        return None

    work_jar, _ = parse_cookies(COOKIES)
    if is_logged_in(work_jar):
        return None  # 工作副本好着呢

    master_jar, _ = parse_cookies(MASTER)
    if not is_logged_in(master_jar):
        return None  # 主副本也没登录态，救不了

    shutil.copyfile(MASTER, COOKIES)
    size = COOKIES.stat().st_size
    return f"工作副本已损坏（{size} 字节前）—— 已从主副本自动恢复 {len(master_jar)} 条 cookie"


def sync_master() -> None:
    """运行后：工作副本仍健康就同步回主副本，保持会话新鲜。"""
    jar, _ = parse_cookies(COOKIES)
    if is_logged_in(jar):
        try:
            shutil.copyfile(COOKIES, MASTER)
        except OSError:
            pass  # 同步失败不该影响下载结果


def _stdout_utf8() -> None:
    """Windows 控制台默认 cp936，直接打印 yt-dlp 的输出会炸编码。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def find_ytdlp() -> list[str]:
    """定位 yt-dlp。优先 PATH 上的可执行文件，退回 python -m yt_dlp。"""
    exe = shutil.which("yt-dlp")
    if exe:
        return [exe]

    # 本机 yt-dlp 装在 Python312 的 site-packages 里，PATH 上不一定有
    for py in (
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Python/Python312/python.exe",
        Path(sys.executable),
    ):
        if py.exists():
            probe = subprocess.run(
                [str(py), "-c", "import yt_dlp"],
                capture_output=True,
            )
            if probe.returncode == 0:
                return [str(py), "-m", "yt_dlp"]

    sys.exit("找不到 yt-dlp。安装: pip install -U yt-dlp")


# ── cookies 体检 ────────────────────────────────────────────────
def parse_cookies(path: Path) -> tuple[dict[str, int], list[str]]:
    """解析 Netscape cookies.txt，返回 {youtube域cookie名: 过期时间戳} 和问题列表."""
    problems: list[str] = []
    jar: dict[str, int] = {}

    if not path.exists():
        return jar, [f"cookies 文件不存在: {path}"]

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return jar, [f"cookies 文件读不了: {exc}"]

    for raw in text.splitlines():
        line = raw.strip()
        # Netscape 格式里 #HttpOnly_ 前缀是有效数据行，不是注释
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif not line or line.startswith("#"):
            continue

        parts = line.split("\t")
        if len(parts) != 7:
            continue
        domain, _flag, _path, _secure, expiry, name, _value = parts
        if "youtube.com" not in domain and "google.com" not in domain:
            continue
        try:
            jar[name] = int(expiry)
        except ValueError:
            jar[name] = 0

    if not jar:
        problems.append("文件里没有任何 youtube.com / google.com 的 cookie —— 目前是空占位文件")
        return jar, problems

    if not is_logged_in(jar):
        if set(jar) <= VISITOR_ONLY:
            problems.append(
                f"只有访客 cookie（{', '.join(sorted(jar)[:4])}...）—— 这是 yt-dlp 自己回写的，"
                "不是登录态，YouTube 一样会拦"
            )
        else:
            missing = [c for c in ESSENTIAL if c not in jar]
            problems.append(
                f"缺少登录态 cookie: {', '.join(missing)} —— 导出时可能没登录，"
                "或只导了 youtube.com 没导 google.com"
            )

    now = int(time.time())
    # expiry==0 表示会话 cookie，不算过期
    expired = [n for n, e in jar.items() if 0 < e < now]
    if expired:
        problems.append(f"已过期的 cookie: {', '.join(sorted(expired)[:6])} —— 需要重新导出")

    soon = [n for n, e in jar.items() if now < e < now + 7 * 86400]
    if soon:
        problems.append(f"7 天内将过期: {', '.join(sorted(soon)[:6])}（提醒，不影响现在使用）")

    return jar, problems


def cmd_doctor(args: argparse.Namespace, base: list[str]) -> int:
    print("═" * 62)
    print("  YouTube 下载配置体检")
    print("═" * 62)

    # 1. yt-dlp
    ver = subprocess.run(base + ["--version"], capture_output=True, text=True)
    print(f"\n[1] yt-dlp        : {ver.stdout.strip() or '?'}  ({' '.join(base)})")

    # 2. ffmpeg
    ff = shutil.which("ffmpeg")
    print(f"[2] ffmpeg        : {'OK  ' + ff if ff else '缺失 —— 合并/转码会失败'}")

    # 3. 全局配置
    cfg = Path(os.environ.get("APPDATA", "")) / "yt-dlp" / "config"
    print(f"[3] 全局配置      : {'OK  ' + str(cfg) if cfg.exists() else '缺失 ' + str(cfg)}")

    # 3b. JS 运行时 —— 缺了它 YouTube 只给 storyboard，是最隐蔽的故障点
    deno = shutil.which("deno")
    if deno:
        ver = subprocess.run([deno, "--version"], capture_output=True, text=True)
        first = (ver.stdout or "").splitlines()[:1]
        print(f"[3b] JS 运行时    : OK  {first[0] if first else 'deno'}")
    else:
        print("[3b] JS 运行时    : 缺失 deno —— YouTube 会只返回 storyboard 缩略图，"
              "拿不到任何音视频格式")
        print("     装法         : https://docs.deno.com/runtime/getting_started/installation/")
        print(f"     或放到       : {BIN_CANDIDATES[0] / 'deno.exe'}")

    # 3c. 解算器脚本包（与 deno 配套，缺一不可）
    # base 形如 [python, -m, yt_dlp] 时用那个解释器，否则退回当前解释器
    py = base[0] if len(base) > 1 else sys.executable
    ejs = subprocess.run(
        # 用包元数据取版本：yt_dlp_ejs 模块本身没有 __version__ 属性
        [py, "-c", "from importlib.metadata import version; print(version('yt-dlp-ejs'))"],
        capture_output=True, text=True,
    )
    if ejs.returncode == 0 and ejs.stdout.strip():
        print(f"[3c] 解算器脚本   : OK  yt-dlp-ejs {ejs.stdout.strip()}")
    else:
        print("[3c] 解算器脚本   : 缺失 yt-dlp-ejs —— pip install -U yt-dlp-ejs")

    # 4. cookies（先自愈，再体检）
    healed = heal_cookies()
    if healed:
        print(f"\n    ! {healed}")

    master_jar, _ = parse_cookies(MASTER)
    jar, problems = parse_cookies(COOKIES)
    print(f"\n[4] cookies       : {COOKIES}")
    print(f"    主副本        : {'OK ' + str(len(master_jar)) + ' 条' if is_logged_in(master_jar) else '无登录态 —— 中断后无法自愈'}")
    print(f"    条目数        : {len(jar)}")
    print(f"    登录态        : {'是' if is_logged_in(jar) else '否'}")
    if problems:
        for p in problems:
            print(f"    ! {p}")
    else:
        print("    OK 登录态完整，无过期项")

    # 5. 真实连通性
    url = args.urls[0] if args.urls else "https://www.youtube.com/watch?v=NoF-YajElIM"
    print(f"\n[5] 实测取元数据  : {url}")
    probe = subprocess.run(
        base + ["--cookies", str(COOKIES), "--simulate", "--no-warnings",
                "--print", "%(title)s ┃ %(duration_string)s ┃ %(uploader)s", url],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if probe.returncode == 0:
        print(f"    OK 成功: {probe.stdout.strip()}")
        print("\n结论: 配置可用，四种模式都可以跑了。")
        return 0

    err = (probe.stderr or "").strip().splitlines()
    tail = err[-1] if err else "(无输出)"
    print(f"    X  失败: {tail}")
    if "not a bot" in tail or "Sign in to confirm" in tail:
        print("\n结论: cookies 无效或未导入。照 references/cookies.md 重新导出一次。")
    elif "cookies" in tail.lower():
        print("\n结论: cookies 文件格式有问题，确认导出的是 Netscape 格式。")
    else:
        print("\n结论: 见上面的报错。若是网络类错误，检查 TUN 代理是否在跑。")
    return 1


# ── 下载模式 ────────────────────────────────────────────────────
def video_format(args: argparse.Namespace) -> tuple[str, str]:
    """返回 (格式选择串, 排序串)。

    用 -S 排序而不是 [height<=?N] 硬过滤，原因是硬过滤对竖屏视频是错的：
    竖屏 1080p 的实际尺寸是 1080x1920，height 是 1920，会被 height<=1080
    直接排除，结果退而选中 608x1080 这种阉割档。yt-dlp 的 res 排序键按
    【较小边】计算，横屏竖屏都对。

    编码上默认偏好 H.264 + AAC：AV1+Opus 带宽画质比更好，但 AV1 要较新的
    硬件解码，Opus 装在 mp4 里剪映/Premiere 常拒绝导入。下下来导不进去的
    档等于没下，所以兼容性作默认，--no-compat 才切回最优编码。
    """
    keys = []
    if args.quality != "best":
        keys.append(f"res:{args.quality}")
    if args.compat:
        keys += ["vcodec:h264", "acodec:aac", "ext:mp4"]

    return "bv*+ba/b", ",".join(keys)


def build_cmd(mode: str, args: argparse.Namespace, base: list[str]) -> list[str]:
    out = Path(args.out) if args.out else DEFAULT_OUT / mode
    out.mkdir(parents=True, exist_ok=True)

    cmd = base + ["--cookies", str(COOKIES), "--paths", str(out)]

    if mode == "audio":
        cmd += [
            "-f", "bestaudio/best",
            "--extract-audio",
            "--audio-format", args.audio_format,
            "--audio-quality", "0",
            "-o", "%(title)s [%(id)s].%(ext)s",
        ]

    elif mode == "video":
        fmt, sort = video_format(args)
        if sort:
            cmd += ["-S", sort]
        cmd += [
            "-f", fmt,
            "--merge-output-format", "mp4",
            "--embed-thumbnail",
            "--embed-subs", "--sub-langs", args.lang,
            "-o", "%(title)s [%(id)s].%(ext)s",
        ]
        # 注意：这里【不】加 --recode-video。--merge-output-format mp4 已经保证
        # 容器是 mp4，recode 在正常情况下是空操作，但一旦触发就会重新编码，
        # 用 ffmpeg 默认参数生成一份画质更差的副本。宁可不兼容也不要静默降质。

    elif mode == "subs":
        cmd += [
            "--skip-download",
            "--write-subs", "--write-auto-subs",
            "--sub-langs", args.lang,
            "--convert-subs", "srt",
            "-o", "%(title)s [%(id)s].%(ext)s",
        ]

    elif mode == "batch":
        fmt, sort = video_format(args)
        if sort:
            cmd += ["-S", sort]
        cmd += [
            "-f", fmt,
            "--merge-output-format", "mp4",
            # 批量最容易触发风控，间隔给足
            "--sleep-interval", "3", "--max-sleep-interval", "9",
            "--download-archive", str(ARCHIVE),
            "--ignore-errors",           # 单个视频失败不中断整批
            "--no-abort-on-error",
            "-o", "%(uploader)s/%(upload_date>%Y-%m-%d)s %(title)s [%(id)s].%(ext)s",
        ]
        if args.limit:
            cmd += ["--playlist-items", f"1:{args.limit}"]

    cmd += args.passthrough + args.urls
    return cmd


def main() -> int:
    _stdout_utf8()
    ensure_path()

    p = argparse.ArgumentParser(prog="ytdl.py", add_help=True)
    p.add_argument("mode", choices=["doctor", "restore", "audio", "video", "subs", "batch"])
    p.add_argument("urls", nargs="*")
    p.add_argument("--out")
    # 默认不设上限：原来默认 1080 会把 4K/2K 源【静默降级】成 1080，
    # 而且报错不会提示，等发现时已经存了一堆低画质档。要省空间再显式限。
    p.add_argument("--quality", default="best",
                   help="最高分辨率，按较小边算（1080 / 1440 / 2160）。默认 best 不限制")
    p.add_argument("--lang", default="zh-Hans,zh,zh-CN,en")
    p.add_argument("--limit", type=int)
    p.add_argument("--audio-format", default="m4a")
    # 默认走兼容编码：下下来导不进剪辑软件的档等于白下。
    # 要最优带宽画质比（AV1/VP9 + Opus）时显式加 --no-compat。
    p.add_argument("--no-compat", dest="compat", action="store_false",
                   help="改用 yt-dlp 自选的最优编码（通常 AV1+Opus，体积更小但"
                        "剪映/Premiere 可能导不进）")
    p.set_defaults(compat=True)

    argv = sys.argv[1:]
    passthrough: list[str] = []
    if "--" in argv:
        i = argv.index("--")
        argv, passthrough = argv[:i], argv[i + 1:]

    args = p.parse_args(argv)
    args.passthrough = passthrough

    base = find_ytdlp()

    if args.mode == "doctor":
        return cmd_doctor(args, base)

    if args.mode == "restore":
        master_jar, _ = parse_cookies(MASTER)
        if not is_logged_in(master_jar):
            print(f"X 主副本也没有登录态: {MASTER}", file=sys.stderr)
            print("  只能重新导出: python export_cookies_cdp.py launch", file=sys.stderr)
            return 1
        shutil.copyfile(MASTER, COOKIES)
        print(f"已从主副本恢复 {len(master_jar)} 条 cookie -> {COOKIES}")
        return 0

    if not args.urls:
        return p.error(f"{args.mode} 模式需要至少一个 URL")

    # 先自愈：上一次运行若被中断，工作副本可能已经是 0 字节
    healed = heal_cookies()
    if healed:
        print(f"! {healed}\n")

    # 下载前先确认真有登录态，否则必然撞 bot 校验，早失败早说清楚。
    # 注意不能只判断文件非空：yt-dlp 每次运行都会回写访客 cookie 进去。
    # 只对 YouTube 强制 —— 其它站点不需要这份 cookie。
    jar, _ = parse_cookies(COOKIES)
    if any(is_youtube(u) for u in args.urls) and not is_logged_in(jar):
        state = "空占位文件" if not jar else f"只有访客 cookie（{len(jar)} 条，无登录态）"
        print(f"X cookies 当前是{state} —— YouTube 会直接拒绝。", file=sys.stderr)
        print(f"  导入位置: {COOKIES}", file=sys.stderr)
        print("  步骤见 references/cookies.md，导完跑 `ytdl.py doctor` 自检。", file=sys.stderr)
        return 2

    cmd = build_cmd(args.mode, args, base)
    print(f"→ {' '.join(cmd)}\n", flush=True)
    try:
        rc = subprocess.run(cmd).returncode
    finally:
        # 无论成功、失败还是 Ctrl+C，都尝试把健康的工作副本同步回主副本
        sync_master()
    return rc


if __name__ == "__main__":
    sys.exit(main())
