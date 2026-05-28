#!/bin/bash
# EPUB / PDF 转有声书 — 一键安装脚本
# 在终端运行：bash ~/Documents/Cowork/epub转有声书/安装.sh

set -e

SCRIPT_DIR="$HOME/Documents/Cowork/epub转有声书"
PLIST_EPUB="com.larry.epub-to-mp3.plist"
PLIST_PDF="com.larry.pdf-to-mp3.plist"
LAUNCH_AGENTS="$HOME/Library/LaunchAgents"
EXEC_DIR="$HOME/Library/Scripts/epub-to-mp3"   # TCC 保护区之外
PYTHON_FDA="/usr/local/bin/python3-epub"        # 有 FDA 权限的 python3 副本

echo "=================================================="
echo "  EPUB / PDF 转有声书 自动化安装"
echo "=================================================="

# 1. 准备有 FDA 权限的 Python 副本
echo ""
echo "▶ 准备 Python 可执行文件 …"
REAL_PYTHON=$(python3 -c "import os,sys;print(os.path.realpath(sys.executable))")
PYTHON_FRAMEWORK_LIB=$(dirname "$REAL_PYTHON")/../Python3
PYTHON_FRAMEWORK_ABS=$(python3 -c "import os;print(os.path.realpath('$PYTHON_FRAMEWORK_LIB'))")
NEED_PATCH=0

if [ ! -f "$PYTHON_FDA" ]; then
    NEED_PATCH=1
    echo "  需要 sudo 权限来复制 python3 到 /usr/local/bin/"
    sudo mkdir -p /usr/local/bin
    sudo cp "$REAL_PYTHON" "$PYTHON_FDA"
    sudo chmod +x "$PYTHON_FDA"
    echo "  ✓ 已复制"
elif ! "$PYTHON_FDA" -c "print('ok')" >/dev/null 2>&1; then
    # 文件存在但无法运行（可能 dyld 路径坏了），重新复制
    NEED_PATCH=1
    echo "  python3-epub 无法运行，重新复制修复 …"
    sudo cp "$REAL_PYTHON" "$PYTHON_FDA"
    sudo chmod +x "$PYTHON_FDA"
    echo "  ✓ 已重新复制"
else
    echo "  ✓ $PYTHON_FDA 已存在且可运行"
fi

if [ "$NEED_PATCH" -eq 1 ]; then
    # 修复 dyld 库引用：相对路径 → 绝对路径
    sudo install_name_tool -change \
        "@executable_path/../Python3" \
        "$PYTHON_FRAMEWORK_ABS" \
        "$PYTHON_FDA" 2>/dev/null || true
    sudo codesign --force --sign - "$PYTHON_FDA"
    echo "  ✓ 已修复库路径并重新签名"

    # 验证
    if "$PYTHON_FDA" -c "print('ok')" >/dev/null 2>&1; then
        echo "  ✓ python3-epub 验证通过"
    else
        echo "  ❌ python3-epub 仍无法运行，请检查"
        exit 1
    fi

    # 首次创建时提示授权 FDA
    if ! "$PYTHON_FDA" -c "from pathlib import Path; list(Path('/Volumes').iterdir())" >/dev/null 2>&1; then
        echo ""
        echo "  ⚠ 重要：请手动授权「完全磁盘访问权限」："
        echo "    1. 系统设置 → 隐私与安全性 → 完全磁盘访问"
        echo "    2. 点 + → Cmd+Shift+G → 输入 /usr/local/bin/"
        echo "    3. 选择 python3-epub → 打开 → 确认开关打开"
        echo ""
        read -p "  授权完成后按回车继续 …"
    fi
fi

# 2. 安装 Python 依赖
echo ""
echo "▶ 安装 Python 依赖（edge-tts / pymupdf / google-generativeai / Pillow）…"
pip3 install edge-tts pymupdf google-genai Pillow -q \
    && echo "  ✓ 依赖安装完成" || {
    echo "  ⚠ pip3 失败，尝试加 --break-system-packages …"
    pip3 install edge-tts pymupdf google-genai Pillow -q --break-system-packages \
        && echo "  ✓ 完成"
}

# 3. 检查 NAS 目录
NAS_DIR="/Volumes/public/coworkproject/epub-mp3"
if [ -d "$NAS_DIR" ]; then
    echo ""
    echo "▶ NAS 目录已存在：$NAS_DIR"
else
    echo ""
    echo "⚠ NAS 目录不存在：$NAS_DIR"
    echo "  请确认 NAS 已挂载后重新运行安装脚本。"
fi

# 4. 把脚本部署到 TCC 保护区之外
echo ""
echo "▶ 部署脚本到 ~/Library/Scripts/epub-to-mp3/ …"
mkdir -p "$EXEC_DIR"
cp "$SCRIPT_DIR/epub_to_mp3.py" "$EXEC_DIR/"
cp "$SCRIPT_DIR/pdf_to_mp3.py"  "$EXEC_DIR/"
echo "  ✓ 脚本已部署"

# 5. 注册 launchd 定时任务（EPUB）
echo ""
echo "▶ 注册 EPUB 每日凌晨 2:00 定时任务 …"
mkdir -p "$LAUNCH_AGENTS"
# 动态生成 plist，脚本路径指向 EXEC_DIR
sed "s|$SCRIPT_DIR|$EXEC_DIR|g" "$SCRIPT_DIR/$PLIST_EPUB" > "$LAUNCH_AGENTS/$PLIST_EPUB"
# 用现代 API：bootout 移除旧任务，bootstrap 重新注册
launchctl bootout gui/$(id -u) "$LAUNCH_AGENTS/$PLIST_EPUB" 2>/dev/null || true
launchctl bootstrap gui/$(id -u) "$LAUNCH_AGENTS/$PLIST_EPUB"
echo "  ✓ EPUB 定时任务注册完成"

# 6. 注册 launchd 定时任务（PDF）
echo ""
echo "▶ 注册 PDF 每日凌晨 2:30 定时任务 …"
sed "s|$SCRIPT_DIR|$EXEC_DIR|g" "$SCRIPT_DIR/$PLIST_PDF" > "$LAUNCH_AGENTS/$PLIST_PDF"
launchctl bootout gui/$(id -u) "$LAUNCH_AGENTS/$PLIST_PDF" 2>/dev/null || true
launchctl bootstrap gui/$(id -u) "$LAUNCH_AGENTS/$PLIST_PDF"
echo "  ✓ PDF 定时任务注册完成"

# 7. 验证
echo ""
echo "▶ 验证任务状态 …"
launchctl list | grep "epub-to-mp3\|pdf-to-mp3" || echo "  ℹ 任务已注册，凌晨首次运行"

# 8. 快速测试 FDA 权限
echo ""
echo "▶ 测试 NAS 目录访问权限 …"
EPUB_COUNT=$("$PYTHON_FDA" -c "from pathlib import Path; print(len(list(Path('$NAS_DIR').glob('*.epub'))))" 2>/dev/null || echo "FAIL")
if [ "$EPUB_COUNT" = "FAIL" ]; then
    echo "  ❌ python3-epub 无法运行，请检查 FDA 授权"
else
    echo "  ✓ python3-epub 在 NAS 上找到 $EPUB_COUNT 个 EPUB 文件"
fi

echo ""
echo "=================================================="
echo "✅ 安装完成！"
echo ""
echo "  监控目录：$NAS_DIR"
echo "  EPUB 运行时间：每天凌晨 2:00"
echo "  PDF  运行时间：每天凌晨 2:30"
echo "  日志位置：  ~/Library/Logs/epub_to_mp3.log"
echo "              ~/Library/Logs/pdf_to_mp3.log"
echo ""
echo "  立即测试（模拟 launchd 执行）："
echo "  launchctl kickstart -p gui/\$(id -u)/com.larry.epub-to-mp3"
echo "  tail -f ~/Library/Logs/epub_to_mp3.log"
echo "=================================================="
