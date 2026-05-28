# EPUB 转有声书

自动将 EPUB 电子书转换为按章节分割的 MP3 有声书。使用微软免费神经网络语音（edge-tts），每晚定时运行，无需人工干预。

## 功能特性

- 按章节自动分割，每章生成独立 MP3
- 使用微软云希语音（`zh-CN-YunxiNeural`），语速 +60%
- 自动删除行内注解标号和注解内容块（支持多看格式）
- 断点续传：MP3 已存在则跳过，从失败章节重新开始
- 全书完成后自动将 EPUB 移入 `convertcomplete/` 归档
- 每晚凌晨 2:00 通过 macOS launchd 自动运行

## 目录结构

```
/Volumes/public/coworkproject/epub-mp3/
├── 新书.epub                 ← 手动放入
├── 新书/
│   ├── 新书00.mp3
│   ├── 新书01.mp3
│   └── ...
└── convertcomplete/
    └── 已完成书名.epub
```

## 文件说明

| 文件 | 说明 |
|---|---|
| `epub_to_mp3.py` | 主脚本，扫描/提取/去注解/TTS 转换 |
| `pdf_to_mp3.py` | PDF 转 MP3 脚本 |
| `com.larry.epub-to-mp3.plist` | launchd 配置，每晚凌晨 2:00 触发 |
| `com.larry.pdf-to-mp3.plist` | PDF 转换 launchd 配置 |
| `安装.sh` | 一键安装脚本（安装依赖 + 注册定时任务）|

## 安装

```bash
# 一键安装（安装依赖并注册定时任务）
bash 安装.sh
```

依赖：`beautifulsoup4`、`lxml`、`edge-tts`（需联网，语音在微软服务器合成）

## 常用命令

```bash
# 手动立即运行
python3 ~/Documents/Cowork/epub转有声书/epub_to_mp3.py

# 查看运行日志
tail -f ~/Library/Logs/epub_to_mp3.log

# 重新加载定时任务（脚本更新后执行）
launchctl unload ~/Library/LaunchAgents/com.larry.epub-to-mp3.plist
launchctl load ~/Library/LaunchAgents/com.larry.epub-to-mp3.plist

# 确认定时任务状态
launchctl list | grep epub
```

## 工作流程

1. 在 Windows / 远程机器下载 EPUB
2. 放入 NAS（`/Volumes/public/coworkproject/epub-mp3/`）
3. 凌晨 2:00 脚本自动处理，生成 MP3
