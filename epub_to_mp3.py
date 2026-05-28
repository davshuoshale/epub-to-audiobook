#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
EPUB 自动转有声书脚本
监控目录：/Volumes/public/coworkproject/epub-mp3
每晚凌晨 2 点由 launchd 自动运行

功能：
- 扫描目录下所有 .epub 文件
- 每本书生成同名文件夹，内含各章节 txt 和 mp3
- 自动清除注解标号和注解内容
- 断点续传：已生成的章节自动跳过
"""

import os
import sys
import re
import site
import shutil
import time
import zipfile
import asyncio
import logging
from pathlib import Path
from datetime import datetime

# ── 配置 ──────────────────────────────────────────────
WATCH_DIR    = Path("/Volumes/public/coworkproject/epub-mp3")
DONE_DIR     = WATCH_DIR / "convertcomplete"   # 处理完的 EPUB 移到这里
VOICE        = "zh-CN-YunxiNeural"             # 中文男声
RATE         = "+60%"                           # 中文语速
EN_VOICE     = "en-US-GuyNeural"               # 英文男声，正常语速
LOG_FILE     = Path.home() / "Library/Logs/epub_to_mp3.log"
# ─────────────────────────────────────────────────────

def setup_logging():
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)s  %(message)s",
        handlers=[
            logging.FileHandler(LOG_FILE, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )

def ensure_edge_tts():
    """确保 edge-tts 已安装并可 import"""
    user_site = site.getusersitepackages()
    if user_site not in sys.path:
        sys.path.insert(0, user_site)
    try:
        import edge_tts  # noqa: F401
    except ImportError:
        import subprocess
        logging.info("正在安装 edge-tts …")
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "edge-tts", "-q"]
        )
        if user_site not in sys.path:
            sys.path.insert(0, user_site)
        import importlib.util
        if importlib.util.find_spec("edge_tts") is None:
            logging.error("edge-tts 安装失败，请手动运行：pip3 install edge-tts")
            sys.exit(1)
        logging.info("edge-tts 安装完成")

# ── EPUB 解析 ─────────────────────────────────────────

def get_spine_files(epub_path: Path):
    """按 OPF spine 顺序返回 (内部路径, 文件名) 列表"""
    try:
        from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
        import warnings
        warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
    except ImportError:
        import subprocess
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "beautifulsoup4", "lxml", "-q"]
        )
        from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
        import warnings
        warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

    with zipfile.ZipFile(epub_path) as z:
        # 找 OPF 路径
        container = z.read("META-INF/container.xml").decode("utf-8")
        soup = BeautifulSoup(container, "lxml-xml")
        opf_path = soup.find("rootfile")["full-path"]
        opf_dir  = str(Path(opf_path).parent)
        if opf_dir == ".":
            opf_dir = ""

        opf = z.read(opf_path).decode("utf-8")
        soup = BeautifulSoup(opf, "lxml-xml")

        manifest = {
            item["id"]: item["href"]
            for item in soup.find("manifest").find_all("item")
        }
        spine = [ref["idref"] for ref in soup.find("spine").find_all("itemref")]

        result = []
        for idref in spine:
            href = manifest.get(idref, "")
            if opf_dir:
                full = f"{opf_dir}/{href}"
            else:
                full = href
            result.append((full, Path(href).stem))
        return result, z

def extract_text(epub_path: Path, internal_path: str) -> str:
    """从单个 xhtml 提取干净正文（去除注解）"""
    from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
    import warnings
    warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

    with zipfile.ZipFile(epub_path) as z:
        try:
            raw = z.read(internal_path).decode("utf-8")
        except KeyError:
            return ""

    soup = BeautifulSoup(raw, "lxml")

    # 删除注解内容块
    for el in soup.find_all(class_="duokan-footnote-content"):
        el.decompose()
    # 删除行内注解标记（图标锚点）
    for el in soup.find_all(class_="duokan-footnote"):
        el.decompose()

    text = soup.get_text()

    # 去除残留 [数字] 标号
    text = re.sub(r"\[\d+\]", "", text)

    # 去重连续相同行
    lines = [l.strip() for l in text.splitlines()]
    deduped, prev = [], None
    for line in lines:
        if line and line != prev:
            deduped.append(line)
        prev = line

    return "\n".join(deduped).strip()

# ── 章节识别 ─────────────────────────────────────────

SKIP_NAMES = {"cover", "nav", "toc", "ncx"}

def is_skippable(stem: str, text: str) -> bool:
    """判断是否跳过（封面/目录/参考资料/图册）"""
    if stem.lower() in SKIP_NAMES:
        return True
    if len(text) < 30:
        return True
    # 参考资料页
    if text.startswith("参考资料") or text.startswith("参考文献"):
        return True
    return False

# ── SSML 构建（中英混合语音） ──────────────────────────
_EN_SEG = re.compile(r'[A-Za-z][A-Za-z0-9 \'\,\.\!\?\-\(\)\"\:\;]*[A-Za-z0-9\.\!\?]|[A-Za-z]{3,}')


def _esc(s: str) -> str:
    return s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def build_ssml(text: str) -> str:
    """中文用云希+60%语速，英文用英文男声正常语速。无英文返回空字符串。"""
    segments = []
    last = 0
    for m in _EN_SEG.finditer(text):
        if m.start() > last:
            zh = text[last:m.start()]
            if zh.strip():
                segments.append(('zh', zh))
        segments.append(('en', m.group()))
        last = m.end()
    if last < len(text) and text[last:].strip():
        segments.append(('zh', text[last:]))

    if not segments or all(lang == 'zh' for lang, _ in segments):
        return ''

    parts = [
        '<speak version="1.0" '
        'xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="zh-CN">'
    ]
    for lang, content in segments:
        c = _esc(content)
        if lang == 'en':
            parts.append(f'<voice name="{EN_VOICE}">{c}</voice>')
        else:
            parts.append(
                f'<voice name="{VOICE}">'
                f'<prosody rate="{RATE}">{c}</prosody></voice>'
            )
    parts.append('</speak>')
    return ''.join(parts)


# ── TTS 转换（并发） ──────────────────────────────────
CONCURRENCY = 4  # 同时最多 4 章并发

async def _tts_one(sem, text: str, mp3_path: Path) -> bool:
    """单章 TTS，返回是否成功"""
    import edge_tts
    async with sem:
        try:
            ssml = build_ssml(text)
            if ssml:
                comm = edge_tts.Communicate(ssml, VOICE)
            else:
                comm = edge_tts.Communicate(text, VOICE, rate=RATE)
            await comm.save(str(mp3_path))
            size_kb = mp3_path.stat().st_size // 1024
            logging.info(f"  ✓ {mp3_path.name}  {size_kb} KB")
            return True
        except Exception as e:
            logging.error(f"  ❌ 合成失败：{mp3_path.name}：{e}")
            if mp3_path.exists():
                mp3_path.unlink()
            return False

async def _tts_all(tasks):
    sem = asyncio.Semaphore(CONCURRENCY)
    return await asyncio.gather(*[_tts_one(sem, t, p) for t, p in tasks])

# ── 单本书处理 ────────────────────────────────────────

def process_book(epub_path: Path):
    book_name = epub_path.stem
    book_dir  = epub_path.parent / book_name
    book_dir.mkdir(exist_ok=True)

    logging.info(f"📖 开始处理：{book_name}")

    spine_files, _ = get_spine_files(epub_path)

    # 过滤 + 分配章节编号
    chapters = []
    chap_idx = 0
    for internal_path, stem in spine_files:
        text = extract_text(epub_path, internal_path)
        if is_skippable(stem, text):
            continue
        chapters.append((chap_idx, text))
        chap_idx += 1

    if not chapters:
        logging.warning(f"  ⚠ 未找到可用章节，跳过")
        return

    # 先写 TXT，再收集待合成章节
    tasks = []
    for idx, text in chapters:
        txt_path = book_dir / f"{book_name}{idx:02d}.txt"
        mp3_path = book_dir / f"{book_name}{idx:02d}.mp3"

        if not txt_path.exists():
            txt_path.write_text(text, encoding="utf-8")

        if mp3_path.exists():
            logging.info(f"  ↷ 跳过 {mp3_path.name}（已完成）")
            continue

        logging.info(f"  📋 待合成：{mp3_path.name}（{len(text)} 字）")
        tasks.append((text, mp3_path))

    # 并发合成
    if tasks:
        logging.info(f"  ⚡ 并发合成 {len(tasks)} 章（最多 {CONCURRENCY} 章同时进行）…")
        results = asyncio.run(_tts_all(tasks))
        if not all(results):
            logging.error(f"  ❌ 部分章节失败，下次重试")
            return

    logging.info(f"✅ 完成：{book_name}")

    # 所有章节处理完毕，将 EPUB 移入 convertcomplete/
    DONE_DIR.mkdir(exist_ok=True)
    dest = DONE_DIR / epub_path.name
    # 若同名文件已存在则加时间戳避免覆盖
    if dest.exists():
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = DONE_DIR / f"{epub_path.stem}_{ts}.epub"
    # 第一步：复制到 convertcomplete（跨文件系统安全）
    shutil.copy2(str(epub_path), str(dest))
    logging.info(f"📦 已复制到 convertcomplete/：{epub_path.name}")

    # 第二步：尝试删除原文件，若被占用则创建 .done 标记文件
    try:
        epub_path.unlink()
        logging.info(f"🗑 已删除原文件：{epub_path.name}")
    except OSError as e:
        marker = epub_path.with_suffix(".epub.done")
        marker.touch()
        logging.warning(
            f"  ⚠ 原文件无法删除（文件被占用），已创建标记 {marker.name}，"
            f"下次扫描将自动跳过。请关闭阅读器后手动删除原文件。"
        )

# ── 主入口 ────────────────────────────────────────────

def main():
    setup_logging()
    ensure_edge_tts()

    logging.info("=" * 50)
    logging.info(f"扫描目录：{WATCH_DIR}")

    if not WATCH_DIR.exists():
        logging.error(f"目录不存在或 NAS 未挂载：{WATCH_DIR}")
        sys.exit(1)

    epub_files = [
        f for f in sorted(WATCH_DIR.glob("*.epub"))
        if not f.name.startswith("._")               # 跳过 macOS 元数据隐藏文件
        and not f.with_suffix(".epub.done").exists()
    ]
    if not epub_files:
        logging.info("未找到新的 EPUB 文件，退出。")
        return

    logging.info(f"共找到 {len(epub_files)} 本书")
    for epub_path in epub_files:
        try:
            process_book(epub_path)
        except Exception as e:
            logging.error(f"处理 {epub_path.name} 时出错：{e}")

    logging.info("本次扫描完成")
    logging.info("=" * 50)

if __name__ == "__main__":
    main()
