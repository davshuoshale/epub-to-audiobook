#!/bin/bash

TOKEN="${GITHUB_TOKEN:-请在此填入你的Token}"
USERNAME="davshuoshale"
REPO="epub-to-audiobook"
DIR="$HOME/Documents/Cowork/epub转有声书"

echo "=== 第一步：在 GitHub 创建仓库 ==="
curl -s -X POST https://api.github.com/user/repos \
  -H "Authorization: token $TOKEN" \
  -H "Accept: application/vnd.github.v3+json" \
  -d "{\"name\":\"$REPO\",\"description\":\"自动将 EPUB/PDF 转换为按章节分割的 MP3 有声书\",\"private\":false}" \
  | python3 -c "import sys,json; r=json.load(sys.stdin); print('仓库创建成功：', r.get('html_url','')) if 'html_url' in r else print('提示：', r.get('message',''))"

echo ""
echo "=== 第二步：本地提交 ==="
cd "$DIR"

# 清除残留锁文件
rm -f .git/index.lock 2>/dev/null

git add .
git commit -m "Initial commit: EPUB/PDF 转有声书脚本 + launchd 定时任务配置"

echo ""
echo "=== 第三步：推送到 GitHub ==="
git remote remove origin 2>/dev/null
git remote add origin "https://$USERNAME:$TOKEN@github.com/$USERNAME/$REPO.git"
git push -u origin main

echo ""
echo "=== 完成！==="
echo "仓库地址：https://github.com/$USERNAME/$REPO"
