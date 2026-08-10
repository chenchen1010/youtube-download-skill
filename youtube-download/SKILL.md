---
name: youtube-download
description: "下载 YouTube 视频、音频、字幕，或批量拉取整个频道/播放列表。用于存档、抽音频做转写、取字幕、混剪素材采集。处理了 bot 校验、App-Bound Encryption、n challenge 三道拦路关卡。"
platforms: [windows]
version: 1.0.0
user-invocable: true
---

# YouTube 下载

## 何时用

用户给了 YouTube 链接并要求**下载文件**（视频/音频/字幕），或要批量拉取频道、播放列表。

只要**字幕文本**做总结、写稿时，优先用更轻的字幕接口（如 `youtube-transcript-api`），不需要认证。本技能面向所有需要真实媒体文件的场景。

## 开工前先体检

`SKILL_DIR` 是本文件所在目录。

```powershell
python "SKILL_DIR\scripts\ytdl.py" doctor
```

体检会依次检查 yt-dlp、ffmpeg、全局配置、**JS 运行时**、解算器脚本、cookies 登录态与过期情况，最后实测取一次元数据。全绿才动手；任何一项报错对照 [references/cookies.md](references/cookies.md) 的排错表。

## 四种模式

```powershell
# 抽音频做转写
python ytdl.py audio "<URL>"
python ytdl.py audio "<URL>" --audio-format wav      # 转写引擎要 wav 时

# 下完整视频存档（默认已是最高画质 + 剪辑软件能吃的编码）
python ytdl.py video "<URL>"
python ytdl.py video "<URL>" --quality 1080          # 想省空间才限
python ytdl.py video "<URL>" --no-compat             # 换 AV1/VP9，体积小但可能导不进剪辑软件

# 只下字幕（含自动生成），不下视频
python ytdl.py subs "<URL>"
python ytdl.py subs "<URL>" --lang ja,en             # 默认 zh-Hans,zh,zh-CN,en

# 整频道/播放列表批量
python ytdl.py batch "<URL>"
python ytdl.py batch "<URL>" --limit 20              # 只取最新 20 个

# 运维
python ytdl.py doctor                                # 体检
python ytdl.py restore                               # cookies 坏了从主副本恢复

# 额外 yt-dlp 参数用 -- 透传
python ytdl.py audio "<URL>" -- --download-sections "*00:00-05:00"
```

默认输出 `%USERPROFILE%\Downloads\youtube\<模式>\`，`--out DIR` 覆盖。
批量按 `<上传者>\<日期> <标题> [<id>].mp4` 分目录归档。

| 模式 | 要点 |
|------|------|
| `audio` | `bestaudio` → m4a，不下视频轨，最快 |
| `video` | 不限分辨率 + 优先 H.264/AAC，合并 mp4，内嵌封面/字幕/元数据 |
| `subs` | `--skip-download`，含自动字幕，统一转 srt |
| `batch` | 同 video，外加 `--download-archive` 断点续传；单个失败不中断；请求间隔 3–9 秒 |

批量归档记录在 `%LOCALAPPDATA%\youtube-download-skill\archive.txt`。**要重下已下过的，先从这文件删掉对应行**，否则静默跳过。

## 四个坑（改代码前必读）

每一个都实测踩过，都会让下载彻底不可用或悄悄降质。

**1. 必须有登录态 cookies，且不能靠浏览器直读。**
YouTube 对多数出口 IP 强制 bot 校验，`tv`/`ios`/`web_safari`/`mweb`/`tv_simply`/`web_embedded` 六个 player client 实测全被拦，换 client 无效。而 Chrome 127+ 的 App-Bound Encryption 让 `--cookies-from-browser` 彻底失效（Chrome 报 [#7271](https://github.com/yt-dlp/yt-dlp/issues/7271) 拷库失败，Edge 报 [#10927](https://github.com/yt-dlp/yt-dlp/issues/10927) DPAPI 解密失败），**关掉浏览器也解不开**。
解法是 `export_cookies_cdp.py` 走 DevTools Protocol 从浏览器进程内存读明文，绕开整个解密问题。

**2. 必须装 Deno，Node 不行。**
缺 JS 运行时时 YouTube **只下发 storyboard 缩略图**，一个音视频格式都拿不到，报错却含糊成 `Requested format is not available`，极难定位。yt-dlp 拒绝用裸 Node 执行不可信 JS（报 `node (unavailable)`），只认 Deno 的权限沙箱。配套还要 `yt-dlp-ejs` 解算器脚本包，缺一不可。

**3. 分辨率上限不能用 `height<=N` 硬过滤 —— 对竖屏是错的。**
竖屏 1080p 的真实尺寸是 `1080x1920`，高度 1920 会被 `height<=1080` 直接排除，结果选中 `608x1080` 这种阉割档，**画质差一大截而且毫无提示**。
现在改用 yt-dlp 的 `-S` 排序，`res` 排序键按**较小边**计算，横屏竖屏都正确。代码里没有任何硬过滤。

**4. cookies 有两份，别只留一份。**
yt-dlp 每次运行结束都回写 `cookies.txt`。运行被中断（Ctrl+C、管道提前关闭、进程被杀）可能停在「已 truncate 但未写入」的状态，文件当场变 **0 字节**，登录态全丢 —— 开发过程中真实发生过。
所以有 `cookies.master.txt` 主副本，yt-dlp 永远碰不到；`ytdl.py` 每次运行前自动检查工作副本、坏了就恢复，运行后再把健康的同步回主副本。

## 编码选择

默认偏好 **H.264 + AAC**。若放任 yt-dlp 自选会得到 AV1 + Opus —— 带宽画质比确实更好，但 AV1 需要较新的硬件解码，Opus 装在 mp4 里剪映、Premiere 常直接拒绝导入。**下下来导不进去的档等于没下**，所以兼容性作默认。

要最优带宽画质比加 `--no-compat`。注意：同一分辨率下 H.264 档往往码率最高，所以 `--no-compat` 通常是**换编码而非提画质**。

代码里刻意**不加** `--recode-video`：`--merge-output-format mp4` 已保证容器是 mp4，recode 正常时是空操作，一旦触发就会用 ffmpeg 默认参数重新编码，静默生成一份更差的副本。

## 数据目录

`%LOCALAPPDATA%\youtube-download-skill\`

| 文件 | 说明 |
|------|------|
| `cookies.txt` | 工作副本，yt-dlp 会回写 |
| `cookies.master.txt` | 主副本，灾后恢复用 |
| `archive.txt` | 批量模式的断点归档 |

## 全局配置（可选）

`%APPDATA%\yt-dlp\config` 放跨模式的通用设定，直接敲 `yt-dlp <URL>` 也会读到。仓库里有 `yt-dlp.config.example` 可参考。

- **首行 `# coding: utf-8` 不能删。** yt-dlp 按系统编码（中文 Windows 是 GBK）读配置文件，只有 BOM 或这行 PEP-263 声明才用 UTF-8。删了会报 `'gbk' codec can't decode byte`，整个配置作废。
- **整机走 TUN/全局代理时不要配 `--proxy`**，再叠应用级代理会绕错路。

## 依赖

| 组件 | 缺了会怎样 |
|------|-----------|
| yt-dlp | — |
| ffmpeg / ffprobe | 合并、转码、抽音频全失败 |
| **Deno** | **只有 storyboard，拿不到任何音视频** |
| yt-dlp-ejs (pip) | 同上 |
| curl-cffi (pip) | impersonation 警告，更易被拦 |
| websocket-client (pip) | CDP 导出器跑不了 |

## 合规

下载 YouTube 内容通常违反其服务条款。自用转写、研究、备份自有内容风险较低；再分发他人受版权保护的内容不行。批量拉取容易触发账号风控，**建议用小号**。
