#!/usr/bin/env bash
# 一键同步上游配置 + 自动重算 spider.jar 的 md5 指纹
# 用法：./sync.sh        正常同步
#       ./sync.sh --check  只校验不下载
set -euo pipefail

SRC="${SRC:-https://qist.wyfc.qzz.io/xiaosa}"
UA="okhttp/3.15"
cd "$(dirname "$0")"

JLIST="SEJY XXKT GZKT CZKT ky4kbgq7b273"

check_only=0
[ "${1:-}" = "--check" ] && check_only=1

if [ "$check_only" = "1" ]; then
  echo "== 校验模式 =="
  need=0
  for f in api.json spider.jar; do
    [ -f "$f" ] || { echo "缺失: $f"; need=1; }
  done
  for f in $JLIST; do
    [ -f "json/$f.json" ] || { echo "缺失: json/$f.json"; need=1; }
  done
  [ -f "py/世界听书.py" ] || { echo "缺失: py/世界听书.py"; need=1; }
  [ "$need" = "1" ] && exit 1

  real=$(md5sum spider.jar | cut -d' ' -f1)
  declared=$(python3 -c "import json,sys;print(json.load(open('api.json'))['spider'].split('md5;')[-1])")
  echo "实际 md5 : $real"
  echo "配置 md5 : $declared"
  [ "$real" = "$declared" ] && echo "✅ 一致" || { echo "❌ 不一致，请重跑 ./sync.sh"; exit 1; }
  python3 -c "import json;d=json.load(open('api.json'));print(f'✅ JSON 解析正常，站点数 {len(d[\"sites\"])}')"
  exit 0
fi

echo "== 下载上游 =="
curl -fsSL --max-time 60 -H "User-Agent: $UA" -o api.json.new "$SRC/api.json"
curl -fsSL --max-time 120 -H "User-Agent: $UA" -o spider.jar.new "$SRC/spider.jar"
for f in $JLIST; do
  curl -fsSL --max-time 60 -H "User-Agent: $UA" -o "json/$f.json.new" "$SRC/json/$f.json"
done
curl -fsSL --max-time 60 -H "User-Agent: $UA" -o "py/世界听书.py.new" "$SRC/py/%E4%B8%96%E7%95%8C%E5%90%AC%E4%B9%A6.py"

echo "== 校验 jar 完整性 =="
unzip -t spider.jar.new > /dev/null
echo "   zip 结构 OK"

echo "== 重算 md5 并写回 api.json =="
newmd5=$(md5sum spider.jar.new | cut -d' ' -f1)
python3 - "$newmd5" <<'PY'
import json, re, sys
md5 = sys.argv[1]
text = open('api.json.new', encoding='utf-8').read()
new = re.sub(r'("spider"\s*:\s*")([^"]*)(")',
             lambda m: m.group(1) + './spider.jar;md5;' + md5 + m.group(3),
             text, count=1)
json.loads(new)                       # 结构自检，不通过就抛异常不动原文件
open('api.json.new', 'w', encoding='utf-8').write(new)
print(f"   spider -> ./spider.jar;md5;{md5}")
PY

echo "== 落盘 =="
mv -f api.json.new    api.json
mv -f spider.jar.new  spider.jar
for f in $JLIST; do mv -f "json/$f.json.new" "json/$f.json"; done
mv -f "py/世界听书.py.new" "py/世界听书.py"

./sync.sh --check
echo
echo "完成。记得 git add -A && git commit -m 'sync config' && git push"
