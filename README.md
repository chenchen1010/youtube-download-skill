# youtube-download-skill

一个可复用的 agent 技能：用 yt-dlp 下载 YouTube 视频、音频、字幕，或批量拉取整个频道/播放列表。

给 Claude Code / Codex / Hermes 等支持 `SKILL.md` 约定的 agent 共用，通过软链接安装。

## 它解决了什么

裸装 yt-dlp 在 2026 年的 Windows 上下载 YouTube，会连撞三堵墙。这个技能把三堵墙都处理掉了：

| 拦路关卡 | 症状 | 解法 |
|---------|------|------|
| **Bot 校验** | `Sign in to confirm you're not a bot`，六个 player client 全被拦 | 登录态 cookies |
| **App-Bound Encryption** | Chrome 127+ 让 `--cookies-from-browser` 失效，关浏览器也解不开 | CDP 从浏览器内存读明文 cookie |
| **n challenge** | **只返回 storyboard 缩略图**，报错却含糊成 `Requested format is not available` | Deno 沙箱 + yt-dlp-ejs |

第三条最阴 —— cookies 完全正常、bot 校验也过了，但一个音视频格式都拿不到，而错误信息完全不指向真正的原因。

## 安装

```bash
git clone https://github.com/chenchen1010/youtube-download-skill.git ~/code/youtube-download-skill
cd ~/code/youtube-download-skill
./install.sh
```

`install.sh` 会把 `youtube-download/` 软链进本机已安装的 agent 技能目录，幂等、不覆盖真实目录。

### 依赖

```bash
pip install -U yt-dlp yt-dlp-ejs curl-cffi websocket-client
```

外加：

- **ffmpeg / ffprobe** —— 合并、转码、抽音频
- **Deno** —— 解 YouTube 的 n challenge。**必需，且不能用 Node 代替**（yt-dlp 拒绝用裸 Node 执行不可信 JS，只认 Deno 的权限沙箱）。装法见 [Deno 官方文档](https://docs.deno.com/runtime/getting_started/installation/)

装完跑体检：

```powershell
python youtube-download/scripts/ytdl.py doctor
```

## 首次认证

```powershell
$s = "youtube-download/scripts/export_cookies_cdp.py"
python $s launch    # 起一个独立 profile 的调试 Chrome
python $s watch     # 在弹出的窗口里登录，登上就自动导出
python $s close     # 导完关掉
```

用的是独立临时 profile，不碰日常在用的 Chrome，也只导出 `youtube.com` / `google.com` 两个域。

**建议用小号** —— 批量下载可能触发 Google 账号风控。

## 用法

```powershell
python ytdl.py audio "<URL>"     # 抽音频（转写用）
python ytdl.py video "<URL>"     # 存档，默认最高画质 + H.264/AAC
python ytdl.py subs  "<URL>"     # 字幕含自动字幕，转 srt
python ytdl.py batch "<URL>"     # 频道/列表批量，断点续传
python ytdl.py doctor            # 体检
python ytdl.py restore           # cookies 坏了一键恢复
```

完整说明见 [youtube-download/SKILL.md](youtube-download/SKILL.md)，认证与排错见 [references/cookies.md](youtube-download/references/cookies.md)。

## 几个刻意的设计决定

**默认 H.264 + AAC 而不是 AV1 + Opus。** AV1 带宽画质比更好，但需要较新的硬件解码，Opus 装在 mp4 里剪映、Premiere 常拒绝导入。下下来导不进去的档等于没下。要最优编码加 `--no-compat`。

**分辨率不用 `height<=N` 硬过滤。** 竖屏 1080p 的真实尺寸是 `1080x1920`，高度 1920 会被 `height<=1080` 排除，结果选中 `608x1080` 的阉割档且毫无提示。改用 `-S res:N` 排序，按较小边计算，横竖屏都对。

**cookies 存两份。** yt-dlp 每次运行都回写 cookies 文件，运行被中断可能把它变成 0 字节、登录态全丢。主副本 yt-dlp 永远碰不到，每次运行前自动校验并恢复。

**不用 `--recode-video`。** 正常时是空操作，一旦触发就用 ffmpeg 默认参数重编码，静默产出更差的副本。

## 数据存放

`%LOCALAPPDATA%\youtube-download-skill\` —— cookies 工作副本、主副本、批量归档。**不在仓库里，也不会被提交。**

## 合规

下载 YouTube 内容通常违反其服务条款，受版权保护的内容尤其要注意使用范围。自用转写、研究、备份自有内容风险较低；再分发他人受版权保护的内容不行。使用者自行承担责任。

## License

MIT
