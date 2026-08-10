# YouTube 认证与 cookies

## 现状：已配置完成

本机已经跑通，`ytdl.py doctor` 应显示全绿。下面是原理和出问题时的处理办法。

---

## 为什么不能用 `--cookies-from-browser`

本机两条浏览器直读路都是死的，实测报错：

| 方式 | 报错 | 性质 |
|------|------|------|
| `--cookies-from-browser chrome` | `Could not copy Chrome cookie database` | 浏览器运行时锁库，[#7271](https://github.com/yt-dlp/yt-dlp/issues/7271) |
| `--cookies-from-browser edge` | `Failed to decrypt with DPAPI` | App-Bound Encryption，[#10927](https://github.com/yt-dlp/yt-dlp/issues/10927) |

Chrome 是 **151**，远超引入 ABE 的 127 版。**关掉浏览器也解不开** —— ABE 把密钥绑定到 Chrome 自身身份，第三方进程拿不到。机器上没装 Firefox（唯一不受 ABE 影响的浏览器）。

## 解法：CDP 直读

`export_cookies_cdp.py` 走 Chrome DevTools Protocol，**从浏览器进程内存里拿明文 cookie**，完全不碰磁盘上的加密库，ABE 就跟不存在一样。

```powershell
$s = "SKILL_DIR\scripts\export_cookies_cdp.py"   # SKILL_DIR = 本技能目录
python $s launch    # 起一个独立 profile 的调试 Chrome
python $s watch     # 轮询等登录, 一登上就自动导出（最长 15 分钟）
python $s grab      # 或者登录完手动导一次
python $s close     # 用完关掉
```

关键点：

- 用的是**独立的临时 user-data-dir**（`%TEMP%\yt-login-profile`），不碰日常在用的 Chrome profile，读不到你主账号的任何东西。
- 只导出 `youtube.com` 和 `google.com` 两个域，别的站点 cookie 不会进文件。
- 导完**建议 `close`** —— 调试端口 9222 是本机攻击面，别长期开着。关窗口不会让 cookie 失效（只有「退出登录」才会）。

---

## 两份 cookie 文件

| 文件 | 谁写 | 作用 |
|------|------|------|
| `cookies.txt` | yt-dlp **每次运行都回写** | 工作副本，给 yt-dlp 用 |
| `cookies.master.txt` | 只有 CDP 导出器和成功的运行 | 主副本，灾后恢复用 |

**为什么要两份**：yt-dlp 退出时会重写工作副本。如果运行被中断（Ctrl+C、管道提前关闭、进程被杀），可能停在「已 truncate 但还没写入」的状态，文件当场变 **0 字节**，登录态全丢。这在配置过程中真实发生过一次。

现在 `ytdl.py` 每次运行前会自动检查工作副本，坏了就从主副本恢复，并打印一行提示。也可以手动：

```powershell
python ytdl.py restore
```

**别手工编辑 `cookies.txt`** —— 下次运行就被 yt-dlp 冲掉了。要改就改主副本，或者重新导出。

---

## 另外两个必需组件（同样容易踩）

光有 cookies 还不够。本机曾出现「cookies 完全正常、bot 校验也过了，但只能拿到 storyboard 缩略图，一个音视频格式都没有」的情况。根因是 **n challenge 解不开**：

| 组件 | 位置 | 缺了会怎样 |
|------|------|-----------|
| **Deno** | PATH 上任意位置，或 `%LOCALAPPDATA%\youtube-download-skill\bin\deno.exe` | `JS runtimes: none` → YouTube 只下发 storyboard |
| **yt-dlp-ejs** | pip 包 | 同上，解算器脚本缺失 |

**为什么必须是 Deno 而不是 Node**：yt-dlp 拒绝用裸 Node 执行 YouTube 下发的不可信 JS（会报 `node (unavailable)`），它要的是 Deno 的权限沙箱。本机 Node v24 装着也没用。

Deno 目录已加入用户 PATH。`ytdl.py` 另外会在运行时把它塞进子进程 PATH，双保险。

> winget 装 Deno 在本机会失败（`0x80072f7d` SSL 通道错误，TUN 代理干扰），是直接从 GitHub release 下的二进制。以后升级同理。

---

## 什么时候需要重新导出 cookies

出现下面任一情况，重跑 `launch` → `watch`：

- `doctor` 报 `登录态 : 否`，且 `restore` 也救不回来
- `doctor` 报「已过期的 cookie」
- 下载突然开始报 `Sign in to confirm you're not a bot`
- 你在正常窗口里对这个账号点了退出登录

保持定期使用的话，cookie 通常能撑几周到几个月。

---

## 排错对照表

| 症状 | 含义 | 处理 |
|------|------|------|
| `Sign in to confirm you're not a bot` | cookie 失效 | 先 `restore`，不行就重新导出 |
| **只有 storyboard / `Requested format is not available`** | n challenge 没解开 | 查 `doctor` 的 `[3b] JS 运行时`，装 Deno |
| `登录态 : 否` + 「只有访客 cookie」 | 没导入，或 yt-dlp 回写覆盖了 | `python ytdl.py restore` |
| `cookies.txt` 是 0 字节 | 运行被中断，写入中途被杀 | `python ytdl.py restore` |
| `does not look like a Netscape format` | 同上，文件已损坏 | `python ytdl.py restore` |
| `HTTP Error 429` | 请求太频繁 | 停几小时；批量已内置 3–9 秒间隔，别调小 |
| `impersonation ... not available` | 缺 curl_cffi | `pip install -U curl-cffi`（已装） |
| 网络超时 | TUN 代理没跑 | 检查代理客户端 |

---

## 账号风险

批量下载可能导致 Google 账号被限制或封禁，yt-dlp 官方对此有明确警告。**建议用小号**，尤其是跑 `batch` 模式整频道拉取时。

## 合规

下载 YouTube 内容通常违反其服务条款。自用转写、研究、备份自有内容风险较低；再分发他人受版权保护的内容不行。
