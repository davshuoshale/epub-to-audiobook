#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PDF 自动转有声书脚本
监控目录：/Volumes/public/coworkproject/epub-mp3
每晚凌晨 2:30 由 launchd 自动运行

扫描版 PDF 流程：
  OCR 第1页 → 立刻保存 书名_p001.txt
  OCR 第2页 → 立刻保存 书名_p002.txt
  ...
  每满20页 → 合并生成 书名00.mp3
  断点续传：已有 txt 的页跳过 OCR，已有 mp3 的组跳过 TTS

文字版 PDF 流程：
  直接提取文字 → 按章节标题或每20页分组
  每组保存 TXT + 生成 MP3
"""

import os
import sys
import re
import site
import shutil
import time
import asyncio
import logging
from pathlib import Path
from datetime import datetime

# ── 配置 ──────────────────────────────────────────────
WATCH_DIR      = Path("/Volumes/public/coworkproject/epub-mp3")
DONE_DIR       = WATCH_DIR / "convertcomplete"
# OCR 中间文件（TXT）存本地，避免 NAS SMB 连接耗尽
LOCAL_CACHE    = Path.home() / "Library" / "Caches" / "epub-to-mp3"
VOICE          = "zh-CN-YunxiNeural"   # 中文男声
RATE           = "+60%"                 # 中文语速
EN_VOICE       = "en-US-GuyNeural"     # 英文男声，正常语速
GEMINI_KEY     = "AIzaSyCfIXUi5ZHKQcZHhoroz5M102lWXGW-Xag"
GEMINI_MODEL   = "gemini-2.5-flash-lite"
TEXT_THRESHOLD = 50   # 每页平均字符低于此值 → 扫描版
PAGES_PER_MP3  = 20   # 每组多少页合成一个 MP3

# ── macOS pip 路径修复 ──────────────────────────────────
_user_site = site.getusersitepackages()
for _p in (_user_site if isinstance(_user_site, list) else [_user_site]):
    if _p not in sys.path:
        sys.path.insert(0, _p)


# ── 日志 ───────────────────────────────────────────────
def setup_logging():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-8s %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler("/tmp/pdf_to_mp3.log", encoding="utf-8"),
        ],
    )


# ── 依赖检查 ───────────────────────────────────────────
def ensure_dependencies():
    deps = [
        ("pymupdf",      "fitz"),
        ("edge-tts",     "edge_tts"),
        ("google-genai", "google.genai"),
        ("Pillow",       "PIL"),
    ]
    missing = []
    for pkg, imp in deps:
        try:
            __import__(imp)
        except ImportError:
            missing.append(pkg)
    if missing:
        logging.error(f"缺少依赖，请运行：pip3 install {' '.join(missing)}")
        sys.exit(1)


# ── 文字提取（文字版 PDF） ─────────────────────────────
def extract_text_pages(pdf_path: Path) -> tuple:
    import fitz
    doc = fitz.open(str(pdf_path))
    total = len(doc)

    # 抽样前50页判断类型，避免对318页全部调用 get_text()
    sample_size = min(50, total)
    sample_texts = [doc[i].get_text() for i in range(sample_size)]
    doc.close()

    non_empty_sample = [p for p in sample_texts if p.strip()]
    if not non_empty_sample:
        # 抽样全为空 → 扫描版，返回空列表占位
        return [""] * total, True

    # 有效页面占比：若少于 30% 的抽样页有文字，视为扫描版
    # （处理 Anna's Archive / 超星 DuXiu 格式：书页是图片，仅元数据页有文字）
    text_ratio = len(non_empty_sample) / sample_size
    if text_ratio < 0.30:
        logging.info(f"  ℹ 抽样 {sample_size} 页中仅 {text_ratio:.0%} 有文字（疑似嵌入元数据的扫描版），强制走 OCR")
        return [""] * total, True

    avg_chars = sum(len(p) for p in non_empty_sample) / len(non_empty_sample)
    if avg_chars < TEXT_THRESHOLD:
        return [""] * total, True

    # 确认是文字版，读取全部页
    doc = fitz.open(str(pdf_path))
    pages = [page.get_text() for page in doc]
    doc.close()
    return pages, False


# ── 扫描版 OCR：每页识别后立刻保存 TXT ────────────────
def ocr_pages(pdf_path: Path, out_dir: Path, book_name: str) -> int:
    """
    每页 OCR 后立刻保存为 书名_p001.txt。
    已有 TXT 的页跳过，断点续传。
    返回总页数（内容在 TXT 文件里，合成时再读）。
    """
    import fitz
    import gc
    import resource
    from google import genai
    from PIL import Image
    import io

    # 提高文件描述符上限，避免大 PDF 处理时 Too many open files
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        target = 4096
        if hard != resource.RLIM_INFINITY:
            target = min(target, hard)
        if soft < target:
            resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
            logging.info(f"  📊 文件描述符限制: {soft} → {target}")
    except Exception:
        pass

    client = genai.Client(api_key=GEMINI_KEY)

    # 先用只读方式获取总页数，然后关闭
    _doc = fitz.open(str(pdf_path))
    total = len(_doc)
    _doc.close()

    # 一次性扫描目录，获取已缓存页集合（避免318次单独 stat 调用拖垮 NAS 连接）
    cached_stems = {p.stem for p in out_dir.glob(f"{book_name}_p*.txt")}
    cached = sum(1 for i in range(total)
                 if f"{book_name}_p{i:03d}" in cached_stems)
    if cached:
        logging.info(f"  📂 已缓存 {cached}/{total} 页，从断点继续…")

    logging.info(f"  📷 扫描版，共 {total} 页，Gemini OCR 识别中…")

    for i in range(total):
        txt_path = out_dir / f"{book_name}_p{i:03d}.txt"

        # 已有 TXT → 跳过，合成 MP3 时再读，避免 NAS 句柄积压
        if txt_path.stem in cached_stems:
            logging.info(f"  ✓ 第 {i+1}/{total} 页（已缓存）")
            continue

        logging.info(f"  OCR 第 {i+1}/{total} 页…")

        # 每页单独开关 PDF，NAS 断线时自动重试
        img_bytes = None
        for _open_try in range(5):
            try:
                doc = fitz.open(str(pdf_path))
                pix = doc[i].get_pixmap(dpi=200)
                img_bytes = pix.tobytes("png")
                del pix
                doc.close()
                del doc
                gc.collect()
                break
            except (FileNotFoundError, RuntimeError) as _e:
                logging.warning(f"  ⚠ PDF 暂时不可访问（{_e}），15秒后重试（{_open_try+1}/5）…")
                time.sleep(15)
        if img_bytes is None:
            logging.error(f"  ❌ 无法打开 PDF，跳过第 {i+1} 页")
            txt_path.write_text("", encoding="utf-8")
            continue

        img = Image.open(io.BytesIO(img_bytes))
        prompt = (
            "请识别这张图片中的正文内容，保持原有段落结构，只输出文字内容。"
            "忽略页眉（页面顶部的书名、章节名等重复性标题）和页脚（页面底部的页码、版权信息等）。"
            "不要添加任何说明或解释。"
        )

        page_text = ""
        for attempt in range(3):
            try:
                resp = client.models.generate_content(
                    model=GEMINI_MODEL,
                    contents=[prompt, img],
                )
                img.close()
                page_text = resp.text
                break
            except Exception as e:
                err_str = str(e)
                if "429" not in err_str:
                    logging.warning(f"  ⚠ OCR 第 {i+1} 页失败：{e}")
                    img.close()
                    break
                is_per_minute = "PerMinute" in err_str or "per_minute" in err_str.lower()
                is_per_day    = "PerDay"    in err_str or "per_day"    in err_str.lower()
                if is_per_day or (not is_per_minute and attempt >= 2):
                    logging.error(
                        f"  ❌ 今日配额已耗尽（已识别 {i} 页已保存为 TXT）。"
                        f"明天凌晨将自动继续。"
                    )
                    raise RuntimeError("DAILY_QUOTA_EXCEEDED")
                if attempt < 2:
                    wait = 60
                    m = re.search(r'retry in (\d+)', err_str)
                    if m:
                        wait = int(m.group(1)) + 5
                    wait = min(wait, 300)
                    logging.warning(f"  ⚠ 每分钟限速，等待 {wait} 秒后重试…")
                    time.sleep(wait)
                else:
                    logging.warning(f"  ⚠ OCR 第 {i+1} 页失败")
                    img.close()
                    break

        # 立刻保存（空页也保存，避免重复 OCR）
        txt_path.write_text(page_text, encoding="utf-8")
        logging.info(f"  📝 已保存 {txt_path.name}")

        time.sleep(2)   # 付费账号，间隔 2 秒已足够

    return total


# ── 文字清理 ───────────────────────────────────────────
def clean_text(text: str) -> str:
    text = re.sub(r'\[\d+\]', '', text)
    text = re.sub(r'[①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳]', '', text)
    text = re.sub(r'(?m)^\s*\d+\s*$', '', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


# ── 章节标题检测（文字版用） ────────────────────────────
CHAPTER_RE = re.compile(
    r'(?m)^[\s\u3000]*'
    r'(第\s*[〇零一二三四五六七八九十百千\d]+\s*[章节回部篇]'
    r'|[序前引][言章]|后\s*记|尾\s*声|附\s*录|Chapter\s+\d+)',
    re.IGNORECASE
)


def split_chapters(pages: list) -> list:
    full = "\n".join(pages)
    matches = list(CHAPTER_RE.finditer(full))
    if not matches:
        return [(f"第{i//PAGES_PER_MP3+1:02d}部分",
                 "\n".join(pages[i:i+PAGES_PER_MP3]))
                for i in range(0, len(pages), PAGES_PER_MP3)]
    chapters = []
    preface = full[:matches[0].start()].strip()
    if len(preface) > 50:
        chapters.append(("序言", preface))
    for i, m in enumerate(matches):
        end = matches[i+1].start() if i+1 < len(matches) else len(full)
        content = full[m.end():end].strip()
        if content:
            chapters.append((m.group().strip(), content))
    return chapters


# ── SSML 构建（中英混合语音） ──────────────────────────
# 英文片段：连续的英文字母单词，至少3个字符
_EN_SEG = re.compile(r'[A-Za-z][A-Za-z0-9 \'\,\.\!\?\-\(\)\"\:\;]*[A-Za-z0-9\.\!\?]|[A-Za-z]{3,}')


def _esc(s: str) -> str:
    return s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def build_ssml(text: str) -> str:
    """
    将中英混合文字构建为 SSML：
    - 中文片段：云希男声 +60% 语速
    - 英文片段：英文男声 正常语速
    若无英文则返回空字符串（直接用普通模式）
    """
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
        return ''  # 无英文，用普通模式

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


# ── TTS 并发合成 ───────────────────────────────────────
CONCURRENCY = 4


async def _tts_one(sem, text: str, mp3_path: Path, title: str) -> bool:
    import edge_tts
    async with sem:
        logging.info(f"  🔊 合成：{mp3_path.name}（{title}，{len(text)} 字）")
        try:
            ssml = build_ssml(text)
            if ssml:
                comm = edge_tts.Communicate(ssml, VOICE)
            else:
                comm = edge_tts.Communicate(text, VOICE, rate=RATE)
            await comm.save(str(mp3_path))
            return True
        except Exception as e:
            logging.error(f"  ❌ 合成失败：{mp3_path.name}：{e}")
            if mp3_path.exists():
                mp3_path.unlink()
            return False


async def _tts_all(tasks):
    sem = asyncio.Semaphore(CONCURRENCY)
    return await asyncio.gather(*[_tts_one(sem, t, p, ti) for t, p, ti in tasks])


# ── 处理单个 PDF ───────────────────────────────────────
def process_pdf(pdf_path: Path):
    import tempfile
    book_name = pdf_path.stem
    out_dir   = WATCH_DIR / book_name       # MP3 最终输出：NAS
    cache_dir = LOCAL_CACHE / book_name     # TXT 中间缓存：本地 Mac
    out_dir.mkdir(exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    logging.info(f"📖 开始处理：{book_name}（TXT缓存→本地，MP3→NAS）")

    # NAS 上的 PDF 复制到本地 /tmp，避免 SMB 抖动导致 fitz.open() 失败
    tmp_pdf = Path(tempfile.gettempdir()) / pdf_path.name
    logging.info(f"  📋 复制 PDF 到本地临时目录：{tmp_pdf}")
    shutil.copyfile(str(pdf_path), str(tmp_pdf))  # 只复制内容，不访问 NAS 元数据

    try:
        # ── 文字提取 / OCR ──────────────────────────────────
        pages, is_scanned = extract_text_pages(tmp_pdf)

        if is_scanned:
            # 扫描版：每页 OCR → TXT 保存到本地 cache_dir，返回总页数
            total_pages = ocr_pages(tmp_pdf, cache_dir, book_name)

            # 一次性获取已完成的 MP3（NAS）和已缓存的 TXT（本地）
            done_mp3s = {p.stem for p in out_dir.glob(f"{book_name}[0-9][0-9].mp3")}
            done_txts = {p.stem for p in cache_dir.glob(f"{book_name}_p*.txt")}

            # 收集待合成的 MP3 任务（每 PAGES_PER_MP3 页一组）
            tasks = []
            for g in range(0, total_pages, PAGES_PER_MP3):
                group_idx = g // PAGES_PER_MP3
                mp3_path  = out_dir / f"{book_name}{group_idx:02d}.mp3"

                if mp3_path.stem in done_mp3s:
                    logging.info(f"  ⏭ 跳过（已完成）：{mp3_path.name}")
                    continue

                # 从本地 cache_dir 读 TXT，不碰 NAS
                page_txts = [cache_dir / f"{book_name}_p{i:03d}.txt"
                             for i in range(g, min(g + PAGES_PER_MP3, total_pages))]
                if not all(p.stem in done_txts for p in page_txts):
                    logging.info(f"  ⏸ 第{group_idx:02d}组 OCR 未完成，跳过")
                    continue

                combined = clean_text("\n\n".join(
                    p.read_text(encoding="utf-8") for p in page_txts
                ))
                if len(combined) < 30:
                    continue

                title = f"第{group_idx+1:02d}部分（第{g+1}-{min(g+PAGES_PER_MP3, total_pages)}页）"
                tasks.append((combined, mp3_path, title))

        else:
            # 文字版：按章节标题或每20页分组，同时保存章节 TXT
            logging.info("  ✅ 文字版 PDF，直接提取文字")
            chapters = split_chapters(pages)
            logging.info(f"  共 {len(chapters)} 章节")

            tasks = []
            for i, (title, content) in enumerate(chapters):
                mp3_path = out_dir / f"{book_name}{i:02d}.mp3"
                txt_path = out_dir / f"{book_name}{i:02d}.txt"
                text = clean_text(content)
                if len(text) < 30:
                    continue
                if not txt_path.exists():
                    txt_path.write_text(f"【{title}】\n\n{text}", encoding="utf-8")
                    logging.info(f"  📝 已写 TXT：{txt_path.name}")
                if mp3_path.exists():
                    logging.info(f"  ⏭ 跳过（已完成）：{mp3_path.name}")
                    continue
                tasks.append((text, mp3_path, title))

        # ── 并发合成 MP3 ────────────────────────────────────
        if tasks:
            logging.info(f"  ⚡ 并发合成 {len(tasks)} 组（最多 {CONCURRENCY} 组同时进行）…")
            results = asyncio.run(_tts_all(tasks))
            if not all(results):
                logging.warning("  ⚠ 部分组合成失败，下次运行自动重试")
                return

        logging.info(f"✅ 完成：{book_name}")

        # ── 归档 ────────────────────────────────────────────
        DONE_DIR.mkdir(exist_ok=True)
        dest = DONE_DIR / pdf_path.name
        if dest.exists():
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            dest = DONE_DIR / f"{pdf_path.stem}_{ts}.pdf"

        shutil.copy2(str(pdf_path), str(dest))
        logging.info(f"📦 已复制到 convertcomplete/：{pdf_path.name}")

        try:
            pdf_path.unlink()
            logging.info(f"🗑 已删除原文件：{pdf_path.name}")
        except OSError:
            marker = pdf_path.with_suffix(pdf_path.suffix + ".done")
            marker.touch()
            logging.warning(f"  ⚠ 原文件无法删除，已创建标记 {marker.name}")

    finally:
        # 清理本地临时副本
        if tmp_pdf.exists():
            tmp_pdf.unlink()
            logging.info(f"  🧹 已删除临时副本：{tmp_pdf.name}")


# ── 主入口 ────────────────────────────────────────────
def main():
    setup_logging()
    ensure_dependencies()

    logging.info("=" * 50)
    logging.info(f"扫描目录：{WATCH_DIR}")

    if not WATCH_DIR.exists():
        logging.error(f"目录不存在或 NAS 未挂载：{WATCH_DIR}")
        sys.exit(1)

    all_pdfs = sorted(set(WATCH_DIR.glob("*.pdf")) | set(WATCH_DIR.glob("*.PDF")))
    pdf_files = [f for f in all_pdfs
                 if not f.name.startswith("._")               # 跳过 macOS 元数据隐藏文件
                 and not f.with_suffix(f.suffix + ".done").exists()]

    if not pdf_files:
        logging.info("未找到新的 PDF 文件，退出。")
        return

    logging.info(f"共找到 {len(pdf_files)} 个 PDF")
    for pdf_path in pdf_files:
        try:
            process_pdf(pdf_path)
        except RuntimeError as e:
            if str(e) == "DAILY_QUOTA_EXCEEDED":
                logging.info("今日配额耗尽，已保存进度，明天继续。")
                break  # 停止处理后续文件，明天继续
            logging.error(f"处理 {pdf_path.name} 时出错：{e}", exc_info=True)
        except Exception as e:
            logging.error(f"处理 {pdf_path.name} 时出错：{e}", exc_info=True)

    logging.info("本次扫描完成")
    logging.info("=" * 50)


if __name__ == "__main__":
    main()
