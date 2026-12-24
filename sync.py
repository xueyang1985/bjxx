#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
EasyTVbox 配置 + spider 自动同步脚本（v2）
-----------------------------------------
1. 拉取上游 easytv.jpg（TVBox 配置，内容是 JSON，后缀伪装成 jpg）
2. 解析顶层 spider（string 或 string 数组），逐个下载并校验 md5
3. 插件按内容 md5 存到 spider/<md5>.png，把配置里的 spider
   改写成本仓库地址（只改顶层字段，不碰 sites 里同名 key）
4. 清理旧 spider，只保留当前引用 + 最近 KEEP_SPIDERS 个
5. 仅在内容真正变化时写文件，便于 git 提交
6. 上游异常（非法 JSON / 无 sites / 站点数断崖式下降 / md5 不符）时
   一律中止，绝不覆盖本地可用配置

环境变量（均有默认值，GitHub Actions 里可覆盖）：
  UPSTREAM_URL     上游配置地址
  GITHUB_REPOSITORY owner/repo（Actions 自动注入）
  SYNC_BRANCH      目标分支，默认 main
  SPIDER_PREFIX    spider 对外访问前缀（到分支根，不带末尾斜杠）
  CONFIG_NAME      配置文件名，默认 easytv.jpg
  KEEP_SPIDERS     保留最近多少个 spider，默认 3
  ALLOW_SHRINK     设为 1 时，允许上游站点数大幅下降仍然提交
"""

import os
import re
import sys
import json
import time
import hashlib
import urllib.request
from pathlib import Path
from datetime import datetime, timezone

UPSTREAM = os.environ.get(
    "UPSTREAM_URL",
    "https://raw.githubusercontent.com/EasyXC/EasyTVbox/main/easytv.jpg",
)
REPO = os.environ.get("GITHUB_REPOSITORY", "xueyang1985/bjxx")
BRANCH = os.environ.get("SYNC_BRANCH", "main")
SPIDER_PREFIX = os.environ.get(
    "SPIDER_PREFIX",
    f"https://raw.githubusercontent.com/{REPO}/{BRANCH}",
).rstrip("/")
CONFIG_NAME = os.environ.get("CONFIG_NAME", "easytv.jpg")
KEEP_SPIDERS = int(os.environ.get("KEEP_SPIDERS", "3"))
ALLOW_SHRINK = os.environ.get("ALLOW_SHRINK", "0") == "1"
# 站点数跌到上次的多少比例以下就认为上游异常（默认 50%）
SHRINK_RATIO = float(os.environ.get("SHRINK_RATIO", "0.5"))

SPIDER_DIR = Path("spider")
UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)


class Md5Mismatch(RuntimeError):
    """上游 spider 校验失败。"""


def http_get(url, retries=3, timeout=90):
    """带重试的下载，返回 bytes。"""
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": UA, "Cache-Control": "no-cache"}
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as e:  # noqa: BLE001
            last = e
            print(f"[warn] 第 {i + 1}/{retries} 次下载失败: {url} -> {e}",
                  file=sys.stderr)
            time.sleep(3 * (i + 1))
    raise RuntimeError(f"下载失败: {url} -> {last}")


def parse_spider(value):
    """拆分 'url;md5;hash'，返回 (url, expect_md5)。"""
    if not isinstance(value, str):
        return None, None
    m = re.match(r"^(.*?);md5;([0-9a-fA-F]{32})\s*$", value.strip())
    if m:
        return m.group(1).strip(), m.group(2).lower()
    return value.strip(), None


# --------------------------------------------------------------------------
# 顶层键定位：纯文本扫描，保证只改 JSON 第一层的目标键，且保留上游排版
# --------------------------------------------------------------------------
def _skip_string(text, i):
    """i 指向起始引号，返回结束引号的下标。"""
    n = len(text)
    j = i + 1
    while j < n:
        if text[j] == "\\":
            j += 2
            continue
        if text[j] == '"':
            return j
        j += 1
    raise ValueError("字符串未闭合")


def _skip_value(text, i):
    """i 指向值的第一个非空白字符，返回该值结束后的下标。"""
    n = len(text)
    ch = text[i]
    if ch == '"':
        return _skip_string(text, i) + 1
    if ch in "{[":
        depth = 0
        while i < n:
            ch = text[i]
            if ch == '"':
                i = _skip_string(text, i) + 1
                continue
            if ch in "{[":
                depth += 1
            elif ch in "}]":
                depth -= 1
                if depth == 0:
                    return i + 1
            i += 1
        raise ValueError("对象/数组未闭合")
    while i < n and text[i] not in ",}] \t\r\n":
        i += 1
    return i


def find_top_level_span(text, key):
    """返回顶层键 key 对应“值”的 (start, end) 下标，找不到返回 None。"""
    n = len(text)
    i = 0
    depth = 0
    while i < n:
        ch = text[i]
        if ch == '"':
            end = _skip_string(text, i)
            raw = text[i + 1:end]
            k = end + 1
            while k < n and text[k] in " \t\r\n":
                k += 1
            if depth == 1 and k < n and text[k] == ":":
                try:
                    name = json.loads('"' + raw + '"')
                except Exception:  # noqa: BLE001
                    name = None
                if name == key:
                    v = k + 1
                    while v < n and text[v] in " \t\r\n":
                        v += 1
                    return v, _skip_value(text, v)
            i = end + 1
            continue
        if ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
        i += 1
    return None


def rewrite_top_level(text, key, new_value):
    """把顶层键 key 的值替换为 JSON 序列化后的 new_value。"""
    span = find_top_level_span(text, key)
    if span is None:
        return None
    start, end = span
    payload = json.dumps(new_value, ensure_ascii=False, separators=(",", ""))
    return text[:start] + payload + text[end:], text[start:end]


def mirror_spider(raw_value):
    """下载并落盘上游 spider，返回本仓库的新值（string / list / None）。"""
    values = raw_value if isinstance(raw_value, list) else [raw_value]
    new_values, md5s = [], []

    for item in values:
        url, expect_md5 = parse_spider(item)
        if not url:
            print(f"[warn] 跳过无效 spider 项: {item!r}", file=sys.stderr)
            continue
        print(f"[info] 上游 spider: {url}")
        data = http_get(url)
        actual = hashlib.md5(data).hexdigest()
        print(f"[info]  大小={len(data)} 字节 md5={actual}")

        if expect_md5 and expect_md5 != actual:
            raise Md5Mismatch(
                f"md5 不一致！上游声明 {expect_md5}，实际 {actual}。"
                f"可能下载不完整或被篡改，中止且不覆盖本地配置。"
            )

        fname = f"{actual}.png"
        fpath = SPIDER_DIR / fname
        if not fpath.exists() or hashlib.md5(fpath.read_bytes()).hexdigest() != actual:
            fpath.write_bytes(data)
            print(f"[info]  写入 spider/{fname}")
        else:
            print(f"[info]  spider/{fname} 已存在且完整，跳过")

        new_values.append(f"{SPIDER_PREFIX}/spider/{fname};md5;{actual}")
        md5s.append(actual)

    if not new_values:
        raise Md5Mismatch("上游 spider 全部无效，中止。")
    return (new_values if isinstance(raw_value, list) else new_values[0]), md5s


def cleanup_old_spiders(keep_md5):
    """只保留当前引用 + 最近 KEEP_SPIDERS 个 png。"""
    if not SPIDER_DIR.exists():
        return
    files = [p for p in SPIDER_DIR.glob("*.png") if p.is_file()]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    keep = {f"{m}.png" for m in keep_md5}
    for i, p in enumerate(files):
        if p.name in keep or i < KEEP_SPIDERS:
            continue
        try:
            p.unlink()
            print(f"[info] 清理旧 spider: {p.name}")
        except OSError as e:  # noqa: PERF203
            print(f"[warn] 删除失败 {p}: {e}", file=sys.stderr)


def main():
    SPIDER_DIR.mkdir(exist_ok=True)
    cfg_path = Path(CONFIG_NAME)

    print(f"[info] 上游配置: {UPSTREAM}")
    raw = http_get(UPSTREAM)
    text = raw.decode("utf-8")
    try:
        cfg = json.loads(text)
    except Exception as e:  # noqa: BLE001
        print(f"[error] 上游不是合法 JSON，中止且不覆盖本地: {e}", file=sys.stderr)
        return 2
    if not isinstance(cfg, dict):
        print("[error] 上游 JSON 顶层不是对象，中止。", file=sys.stderr)
        return 2

    sites = cfg.get("sites")
    if not isinstance(sites, list) or not sites:
        print("[error] 上游没有 sites 或为空，判定异常，中止。", file=sys.stderr)
        return 2
    print(f"[info] 上游站点数: {len(sites)}")

    # 站点数断崖式下降保护
    if cfg_path.exists() and not ALLOW_SHRINK:
        try:
            old = json.loads(cfg_path.read_text(encoding="utf-8"))
            old_n = len(old.get("sites") or [])
            if old_n and len(sites) < old_n * SHRINK_RATIO:
                print(
                    f"[error] 上游站点数从 {old_n} 掉到 {len(sites)}"
                    f"（< {SHRINK_RATIO:.0%}），疑似上游异常，中止。"
                    f"确认无误可设 ALLOW_SHRINK=1 重跑。",
                    file=sys.stderr,
                )
                return 4
        except Exception as e:  # noqa: BLE001
            print(f"[warn] 读取本地旧配置失败，跳过对比: {e}", file=sys.stderr)

    spider = cfg.get("spider")
    new_spider, md5s, new_text = None, [], text

    if isinstance(spider, (str, list)) and spider:
        # list 里可能有非字符串项，先粗暴校验
        if isinstance(spider, list) and not all(isinstance(x, str) for x in spider):
            print("[warn] spider 数组含非字符串项，保留原字段不改写。",
                  file=sys.stderr)
        else:
            try:
                new_spider, md5s = mirror_spider(spider)
            except Md5Mismatch as e:
                print(f"[error] {e}", file=sys.stderr)
                return 3
            if new_spider and new_spider != spider:
                rewritten = rewrite_top_level(text, "spider", new_spider)
                if rewritten is None:
                    cfg["spider"] = new_spider
                    rewritten = json.dumps(cfg, ensure_ascii=False, indent=2)
                    print("[warn] 未定位到顶层 spider，已用 JSON 重排方式改写。")
                else:
                    rewritten, _ = rewritten
                json.loads(rewritten)  # 改写后必须仍是合法 JSON
                new_text = rewritten
                print(f"[info] spider 已改写为: {new_spider}")
    else:
        print("[warn] 配置中没有可用的 spider 字段。", file=sys.stderr)

    old_text = cfg_path.read_text(encoding="utf-8") if cfg_path.exists() else None
    if old_text != new_text:
        cfg_path.write_text(new_text, encoding="utf-8", newline="\n")
        print(f"[info] 已更新 {CONFIG_NAME}")
    else:
        print(f"[info] {CONFIG_NAME} 无变化")

    cleanup_old_spiders(md5s)

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    print(f"[done] {ts} 同步完成。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
