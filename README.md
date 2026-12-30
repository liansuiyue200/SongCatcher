<div align="center">

# 🎵 SongCatcher

**BiliWav** — B 站 / 全网音乐视频下载与格式转换桌面工具

零第三方依赖 · Windows 开箱即用 · 绿色便携 · 报错透明

[![Version](https://img.shields.io/badge/version-v7.9.4-6f8bff)](#-版本历史)
[![Python](https://img.shields.io/badge/python-3.10%2B-a06bff)](#-环境要求)
[![Deps](https://img.shields.io/badge/第三方依赖-0-4fd1c5)](#-环境要求)
[![License](https://img.shields.io/badge/license-个人使用优先-67719a)](#-许可)

**[📥 下载最新版](#-下载) · [🌐 项目主页 (index.html)](index.html) · [📜 常见问题](#-常见问题)**

</div>

---

## 这是什么

一个「把歌从网上捞下来」的桌面工具。模糊搜索、批量排队、格式转换、剪辑拼接，全在一个免安装的小目录里。为真实使用场景打磨：转换失败会告诉你**真正的失败原因**，100 首候选可以 **Ctrl 全选一次下**，400MB 大视频也给足转码时间。

## 🖼️ 界面一览

| 主界面 | 音乐搜索 · 多选批量 |
|---|---|
| ![主界面](https://liansuiyue200.github.io/SongCatcher/sc_shot_launcher.png?v=794) | ![音乐搜索](https://liansuiyue200.github.io/SongCatcher/sc_shot_music.png?v=794) |

## ✨ 功能总览

| 模块 | 能做什么 |
|---|---|
| 🎧 模糊搜索音乐 | 半句歌词/半个曲名全网搜，热度打分 + 作者交叉核验排序，**Ctrl/Shift 多选批量排队下载**；**本地 AI 自动打标伴奏/铃声/蹭词（v7.6，四档可关）** |
| 📝 歌词找歌 | 只记得歌词记不住歌名？哼两句，从网易云歌词库把歌找出来，自动排队下载（v7.8） |
| 🎤 听音写字 | 选个音频/视频，本地识别唱词、繁转简，自动填进搜索框（v7.9） |
| 🔊 视频带声 | B 站视频下载自动双流合流，下完就是有声完整视频（v7.8） |
| 🔗 链接下载音乐 | 贴 B 站链接解析音轨直链，直存或本地解码 |
| 🎬 模糊搜索视频 | 视频直链检测，多选排队 + 合集整单下载 |
| 📺 链接下载视频 | 贴链接下视频 |
| 🎵🎞️💾 转换 | **16 种**音视频格式互转；400MB+ 给足 30 分钟；失败显示 ffmpeg 原始报错 + 落盘 `log/convert_errors.log` |
| ✂️ 剪辑拼接 | HH:MM:SS 精确起止、多段拼接、B 站章节一键填入 |
| 📊 下载进度 | 统一进度组件：百分比 · 速度 · 剩余时间（滑动窗口回归估算） |
| 🛡️ 可靠性 | TXT 批次断点续传、搜索会话缓存、网络全带超时、写盘原子化 |

另支持 **15 个短视频平台**（分级清单）的公开作品音轨解析。

## 📥 下载

**最新版永远在仓库里**，更新周期短。文件丢了别翻聊天记录——GitHub 直链 / 国内镜像两条路，哪条通走哪条：

| 渠道 | 链接 |
|---|---|
| GitHub 直下 | [`bili_py_v7.9.4.zip`](https://github.com/liansuiyue200/SongCatcher/raw/main/bili_py_v7.9.4.zip) |
| 国内镜像 | [mirror.ghproxy.com 前缀](https://mirror.ghproxy.com/https://raw.githubusercontent.com/liansuiyue200/SongCatcher/main/bili_py_v7.9.4.zip) |
| **整包（懒人）** | [Release v7.9.4](https://github.com/liansuiyue200/SongCatcher/releases/tag/v7.9.4)：win64 / linux-arm64 内置引擎+模型，解压即跑零下载 |

> 校验：251,822 B · md5 `0eadb2e41bf82794094c07d69982f137`（整包校验值见 Release 页）

## 🚀 快速开始

```bash
# 1. 解压 zip 到任意目录
# 2. 运行
python main.py

# 自检（离线）
python main.py --selftest
```

**环境要求**：Windows 10/11 · Python 3.10+（微软商店版即可）。
**ffmpeg 等组件无需预装**——首次用到时程序自动下载到自身 `BiliWav组件/` 目录，随目录携带，删文件夹即卸载。

## 📂 目录结构

```
bili_py/            源码（31 个模块，职责见 main.py 顶部注释）
BiliWav下载/        全部输出（自动分类：音乐/视频/转换…）
BiliWav组件/        自动下载的组件（ffmpeg 等）
log/                运行与转换失败日志
```

## 📜 版本历史

- **v7.9.4**（2026-12-30）— 检查更新上线（一键检查→自动下载校验覆盖→数据不动→可一键重启）；「越搜越慢」根治（详情核对入会话缓存，同稿源二搜零请求）；填作者保底召回 + 繁简归一；singasr 引擎 7 档（新增 small-q5_1 量化档）；含 v7.9.2/7.9.3 累积修复（音频合集分P直取、分P全选、歌词窗保存 .lrc、粘贴容错等）
- **v7.9.1**（2026-12-29）— 发布包易用性：包内自带「使用说明.txt」+ Windows 启动器 `启动BiliWav.bat`（双击报错看得见）；清理运行状态文件；win64 包瘦身
- **v7.9**（2026-12-28）— 「听音写字」（whisper.cpp 唱词识别→填搜索框，繁转简）；relai 升级（样本 2988，歌词式查询 97%）；多平台发布包（win64 / linux-arm64 内置整包）
- **v7.8**（2026-12-27）— 新功能「歌词找歌」（网易云歌词库）；DASH 双流合流修复视频无声
- **v7.7**（2026-12-27）— 转码前流探测 + ffmpeg 报错中文化，大文件不再白跑
- **v7.6**（2026-12-27）— 本地 AI 相关性判别（relai）：伴奏/铃声/蹭词软标记 ai_bad，四档开关，off 档零开销
- **v7.5**（2026-12-26）— DownloadMeter 统一下载进度组件；主界面品牌横幅；e2e 实测验证；多选批量与错误透明化定型
- **v7.4**（2026-12-26）— 大文件转码上限 600→1800 秒；转换失败完整显示 ffmpeg 真实原因；音乐模糊搜索窗多选批量下载
- **v7.3**（2026-12-23）— 搜索关键词容错、格式存档分档、小屏适配；安全审计（网络超时/写盘原子化/锁与线程纪律）
- **v7.x 及以前** — 多平台可插拔入口、候选试听、章节检测、组件自举

## ❓ 常见问题

<details>
<summary><b>为什么有时候下载失败？</b></summary>
直链 CDN 偶发 403/超时，程序会自动换备用线路。整批失败多为网络时段问题，换个时间再试。
</details>

<details>
<summary><b>转换失败只显示「失败」？</b></summary>
v7.4 起不会了：界面完整显示 ffmpeg 原始报错，并写入 <code>log/convert_errors.log</code>，反馈时带上那几行即可精确定位。
</details>

<details>
<summary><b>更新后旧版还能用吗？</b></summary>
绿色软件，新旧并存；解压新版到新目录即可。旧目录整个删除就是卸载，不留残余。
</details>

<details>
<summary><b>下载的文件存哪了？</b></summary>
统一在程序旁 <code>BiliWav下载/</code>，按类型自动分目录，不会乱存。
</details>

<details>
<summary><b>听音写字要联网吗？</b></summary>
识别走本地 whisper.cpp，唱词不上传。首次使用自动下载引擎与模型（走镜像）；或直接下 Release 内置整包，解压即用。
</details>
<details>
<summary><b>会收费/加广告吗？</b></summary>
不会。个人使用优先，无广告无上报无后门，代码全部开源可自行审阅。
</details>

## 🤖 关于开发方式

本项目由使用者与 AI 助手协作完成：需求与测试来自真实使用场景，编码与迭代由 AI 辅助实现，也算一次「人机协作做实用工具」的小实践。代码谈不上完美，架构与命名未必合所有人的口味——欢迎提 Issue 指正，轻喷，它还在成长。

## 📄 许可

个人使用优先。二次分发请保留本说明。