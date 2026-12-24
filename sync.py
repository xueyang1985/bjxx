#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
EasyTVbox 配置 + 依赖全量自有化同步脚本（v3）
--------------------------------------------
1. 拉取上游 easytv.jpg（TVBox 配置，内容是 JSON，后缀伪装成 jpg）
2. 解析顶层 spider（string 或 string 数组），逐个下载并校验 md5
3. 插件按内容 md5 存到 spider/<md5>.png，配置里的 spider 改写成本仓库地址
4. 【v3 新增】把配置里所有引用 EasyXC/EasyTVbox 的资源
   （js/*.js、py/*.py、lib/*.js、json/*.json、api/tv.png 等）整份镜像到
   EasyTVbox/<原相对路径>，并把配置里这些地址改成本仓库地址。
   这样上游删库/改名后，本接口的站点与直播仍能正常工作。
5. 清理旧 spider 与已不再引用的镜像文件
6. 仅在内容真正变化时写文件；写前校验：配置必须仍是合法 JSON、
   sites 非空、且不再残留任何 EasyXC/EasyTVbox 引用，否则中止不覆盖

环境变量（均有默认值，GitHub Actions 里可覆盖）：
  UPSTREAM_URL     上游配置地址
  GITHUB_REPOSITORY owner/repo（Actions 自动注入）
  SYNC_BRANCH      目标分支，默认 main
  SPIDER_PREFIX    spider / 镜像资源对外访问前缀（到分支根，不带末尾斜杠）
  CONFIG_NAME      配置文件名，默认 easytv.jpg
  KEEP_SPIDERS     保留最近多少个 spider，默认 3
  ALLOW_SHRINK     设为 1 时，允许上游站点数大幅下降仍然提交
  SHRINK_RATIO     站点数暴跌阈值，默认 0.5
"""

import os
import re
import sys
import json
import time
import hashlib
import urllib.request
from urllib.parse import quote, urlsplit, urlunsplit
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
SHRINK_RATIO = float(os.environ.get("SHRINK_RATIO", "0.5"))

SPIDER_DIR = Path("spider")
MIRROR_DIR = Path("EasyTVbox")
HEARTBEAT_NAME = "heartbeat.txt"
# GitHub 会停用连续 60 天无活动的仓库的定时工作流，
# 所以超过 HEARTBEAT_DAYS 天没有内容变化就写一次心跳，制造一次提交。
HEARTBEAT_DAYS = int(os.environ.get("HEARTBEAT_DAYS", "30"))

# 上游资源地址：允许带 gh-proxy / ghfast 之类前缀，也允许直连 raw
UPSTREAM_REF_RE = re.compile(
    r"^(?:https?://[^/\"'\s]+/)?"
    r"https?://raw\.githubusercontent\.com/EasyXC/EasyTVbox/(?:main|master)/(.+?)\s*$"
)
REMAIN_RE = re.compile(r"EasyXC/EasyTVbox")

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)


class Md5Mismatch(RuntimeError):
    """上游 spider 校验失败。"""


class MirrorFailed(RuntimeError):
    """上游依赖文件下载失败。"""


def encode_url(url):
    """把路径/查询里的中文等非 ASCII 字符转成百分号编码（已编码的 % 不重复编码）。"""
    parts = urlsplit(url)
    path = quote(parts.path, safe="/%:@&=+$,~!*'()")
    query = quote(parts.query, safe="=&%+:/?@~!*'(),")
    return urlunsplit((parts.scheme, parts.netloc, path, query, ""))


def http_get(url, retries=3, timeout=90):
    """带重试的下载，返回 bytes。"""
    url = encode_url(url)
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
    raise MirrorFailed(f"下载失败: {url} -> {last}")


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
    """把顶层键 key 的值替换为 JSON 序列化后的新值，返回 (新文本, 旧片段)。"""
    span = find_top_level_span(text, key)
    if span is None:
        return None
    start, end = span
    payload = json.dumps(new_value, ensure_ascii=False, separators=(",", ""))
    return text[:start] + payload + text[end:], text[start:end]


# --------------------------------------------------------------------------
# 上游依赖文件镜像
# --------------------------------------------------------------------------
def walk_strings(node, out):
    """递归收集 JSON 里所有字符串。"""
    if isinstance(node, dict):
        for v in node.values():
            walk_strings(v, out)
    elif isinstance(node, list):
        for v in node:
            walk_strings(v, out)
    elif isinstance(node, str):
        out.append(node)


def collect_refs(cfg):
    """返回 {原字符串: 相对路径}，只保留指向上游仓库的资源。"""
    strings = []
    walk_strings(cfg, strings)
    refs = {}
    for s in strings:
        m = UPSTREAM_REF_RE.match(s.strip())
        if not m:
            continue
        rel = m.group(1).strip()
        parts = Path(rel).parts
        if not parts or any(p in ("..", "") for p in parts) or Path(rel).is_absolute():
            print(f"[warn] 跳过可疑路径: {rel!r}", file=sys.stderr)
            continue
        refs[s] = rel
    return refs


def mirror_assets(refs):
    """下载所有上游依赖，写入 EasyTVbox/<rel>，返回 {rel: 字节数}。"""
    done = {}
    for old, rel in sorted(refs.items(), key=lambda kv: kv[1]):
        # 原地址可能带代理前缀，取其中真正的 raw 地址下载
        raw = old.strip()
        idx = raw.find("https://raw.githubusercontent.com/")
        if idx > 0:
            raw = raw[idx:]
        try:
            data = http_get(raw)
        except MirrorFailed as e:
            raise MirrorFailed(f"{rel} 下载失败: {e}") from e
        dest = MIRROR_DIR / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists() or dest.read_bytes() != data:
            dest.write_bytes(data)
            print(f"[info] 镜像 {rel} ({len(data)} 字节)")
        done[rel] = len(data)
    print(f"[info] 镜像文件共 {len(done)} 个")
    return done


def cleanup_mirror(keep):
    """删除配置已不再引用的镜像文件，并清理空目录。"""
    if not MIRROR_DIR.exists():
        return
    for p in sorted(MIRROR_DIR.rglob("*"), reverse=True):
        if p.is_file():
            rel = p.relative_to(MIRROR_DIR).as_posix()
            if rel not in keep:
                try:
                    p.unlink()
                    print(f"[info] 清理镜像 {rel}")
                except OSError as e:  # noqa: PERF203
                    print(f"[warn] 删除失败 {p}: {e}", file=sys.stderr)
    for d in sorted([x for x in MIRROR_DIR.rglob("*") if x.is_dir()], reverse=True):
        try:
            if not any(d.iterdir()):
                d.rmdir()
        except OSError:
            pass


def mirror_spider(raw_value):
    """下载并落盘上游 spider，返回本仓库的新值（string / list）与 md5 列表。"""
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

    # ---- 1) spider ----
    spider = cfg.get("spider")
    new_spider, md5s = None, []
    if isinstance(spider, (str, list)) and spider:
        if isinstance(spider, list) and not all(isinstance(x, str) for x in spider):
            print("[warn] spider 数组含非字符串项，保留原字段不改写。",
                  file=sys.stderr)
        else:
            try:
                new_spider, md5s = mirror_spider(spider)
            except (Md5Mismatch, MirrorFailed) as e:
                print(f"[error] {e}", file=sys.stderr)
                return 3

    # ---- 2) 上游依赖镜像（js/py/lib/json/api 等）----
    refs = collect_refs(cfg)
    keep_assets = {}
    if refs:
        # spider 里的旧地址不属于镜像范围（它已单独处理）
        try:
            keep_assets = mirror_assets(refs)
        except MirrorFailed as e:
            print(f"[error] {e}\n[error] 有依赖下载失败，中止且不覆盖本地配置。",
                  file=sys.stderr)
            return 5
    else:
        print("[info] 配置里没有指向 EasyXC/EasyTVbox 的资源（或已全部自有化）")

    # ---- 3) 改写配置文本 ----
    new_text = text
    if new_spider and new_spider != spider:
        rewritten = rewrite_top_level(new_text, "spider", new_spider)
        if rewritten is None:
            cfg["spider"] = new_spider
            rewritten = json.dumps(cfg, ensure_ascii=False, indent=2)
            print("[warn] 未定位到顶层 spider，已用 JSON 重排方式改写。")
        else:
            rewritten, _ = rewritten
        new_text = rewritten
        print(f"[info] spider 已改写为: {new_spider}")

    replaced_total = 0
    for old, rel in sorted(refs.items(), key=lambda kv: kv[1]):
        new_url = f"{SPIDER_PREFIX}/{MIRROR_DIR.as_posix()}/{rel}"
        cnt = new_text.count(old)
        if cnt:
            new_text = new_text.replace(old, new_url)
            replaced_total += cnt
        else:
            print(f"[warn] 配置文本里没找到原地址，跳过改写: {rel}", file=sys.stderr)
    if refs:
        print(f"[info] 已改写 {replaced_total} 处上游资源地址 -> {SPIDER_PREFIX}/"
              f"{MIRROR_DIR.as_posix()}/")

    # ---- 4) 出口校验：必须合法 JSON 且不再残留上游引用 ----
    try:
        json.loads(new_text)
    except Exception as e:  # noqa: BLE001
        print(f"[error] 改写后不是合法 JSON，中止: {e}", file=sys.stderr)
        return 2
    if REMAIN_RE.search(new_text):
        left = sorted(set(REMAIN_RE.findall(new_text)))
        print(f"[error] 配置里仍残留 {len(left)} 处上游引用，中止不覆盖。",
              file=sys.stderr)
        for line in new_text.splitlines():
            if REMAIN_RE.search(line):
                print(f"        {line.strip()[:160]}", file=sys.stderr)
        return 6

    # ---- 5) 落盘（统一 LF，避免 CRLF 造成“假变化”）----
    new_text = new_text.replace("\r\n", "\n")
    old_text = (
        cfg_path.read_bytes().decode("utf-8") if cfg_path.exists() else None
    )
    if old_text != new_text:
        cfg_path.write_text(new_text, encoding="utf-8", newline="\n")
        print(f"[info] 已更新 {CONFIG_NAME}")
    else:
        print(f"[info] {CONFIG_NAME} 无变化")

    cleanup_old_spiders(md5s)
    cleanup_mirror(set(keep_assets))

    # ---- 6) 保活心跳 ----
    # GitHub 对连续 60 天无活动的仓库会停用 schedule，
    # 所以超过 HEARTBEAT_DAYS 天没产生过提交时，主动写一次心跳文件。
    if HEARTBEAT_DAYS > 0:
        hb = Path(HEARTBEAT_NAME)
        now = datetime.now(timezone.utc)
        last = None
        if hb.exists():
            try:
                last = datetime.strptime(
                    hb.read_text(encoding="utf-8").strip().split("\n")[0],
                    "%Y-%m-%dT%H:%M:%SZ",
                ).replace(tzinfo=timezone.utc)
            except Exception:  # noqa: BLE001
                last = None
        gap = 9999 if last is None else (now - last).days
        if gap >= HEARTBEAT_DAYS:
            hb.write_text(
                now.strftime("%Y-%m-%dT%H:%M:%SZ")
                + f"\nsites={len(sites)} mirrors={len(keep_assets)}"
                + f" spider={','.join(md5s) or 'none'}\n",
                encoding="utf-8",
                newline="\n",
            )
            print(f"[info] 已写入保活心跳（距上次 {gap} 天 >= {HEARTBEAT_DAYS} 天）")
        else:
            print(f"[info] 保活心跳无需更新（距上次 {gap} 天 < {HEARTBEAT_DAYS} 天）")

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    print(f"[done] {ts} 同步完成。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
