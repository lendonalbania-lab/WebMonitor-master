#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WebMonitor x GitHub Actions 单次检查运行器
==========================================

WebMonitor(https://github.com/LogicJake/WebMonitor) 本身是一个常驻的 Django + APScheduler
应用。GitHub Actions 的运行环境是无状态的、按 cron 触发的，因此这里把 WebMonitor 的
核心思路抽出来做成了一个「一次执行、状态落盘」的 runner：

* 复用 WebMonitor 的「元素选择器」语法（xpath / css，字段名: 选择器）
* 复用 WebMonitor 的监控规则引擎 task/utils/rule.py（-contain / -without / -more ...）
* 支持 WebMonitor 的 RSS 监控（feedparser）+ 网页列表 / 单值监控
* 通知支持 GitHub Issue、钉钉机器人、通用 Webhook（沿用 WebMonitor「自定义通知」的思路）

状态（已见过的条目）保存在 `.monitor_state/<id>.json`，由 workflow 在内容变化时提交回仓库，
下一次运行读取该文件完成增量比对。

支持三种 mode：
    list   —— 从网页解析条目列表，按 key 字段增量比对（适用于搜索结果页、列表页）
    single —— 网页取单个值，配合 rule 规则引擎（与 WebMonitor 后台任务一致）
    rss    —— 解析 RSS/Atom，按条目 id 增量比对；可配置 fallback 回退数据源

用法：
    python scripts/action_monitor.py --config monitor/szhgh_tianjin.yml
    python scripts/action_monitor.py --config monitor/szhgh_tianjin.yml --dry-run
    python scripts/action_monitor.py --config monitor/szhgh_tianjin.yml --notify-first-run
"""
import argparse
import base64
import calendar
import difflib
import hashlib
import hmac
import json
import logging
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
import yaml
from parsel import Selector

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 复用 WebMonitor 原生规则引擎（纯 Python 实现，不依赖 Django）
from task.utils.rule import is_changed  # noqa: E402

CST = timezone(timedelta(hours=8))
logger = logging.getLogger("webmonitor-action")


# --------------------------------------------------------------------------- #
# 配置与抓取
# --------------------------------------------------------------------------- #
SUPPORTED_MODES = ("list", "single", "rss", "page", "links", "auto")


def _slug(text):
    """把任意文本压成适合做文件名/id 的片段。"""
    s = re.sub(r"[^0-9A-Za-z]+", "-", str(text or "")).strip("-").lower()
    return s or "task"


def _apply_defaults(cfg, default_id):
    """校验单个任务配置并补齐默认值（原地修改并返回）。"""
    if not cfg.get("url"):
        raise ValueError("配置缺少 url")
    mode = cfg.get("mode", "list")
    if mode == "list":
        if not cfg.get("item_selector") or not cfg.get("fields"):
            raise ValueError("list 模式需要配置 item_selector 与 fields")
    elif mode == "single":
        if not cfg.get("selector"):
            raise ValueError("single 模式需要配置 selector")
    elif mode in ("rss", "page", "links", "auto"):
        pass
    else:
        raise ValueError("不支持的 mode: {}（可用：{}）".format(mode, "/".join(SUPPORTED_MODES)))
    cfg.setdefault("id", default_id)
    cfg.setdefault("name", cfg["id"])
    cfg.setdefault("timeout", 20)
    cfg.setdefault("retries", 3)
    cfg.setdefault("require", 1)
    cfg.setdefault("max_seen", 500)
    cfg.setdefault("state_file", ".monitor_state/{}.json".format(cfg["id"]))
    cfg.setdefault("key", "id" if mode == "rss" else "url")
    if mode == "page":
        cfg.setdefault("min_chars", 20)
        cfg.setdefault("max_seen", 200)
    if mode == "links":
        cfg.setdefault("same_domain", True)
        cfg.setdefault("min_title_chars", 2)
        cfg.setdefault("max_seen", 1000)
    return cfg


def _normalize_subscription(item, defaults, index):
    """把订阅清单里的一条（可能只写了 url/type）补成标准任务配置。"""
    cfg = dict(defaults)
    cfg.update(item)
    url = str(cfg["url"]).strip()
    cfg["url"] = url
    stype = str(cfg.get("type") or "").strip().lower()
    if stype in ("rss", "feed", "atom"):
        cfg.setdefault("mode", "rss")
    elif stype in ("page", "webpage", "html", "diff"):
        cfg.setdefault("mode", "page")
    elif stype in ("links", "link", "list"):
        cfg.setdefault("mode", "links" if stype in ("links", "link") else "list")
    elif stype in ("single", "value"):
        cfg.setdefault("mode", "single")
    else:
        cfg.setdefault("mode", "auto")
    if not cfg.get("id"):
        host = urllib.parse.urlparse(url).netloc or "feed"
        digest8 = hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
        cfg["id"] = "{}-{}".format(_slug(host), digest8)
    if not cfg.get("name"):
        cfg["name"] = item.get("title") or url
    return _apply_defaults(cfg, cfg["id"])


def expand_subscriptions(doc, path):
    """如果文档是订阅清单（顶层含 subscriptions），展开为多条任务配置；否则返回 None。"""
    if not isinstance(doc, dict) or "subscriptions" not in doc:
        return None
    subs = doc.get("subscriptions") or []
    if not isinstance(subs, list):
        raise ValueError("{} 的 subscriptions 必须是列表".format(path.name))
    defaults = doc.get("defaults") or {}
    configs = []
    for idx, item in enumerate(subs, 1):
        if not isinstance(item, dict) or not item.get("url"):
            logger.warning("跳过第 %d 条订阅：缺少 url 或格式不正确", idx)
            continue
        try:
            cfg = _normalize_subscription(item, defaults, idx)
        except Exception as e:  # noqa: BLE001
            logger.error("第 %d 条订阅配置无效，已跳过: %s", idx, e)
            continue
        cfg["_config_name"] = path.name
        configs.append(cfg)
    return configs


def load_config(path):
    """读取单个任务配置文件。"""
    path = Path(path)
    with path.open("r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    cfg = _apply_defaults(cfg, path.stem)
    cfg["_config_name"] = path.name
    return cfg


def load_configs(path):
    """读取一个配置文件，返回任务配置列表（订阅清单会展开成多条）。"""
    path = Path(path)
    with path.open("r", encoding="utf-8") as f:
        doc = yaml.safe_load(f)
    subs = expand_subscriptions(doc, path)
    if subs is not None:
        return subs
    cfg = _apply_defaults(doc, path.stem)
    cfg["_config_name"] = path.name
    return [cfg]


def _fetch_csrf_token(session, cfg, token_cfg, post_url):
    """先 GET 一个页面，按选择器取出 CSRF token（如 Laravel 的 _token）。"""
    token_url = token_cfg.get("url") or cfg["url"]
    resp = session.get(token_url, timeout=cfg["timeout"])
    resp.raise_for_status()
    if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
        resp.encoding = resp.apparent_encoding or "utf-8"
    selector_type = token_cfg.get("selector_type", "xpath")
    selector = token_cfg.get("selector", "//input[@name='_token']/@value")
    sel = Selector(text=resp.text)
    values = (sel.xpath if selector_type == "xpath" else sel.css)(selector).getall()
    return clean_text(values[0]) if values else ""


def fetch_text(cfg, url=None):
    """抓取页面。支持 GET，以及带表单/自动 CSRF token 的 POST。"""
    url = url or cfg["url"]
    headers = cfg.get("headers") or {}
    method = str(cfg.get("method") or "GET").upper()
    retries = max(1, int(cfg["retries"]))
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            session = requests.Session()
            session.headers.update(headers)
            if method == "POST":
                data = dict(cfg.get("form") or cfg.get("data") or {})
                token_cfg = cfg.get("token")
                if token_cfg:
                    token_value = _fetch_csrf_token(session, cfg, token_cfg, url)
                    if token_value:
                        data[token_cfg.get("field", "_token")] = token_value
                    else:
                        logger.warning("未取到 CSRF token（%s），按原表单直接提交", token_cfg.get("selector"))
                resp = session.post(url, data=data, timeout=cfg["timeout"])
            else:
                resp = session.get(url, timeout=cfg["timeout"])
            resp.raise_for_status()
            # 站点多为 UTF-8，requests 在无 charset 时会误判为 ISO-8859-1，这里兜底
            if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
                resp.encoding = resp.apparent_encoding or "utf-8"
            return resp.text
        except Exception as e:  # noqa: BLE001
            last_err = e
            logger.warning("抓取失败(第 %d/%d 次): %r", attempt, retries, e)
            if attempt < retries:
                time.sleep(2 * attempt)
    raise RuntimeError("抓取 {} 失败: {!r}".format(url, last_err))


# --------------------------------------------------------------------------- #
# 解析：网页列表 / 单值
# --------------------------------------------------------------------------- #
def clean_text(value):
    return " ".join(str(value or "").replace("\xa0", " ").split()).strip()


def _select(node, selector_type):
    return node.xpath if selector_type == "xpath" else node.css


def parse_list_items(cfg, html):
    """按 item_selector 取出每个条目，再按 fields 提取字段。"""
    sel = Selector(text=html)
    selector_type = cfg.get("selector_type", "xpath")
    nodes = _select(sel, selector_type)(cfg["item_selector"])
    items = []
    for node in nodes:
        record = {}
        for field, expr in cfg["fields"].items():
            raw = _select(node, selector_type)(expr).getall()
            record[field] = clean_text(" ".join(raw))
        key = record.get(cfg["key"])
        if not key:
            continue
        if not record.get("title"):
            continue
        items.append(record)
    return items


def parse_single_content(cfg, html):
    """single 模式：与 WebMonitor 一致，支持 xpath/css 直接得到一个文本内容。"""
    sel = Selector(text=html)
    selector_type = cfg.get("selector_type", "xpath")
    field = cfg.get("field", "content")
    raw = _select(sel, selector_type)(cfg["selector"]).getall()
    content = clean_text(" ".join(raw))
    template = cfg.get("template") or "{%s}" % field
    return template.replace("{%s}" % field, content)


# --------------------------------------------------------------------------- #
# 下钻：对新增条目再抓详情页，提取更深一层字段并并入通知
# --------------------------------------------------------------------------- #
def extract_field(sel, selector_type, expr):
    """字段表达式可以是字符串（选择器），也可以是 {xpath/css, re} 字典做二次正则提取。"""
    if isinstance(expr, dict):
        selector = expr.get("xpath") or expr.get("css") or ""
        stype = "xpath" if expr.get("xpath") else "css"
        value = clean_text(" ".join(_select(sel, stype)(selector).getall()))
        pattern = expr.get("re")
        if pattern:
            m = re.search(pattern, value, re.S)
            value = clean_text(m.group(1) if (m and m.groups()) else (m.group(0) if m else ""))
        return value
    return clean_text(" ".join(_select(sel, selector_type)(expr).getall()))


def drill_down(cfg, items):
    """对新增条目逐条访问详情页（最多 max_items 条），提取 detail.fields 并生成 detail_text。"""
    detail_cfg = cfg.get("detail") or {}
    if not detail_cfg.get("enabled", True):
        return items
    fields = detail_cfg.get("fields") or {}
    if not fields:
        return items
    max_items = int(detail_cfg.get("max_items", 3))
    selector_type = detail_cfg.get("selector_type", cfg.get("selector_type", "xpath"))
    max_chars = int(detail_cfg.get("max_chars", 300))
    limits = detail_cfg.get("field_limits") or {}
    tpl = detail_cfg.get("template") or "\n".join("{}：{{{}}}".format(f, f) for f in fields)
    fetch_cfg = dict(cfg)
    fetch_cfg["timeout"] = detail_cfg.get("timeout", cfg.get("timeout", 20))
    fetch_cfg["retries"] = int(detail_cfg.get("retries", 1))

    result = []
    for idx, it in enumerate(items):
        copy = dict(it)
        if idx < max_items and it.get("url"):
            try:
                html = fetch_text(fetch_cfg, it["url"])
                sel = Selector(text=html)
                detail = {}
                for field, expr in fields.items():
                    value = extract_field(sel, selector_type, expr)
                    limit = int(limits.get(field, max_chars))
                    if len(value) > limit:
                        value = value[:limit] + "…"
                    detail[field] = value
                copy["detail"] = detail
                copy["detail_text"] = tpl.format(**{k: detail.get(k, "") for k in fields})
                logger.info("下钻成功: %s -> %s", it["url"], {k: v[:30] for k, v in detail.items()})
            except Exception as e:  # noqa: BLE001
                logger.warning("下钻失败 %s: %r", it["url"], e)
                copy["detail_error"] = repr(e)
        result.append(copy)
    return result


# --------------------------------------------------------------------------- #
# 通用网页模式：整页变化（page）/ 新链接（links）
# --------------------------------------------------------------------------- #
# 提取正文时丢弃这些标签，避免脚本、导航噪声造成误报
_PAGE_BLOCK_TAGS = (
    "script", "style", "noscript", "template", "svg", "iframe",
    "nav", "footer", "header", "form", "aside",
)


def extract_page_lines(cfg, html):
    """把网页正文拆成若干文本片段（list[str]），用于变化比对。"""
    sel = Selector(text=html)
    selector_type = cfg.get("selector_type", "css")
    if cfg.get("selector"):
        nodes = _select(sel, selector_type)(cfg["selector"])
        lines = []
        for node in nodes:
            lines.extend(node.xpath(".//text()").getall() or [])
            if not lines:
                lines.extend(node.getall())
    else:
        for tag in _PAGE_BLOCK_TAGS:
            try:
                sel.xpath("//{}".format(tag)).drop()
            except Exception:  # noqa: BLE001
                pass
        lines = []
        for xp in (
            "//article//text()",
            "//main//text()",
            "//*[@id='content']//text()",
            "//*[@id='main']//text()",
            "//body//text()",
        ):
            lines = sel.xpath(xp).getall()
            if sum(len(x.strip()) for x in lines) >= 200:
                break
    ignores = cfg.get("ignore") or []
    result = []
    for raw in lines:
        text = clean_text(raw)
        if not text:
            continue
        for pattern in ignores:
            text = clean_text(re.sub(pattern, " ", text))
        if text:
            result.append(text)
    return result


def diff_lines(old_lines, new_lines, limit=40, max_chars=200):
    """生成简洁的差异文本，便于放进通知/日志。"""
    output = []
    for line in difflib.unified_diff(old_lines, new_lines, fromfile="上次", tofile="本次", lineterm="", n=1):
        output.append(line[:max_chars])
        if len(output) >= limit:
            output.append("…（差异过长，已截断）")
            break
    return "\n".join(output)


def run_page_mode(cfg, args, html, state_path, source="page"):
    """整页变化监控：正文片段集合变化即通知，并给出 diff。"""
    state = load_state(state_path, cfg)
    first_run = not state_path.exists()
    lines = extract_page_lines(cfg, html)
    content = "\n".join(lines)
    min_chars = int(cfg.get("min_chars", 20))
    if len(content) < min_chars:
        raise RuntimeError(
            "页面正文仅提取到 {} 字符（min_chars={}），疑似结构变化或被拦截，已跳过本次状态更新".format(
                len(content), min_chars
            )
        )
    old_lines = state.get("lines") if not first_run else None
    old_content = state.get("last_content") if not first_run else None
    changed = first_run or content != old_content

    to_notify = []
    if changed and not (first_run and not (args.notify_first_run or cfg.get("notify_on_first_run"))):
        snippet = diff_lines(old_lines, lines) if old_lines is not None else ""
        to_notify = [
            {
                "title": cfg.get("name", cfg["id"]),
                "url": cfg["url"],
                "date": datetime.now(CST).strftime("%Y-%m-%d %H:%M"),
                "summary": snippet or content[:400],
            }
        ]

    ai_text = None
    if to_notify:
        title = "【{}】{}".format(cfg["name"], "首次基线（页面）" if first_run else "页面发生变化")
        msg = render_items(cfg, to_notify)
        if ai_enabled(cfg):
            try:
                ai_text = ai_analyze_page(cfg, old_content or "", content, to_notify[0].get("summary", ""))
                msg = with_ai_section(msg, ai_text)
            except Exception as e:  # noqa: BLE001
                logger.warning("AI 解读失败（忽略，不影响通知）: %r", e)
        channels = dispatch_notifications(cfg, title, msg, to_notify)
        logger.info("已通知通道: %s", channels)
        append_history(cfg, to_notify, ai_text)

    state.update(
        {
            "id": cfg["id"],
            "name": cfg.get("name", cfg["id"]),
            "mode": cfg.get("mode", "page"),
            "url": cfg["url"],
            "lines": lines,
            "last_content": content,
            "last_hash": digest(content),
            "last_run": datetime.now(CST).isoformat(timespec="seconds"),
            "last_count": len(lines),
        }
    )
    if changed and not args.dry_run:
        save_state(state_path, state)
        logger.info("状态已更新: %s", state_path)
    if args.dry_run:
        logger.info("dry-run: 不写入状态文件")

    write_summary(
        "### {} · WebMonitor 网页变化监控\n\n"
        "- 监控地址：<{}>\n- 正文片段数：{}\n- 本次是否变化：{}\n\n```diff\n{}\n```\n".format(
            cfg["name"],
            cfg["url"],
            len(lines),
            "是" if changed else "否",
            (to_notify[0]["summary"] if to_notify else ""),
        )
    )
    set_output("new_count", len(to_notify))
    set_output("total_count", len(lines))
    set_output("state_changed", str(changed and not args.dry_run).lower())
    return to_notify, [{"title": cfg["name"], "url": cfg["url"]}]


def extract_links(cfg, html, base_url):
    """抽取页面中的链接，按需限定选择器、域名与正则，返回 [{title,url}]。"""
    sel = Selector(text=html)
    selector_type = cfg.get("selector_type", "css")
    if cfg.get("selector"):
        if selector_type == "xpath":
            anchors = sel.xpath(cfg["selector"]).xpath(".//a | self::a")
        else:
            anchors = sel.css(cfg["selector"]).xpath(".//a | self::a")
    else:
        anchors = sel.xpath("//a")

    base = cfg.get("base_url") or base_url
    base_host = urllib.parse.urlparse(base).netloc
    same_domain = cfg.get("same_domain", True)
    link_re = cfg.get("link_re")
    min_title_chars = int(cfg.get("min_title_chars", 2))

    items = []
    seen = set()
    for a in anchors:
        href = (a.attrib.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        url = urllib.parse.urljoin(base, href)
        if not url.startswith("http"):
            continue
        if same_domain and urllib.parse.urlparse(url).netloc != base_host:
            continue
        if link_re and not re.search(link_re, url):
            continue
        if url in seen:
            continue
        title = clean_text(" ".join(a.xpath(".//text()").getall())) or a.attrib.get("title") or url
        if len(title) < min_title_chars:
            continue
        seen.add(url)
        items.append({"id": url, "url": url, "title": title})
    return items


def run_links_mode(cfg, args, html, state_path, source="links"):
    """新链接监控：页面上出现此前没见过的链接时通知（适合新闻列表页）。"""
    items = extract_links(cfg, html, cfg["url"])
    return run_incremental_mode(cfg, args, items, state_path, source=source)


def looks_like_feed(text):
    head = (text or "")[:3000].lstrip().lower()
    if not head:
        return False
    return (
        head.startswith("<?xml")
        and ("<rss" in head or "<feed" in head or "<rdf" in head)
    ) or head.startswith("<rss") or head.startswith("<feed") or "<rdf:rdf" in head


def run_auto_mode(cfg, args, state_path):
    """自动判断数据源：是 RSS/Atom 就按订阅处理，否则按网页变化处理。"""
    text = fetch_text(cfg)
    if looks_like_feed(text) and not cfg.get("force_page"):
        try:
            items = parse_rss(cfg, text)
            cfg["key"] = "id"
            return run_incremental_mode(cfg, args, items, state_path, source="rss(auto)")
        except Exception as e:  # noqa: BLE001
            logger.warning("按 RSS 解析失败，改为网页变化监控: %r", e)
    return run_page_mode(cfg, args, text, state_path, source="page(auto)")


def resolve_rss_url(cfg):
    url = cfg["url"]
    base = os.environ.get("RSSHUB_BASE", "").strip()
    if base and "rsshub.app" in url:
        url = url.replace("https://rsshub.app", base.rstrip("/"))
    return url


def strip_html(text):
    return clean_text(re.sub(r"<[^>]+>", " ", text or ""))


def parse_rss(cfg, text):
    import feedparser

    feed = feedparser.parse(text)
    entries = feed.get("entries") or []
    if not entries:
        raise RuntimeError("RSS 解析结果为空（可能被 Cloudflare 拦截或路由不可用）")
    items = []
    for e in entries:
        link = (e.get("link") or "").strip()
        eid = str(e.get("id") or link)
        if not eid:
            continue
        published = e.get("published") or e.get("updated") or ""
        struct = e.get("published_parsed") or e.get("updated_parsed")
        if struct:
            ts = calendar.timegm(struct) + 8 * 3600
            published = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M")
        summary = strip_html(e.get("summary") or e.get("description") or "")
        title = clean_text(e.get("title") or "")
        if not title:
            title = summary[:60] or "RSS 新条目"
        items.append(
            {
                "id": eid,
                "title": title,
                "url": link,
                "date": published,
                "author": clean_text(e.get("author") or ""),
                "summary": summary,
            }
        )
    return items


# --------------------------------------------------------------------------- #
# 回退数据源：B 站用户动态接口（字段与 RSS 条目对齐）
# --------------------------------------------------------------------------- #
def _bilibili_session(cfg):
    """创建带浏览器 UA 与 buvid 指纹 Cookie 的会话，降低 -352 风控概率。"""
    ua = (cfg.get("headers") or {}).get(
        "User-Agent",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    )
    session = requests.Session()
    session.headers.update({"User-Agent": ua, "Accept-Language": "zh-CN,zh;q=0.9"})
    try:
        spi = session.get("https://api.bilibili.com/x/frontend/finger/spi", timeout=cfg["timeout"]).json()
        data = spi.get("data") or {}
        if data.get("b_3"):
            session.cookies.set("buvid3", data["b_3"], domain=".bilibili.com")
        if data.get("b_4"):
            session.cookies.set("buvid4", data["b_4"], domain=".bilibili.com")
    except Exception as e:  # noqa: BLE001
        logger.warning("获取 buvid 指纹失败（忽略）: %r", e)
    return session


def map_bilibili_dynamic_items(payload):
    """把 B 站空间动态接口返回的 JSON 映射为与 RSS 条目一致的字段。"""
    items = []
    for it in (payload.get("data") or {}).get("items") or []:
        modules = it.get("modules") or {}
        author = modules.get("module_author") or {}
        dyn = modules.get("module_dynamic") or {}
        major = dyn.get("major") or {}
        url = "https://t.bilibili.com/{}".format(it.get("id_str"))
        title = ""
        summary = ""
        if major.get("archive"):
            archive = major["archive"]
            title = clean_text(archive.get("title"))
            summary = clean_text(archive.get("desc"))
            if archive.get("bvid"):
                url = "https://www.bilibili.com/video/{}".format(archive["bvid"])
        elif major.get("opus"):
            opus = major["opus"]
            text = ((opus.get("summary") or {}).get("text")) or opus.get("title") or ""
            summary = clean_text(text)
            title = clean_text(text.split("\n")[0])[:80]
        else:
            text = ((dyn.get("desc") or {}).get("text")) or ""
            summary = clean_text(text)
            title = clean_text(text.split("\n")[0])[:80]
        if not title:
            title = "{} 发布了新动态".format(clean_text(author.get("name")) or "UP 主")
        pub_ts = author.get("pub_ts")
        date = ""
        if pub_ts:
            date = datetime.fromtimestamp(int(pub_ts), CST).strftime("%Y-%m-%d %H:%M")
        items.append(
            {
                "id": str(it.get("id_str")),
                "title": title,
                "url": url,
                "date": date,
                "author": clean_text(author.get("name")),
                "summary": summary,
            }
        )
    return items


def fetch_bilibili_space(cfg):
    fb = cfg["fallback"]
    uid = fb["uid"]
    api = "https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/space?host_mid={}".format(uid)
    # 实测请求该接口带 Referer/Origin + buvid3 指纹时最稳定，且匿名请求偶发 -352 风控
    req_headers = {
        "Referer": "https://space.bilibili.com/{}/dynamic".format(uid),
        "Origin": "https://space.bilibili.com",
    }

    data = None
    last_msg = ""
    for attempt in range(1, 6):
        try:
            session = _bilibili_session(cfg)
            resp = session.get(api, headers=req_headers, timeout=cfg["timeout"])
            resp.raise_for_status()
            data = resp.json()
        except Exception as e:  # noqa: BLE001
            last_msg = repr(e)
            data = None
        code = data.get("code") if isinstance(data, dict) else None
        raw_items = ((data.get("data") or {}).get("items") or []) if isinstance(data, dict) else []
        if code == 0 and raw_items:
            break
        if isinstance(data, dict):
            last_msg = "{} {}".format(code, data.get("message"))
        logger.warning("B 站动态接口风控/异常（第 %d/5 次）: %s", attempt, last_msg)
        if attempt < 5:
            time.sleep(2 * attempt)
    if not (isinstance(data, dict) and data.get("code") == 0 and raw_items):
        raise RuntimeError("B 站动态接口返回错误: {}".format(last_msg))

    items = map_bilibili_dynamic_items(data)
    if not items:
        raise RuntimeError("B 站动态接口未返回任何条目")
    return items


def collect_rss_items(cfg):
    """先抓 RSS；失败且配置了 fallback 时自动回退。"""
    rss_url = resolve_rss_url(cfg)
    try:
        text = fetch_text(cfg, rss_url)
        return parse_rss(cfg, text), "rss"
    except Exception as rss_err:  # noqa: BLE001
        fallback = cfg.get("fallback") or {}
        if fallback.get("type") == "bilibili_space":
            logger.warning("RSS 抓取失败（%s），回退到 B 站动态接口", rss_err)
            return fetch_bilibili_space(cfg), "bilibili_space"
        raise


# --------------------------------------------------------------------------- #
# 状态
# --------------------------------------------------------------------------- #
def load_state(path, cfg):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            logger.warning("状态文件损坏，按首次运行处理: %r", e)
    return {"id": cfg["id"], "url": cfg["url"], "seen": [], "records": {}, "last_hash": None}


def save_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(state, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )


def digest(data):
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


HISTORY_FILE = ROOT / ".monitor_state" / "history.jsonl"
HISTORY_MAX = 1000


def append_history(cfg, items, ai_text=None):
    """把本次通知的变化追加到历史文件（.monitor_state/history.jsonl），供聚合页面展示。"""
    try:
        path = HISTORY_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(CST).isoformat(timespec="seconds")
        lines = []
        for it in items:
            record = {
                "ts": ts,
                "task_id": cfg.get("id"),
                "task_name": cfg.get("name"),
                "mode": cfg.get("mode"),
                "source_url": cfg.get("url"),
                "title": it.get("title", ""),
                "url": it.get("url", ""),
                "date": it.get("date", ""),
                "summary": (it.get("summary") or "")[:500],
                "ai": ai_text or "",
            }
            lines.append(json.dumps(record, ensure_ascii=False))
        with path.open("a", encoding="utf-8") as f:
            for line in lines:
                f.write(line + "\n")
        try:
            all_lines = path.read_text(encoding="utf-8").splitlines()
            if len(all_lines) > HISTORY_MAX:
                path.write_text("\n".join(all_lines[-HISTORY_MAX:]) + "\n", encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    except Exception as e:  # noqa: BLE001
        logger.warning("写入历史失败（忽略）: %r", e)


# --------------------------------------------------------------------------- #
# 消息
# --------------------------------------------------------------------------- #
def render_items(cfg, new_items):
    lines = ["【{}】发现 {} 条新内容".format(cfg["name"], len(new_items))]
    for idx, it in enumerate(new_items, 1):
        lines.append("{}. {}".format(idx, it.get("title", "")))
        meta = " · ".join(x for x in [it.get("date"), it.get("category") or it.get("author")] if x)
        if meta:
            lines.append("   {}".format(meta))
        if it.get("url"):
            lines.append("   {}".format(it["url"]))
        detail_text = it.get("detail_text")
        if detail_text:
            for line in str(detail_text).split("\n"):
                if line.strip():
                    lines.append("   {}".format(line.strip()))
        summary = it.get("summary")
        if summary:
            lines.append("   {}".format(summary[:120]))
    lines.append("")
    lines.append("来源：{}".format(cfg["url"]))
    lines.append("时间：{}".format(datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S %Z")))
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 通知通道
# --------------------------------------------------------------------------- #
def notify_github_issue(cfg, title, content, new_items):
    token = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        return False
    body = content
    body += "\n\n---\n<sub>由 WebMonitor GitHub Action 自动创建 · 配置：`monitor/{}`</sub>".format(
        cfg.get("_config_name", cfg["id"] + ".yml")
    )
    resp = requests.post(
        "https://api.github.com/repos/{}/issues".format(repo),
        headers={
            "Authorization": "Bearer {}".format(token),
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        json={"title": title, "body": body},
        timeout=20,
    )
    if resp.status_code >= 300:
        raise RuntimeError("创建 GitHub Issue 失败: {} {}".format(resp.status_code, resp.text[:300]))
    issue = resp.json()
    logger.info("已创建 GitHub Issue: %s", issue.get("html_url"))
    return True


def notify_dingtalk(title, content):
    webhook = os.environ.get("DINGTALK_WEBHOOK")
    if not webhook:
        return False
    secret = os.environ.get("DINGTALK_SECRET", "")
    url = webhook
    if secret:
        timestamp = str(round(time.time() * 1000))
        sign_str = "{}\n{}".format(timestamp, secret)
        sign = base64.b64encode(
            hmac.new(secret.encode("utf-8"), sign_str.encode("utf-8"), hashlib.sha256).digest()
        ).decode("utf-8")
        sep = "&" if "?" in webhook else "?"
        url = "{}{}timestamp={}&sign={}".format(
            webhook, sep, timestamp, urllib.parse.quote_plus(sign)
        )
    payload = {
        "msgtype": "markdown",
        "markdown": {
            "title": title,
            "text": "### {}\n\n{}".format(title, content.replace("\n", "  \n")),
        },
    }
    resp = requests.post(url, json=payload, timeout=15)
    if resp.status_code >= 300:
        raise RuntimeError("钉钉通知失败: {} {}".format(resp.status_code, resp.text[:200]))
    data = resp.json()
    if data.get("errcode", 0) != 0:
        raise RuntimeError("钉钉通知失败: {}".format(data))
    return True


def _detect_webhook_type(url):
    """根据 Webhook 域名自动推断常见机器人类型。"""
    host = urllib.parse.urlparse(url).netloc.lower()
    rules = (
        ("wecom", ("qyapi.weixin.qq.com",)),
        ("feishu", ("open.feishu.cn", "open.larksuite.com", "larksuite.com")),
        ("dingtalk", ("oapi.dingtalk.com",)),
        ("slack", ("hooks.slack.com",)),
        ("discord", ("discord.com", "discordapp.com")),
        ("serverchan", ("sctapi.ftqq.com", "sc.ftqq.com")),
        ("pushplus", ("pushplus",)),
        ("bark", ("api.day.app",)),
    )
    for name, hosts in rules:
        if any(h in host for h in hosts):
            return name
    return "generic"


def notify_webhook(title, content, new_items):
    """
    通用 Webhook。默认自动按域名识别企业微信/飞书/钉钉/Slack/Discord/Server酱/PushPlus/Bark，
    也可用环境变量 WEBHOOK_TYPE 强制指定（generic/wecom/feishu/dingtalk/slack/discord/serverchan/pushplus/bark）。
    generic 会 POST 自定义 JSON：{"title","content","items"}，可对接你自己的服务。
    """
    url = (os.environ.get("WEBHOOK_URL") or "").strip()
    if not url:
        return False
    wtype = (os.environ.get("WEBHOOK_TYPE") or "").strip().lower() or _detect_webhook_type(url)
    markdown = "**{}**\n\n{}".format(title, content)

    if wtype == "wecom":
        payload = {"msgtype": "markdown", "markdown": {"content": markdown}}
    elif wtype == "feishu":
        payload = {
            "msg_type": "interactive",
            "card": {
                "header": {"title": {"tag": "plain_text", "content": title}},
                "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": content}}],
            },
        }
    elif wtype == "dingtalk":
        payload = {"msgtype": "markdown", "markdown": {"title": title, "text": markdown}}
    elif wtype == "slack":
        payload = {"text": "*{}*\n\n{}".format(title, content)}
    elif wtype == "discord":
        payload = {"content": ("**{}**\n\n{}".format(title, content))[:1900]}
    elif wtype == "serverchan":
        resp = requests.post(url, data={"title": title, "desp": content.replace("\n", "\n\n")}, timeout=15)
        if resp.status_code >= 300:
            raise RuntimeError("Server酱通知失败: {} {}".format(resp.status_code, resp.text[:200]))
        try:
            if resp.json().get("code", 0) not in (0, None):
                raise RuntimeError("Server酱通知失败: {}".format(resp.text[:200]))
        except ValueError:
            pass
        return True
    elif wtype == "pushplus":
        payload = {"title": title, "content": content, "template": "markdown"}
    elif wtype == "bark":
        payload = {"title": title, "body": content}
    else:  # generic
        payload = {"title": title, "content": content, "items": new_items}

    resp = requests.post(url, json=payload, timeout=15)
    if resp.status_code >= 300:
        raise RuntimeError("Webhook({}) 通知失败: {} {}".format(wtype, resp.status_code, resp.text[:200]))

    # 常见机器人用 200 返回错误码，需要检查
    if wtype in ("wecom", "feishu", "discord", "dingtalk", "pushplus"):
        try:
            data = resp.json()
        except ValueError:
            data = None
        if isinstance(data, dict):
            code = data.get("errcode", data.get("code", data.get("StatusCode", 0)))
            if code not in (0, None):
                raise RuntimeError("Webhook({}) 返回错误: {}".format(wtype, resp.text[:200]))
    logger.info("Webhook(%s) 已发送", wtype)
    return True


# --------------------------------------------------------------------------- #
# AI 解读（可选）：调用 OpenAI 兼容接口，对“变化”做总结/论述
# --------------------------------------------------------------------------- #
def ai_enabled(cfg):
    key = os.environ.get("AI_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if not key:
        return False
    flag = cfg.get("ai")
    if isinstance(flag, dict):
        return bool(flag.get("enabled", True))
    if flag is not None:
        return bool(flag)
    return (os.environ.get("AI_ANALYZE") or "").strip().lower() in ("1", "true", "yes", "on")


def _ai_chat(cfg, messages):
    key = os.environ.get("AI_API_KEY") or os.environ.get("OPENAI_API_KEY")
    base = (os.environ.get("AI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    ai_cfg = cfg.get("ai") if isinstance(cfg.get("ai"), dict) else {}
    model = ai_cfg.get("model") or os.environ.get("AI_MODEL") or "gpt-4o-mini"
    timeout = int(ai_cfg.get("timeout", 60))
    resp = requests.post(
        base + "/chat/completions",
        headers={"Authorization": "Bearer {}".format(key), "Content-Type": "application/json"},
        json={"model": model, "messages": messages, "temperature": 0.3},
        timeout=timeout,
    )
    if resp.status_code >= 300:
        raise RuntimeError("AI 接口失败: {} {}".format(resp.status_code, resp.text[:300]))
    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("AI 接口返回异常: {}".format(str(data)[:300]))
    return (choices[0].get("message", {}).get("content") or "").strip()


AI_SYSTEM = (
    "你是专业的网页变更分析助手。请用简体中文，客观、简洁地说明变化："
    "1) 发生了什么变化；2) 关键新增/删除/修改的信息点；3) 可能的含义或影响。"
    "不要编造原文没有的事实，控制在 250 字以内。"
)


def ai_analyze_page(cfg, old_text, new_text, diff_text):
    ai_cfg = cfg.get("ai") if isinstance(cfg.get("ai"), dict) else {}
    limit = int(ai_cfg.get("max_chars", 6000))
    user = (
        "监控名称：{name}\n地址：{url}\n\n"
        "【变化前内容】\n{old}\n\n"
        "【变化后内容】\n{new}\n\n"
        "【差异片段】\n{diff}\n\n"
        "请分析这次网页变化。"
    ).format(
        name=cfg.get("name", cfg["id"]),
        url=cfg["url"],
        old=(old_text or "")[:limit],
        new=(new_text or "")[:limit],
        diff=(diff_text or "")[:limit],
    )
    system = ai_cfg.get("prompt") or AI_SYSTEM
    return _ai_chat(cfg, [{"role": "system", "content": system}, {"role": "user", "content": user}])


def ai_analyze_items(cfg, items):
    ai_cfg = cfg.get("ai") if isinstance(cfg.get("ai"), dict) else {}
    limit = int(ai_cfg.get("max_chars", 6000))
    rows = []
    for it in items[:20]:
        rows.append(
            "- 标题：{}\n  时间：{}\n  链接：{}\n  摘要：{}".format(
                it.get("title", ""),
                it.get("date", ""),
                it.get("url", ""),
                (it.get("summary") or "")[:300],
            )
        )
    user = (
        "监控名称：{name}\n地址：{url}\n\n【本次新增/变化内容】\n{rows}\n\n"
        "请概括这些新内容的主题、要点与可能的意义。"
    ).format(
        name=cfg.get("name", cfg["id"]),
        url=cfg["url"],
        rows="\n".join(rows)[:limit],
    )
    system = ai_cfg.get("prompt") or AI_SYSTEM
    return _ai_chat(cfg, [{"role": "system", "content": system}, {"role": "user", "content": user}])


def with_ai_section(content, ai_text):
    if not ai_text:
        return content
    return "{}\n\n—— AI 解读 ——\n{}".format(content, ai_text)


def dispatch_notifications(cfg, title, content, new_items):
    errors = []
    sent = []
    channels = [
        ("github_issue", lambda: notify_github_issue(cfg, title, content, new_items)),
        ("dingtalk", lambda: notify_dingtalk(title, content)),
        ("webhook", lambda: notify_webhook(title, content, new_items)),
    ]
    if (os.environ.get("DISABLE_GITHUB_ISSUE") or "").strip().lower() in ("1", "true", "yes", "on"):
        channels = [c for c in channels if c[0] != "github_issue"]
    for name, fn in channels:
        try:
            if fn():
                sent.append(name)
        except Exception as e:  # noqa: BLE001
            logger.error("通知通道 %s 失败: %r", name, e)
            errors.append("{}: {}".format(name, e))
    if not sent and not errors:
        logger.info("未配置通知通道，输出到日志：\n%s\n%s", title, content)
        sent.append("stdout")
    if errors and len(errors) == len(channels):
        raise RuntimeError("所有通知通道均失败: " + "; ".join(errors))
    if errors:
        logger.warning("部分通知通道失败: %s", "; ".join(errors))
    return sent


# --------------------------------------------------------------------------- #
# GitHub Actions 输出
# --------------------------------------------------------------------------- #
def set_output(key, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write("{}={}\n".format(key, value))
    else:
        logger.info("output %s=%s", key, value)


def write_summary(markdown_text):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(markdown_text)


def build_summary(cfg, items, new_items, first_run, source=""):
    lines = ["### {} · WebMonitor 单次检查".format(cfg["name"]), ""]
    lines.append("- 监控地址：<{}>".format(cfg["url"]))
    if source:
        lines.append("- 实际数据源：{}".format(source))
    lines.append("- 当前解析条目：{}".format(len(items)))
    lines.append("- 本次新增：{}".format(len(new_items)))
    lines.append("- 首次运行（建立基线）：{}".format("是" if first_run else "否"))
    lines.append("")
    if new_items:
        lines.append("#### 新增内容")
        lines.append("")
        lines.append("| # | 标题 | 日期 | 来源 | 链接 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for idx, it in enumerate(new_items, 1):
            lines.append(
                "| {} | {} | {} | {} | {} |".format(
                    idx,
                    (it.get("title") or "").replace("|", "／").replace("\n", " "),
                    it.get("date", ""),
                    it.get("category") or it.get("author") or "",
                    "[打开]({})".format(it["url"]) if it.get("url") else "",
                )
            )
        lines.append("")
    lines.append("#### 当前列表前 5 条")
    lines.append("")
    lines.append("| # | 标题 | 日期 | 链接 |")
    lines.append("| --- | --- | --- | --- |")
    for idx, it in enumerate(items[:5], 1):
        lines.append(
            "| {} | {} | {} | {} |".format(
                idx,
                (it.get("title") or "").replace("|", "／").replace("\n", " "),
                it.get("date", ""),
                "[打开]({})".format(it["url"]) if it.get("url") else "",
            )
        )
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 主流程：列表 / RSS 增量比对
# --------------------------------------------------------------------------- #
def run_incremental_mode(cfg, args, items, state_path, source=""):
    state = load_state(state_path, cfg)
    first_run = not state_path.exists()

    require = int(cfg["require"])
    if len(items) < require:
        raise RuntimeError(
            "仅解析到 {} 条结果（require={}），疑似页面结构变化或触发反爬，已跳过本次状态更新".format(
                len(items), require
            )
        )

    seen = list(state.get("seen", []))
    seen_set = set(seen)
    records = state.get("records", {})
    key = cfg["key"]

    new_items = [it for it in items if it[key] not in seen_set]

    current_hash = digest([{k: it[k] for k in sorted(it.keys())} for it in items])
    content_changed = current_hash != state.get("last_hash")
    state_changed = content_changed or first_run

    to_notify = []
    if new_items and not (first_run and not (args.notify_first_run or cfg.get("notify_on_first_run"))):
        to_notify = list(new_items)
        # 下钻：只作用于通知副本，不改动写入状态的 items
        if cfg.get("detail"):
            to_notify = drill_down(cfg, to_notify)

    for it in items:
        records[it[key]] = it
        if it[key] not in seen_set:
            seen.append(it[key])
            seen_set.add(it[key])
    # 状态只保留当前页面上仍存在的条目，控制状态文件体积
    current_keys = [it[key] for it in items]
    current_set = set(current_keys)
    for k in list(seen):
        if k not in current_set:
            seen.remove(k)
            records.pop(k, None)
    max_seen = int(cfg["max_seen"])
    if len(seen) > max_seen:
        for k in seen[:-max_seen]:
            records.pop(k, None)
        seen = seen[-max_seen:]

    state.update(
        {
            "id": cfg["id"],
            "name": cfg.get("name", cfg["id"]),
            "mode": cfg.get("mode", "list"),
            "url": cfg["url"],
            "seen": seen,
            "records": records,
            "last_hash": current_hash,
            "last_run": datetime.now(CST).isoformat(timespec="seconds"),
            "last_count": len(items),
        }
    )

    ai_text = None
    if to_notify:
        title = "【{}】新增 {} 条{}".format(
            cfg["name"], len(to_notify), "（首次运行基线）" if first_run else ""
        )
        content = render_items(cfg, to_notify)
        if ai_enabled(cfg):
            try:
                ai_text = ai_analyze_items(cfg, to_notify)
                content = with_ai_section(content, ai_text)
            except Exception as e:  # noqa: BLE001
                logger.warning("AI 解读失败（忽略，不影响通知）: %r", e)
        channels = dispatch_notifications(cfg, title, content, to_notify)
        logger.info("已通知通道: %s", channels)
        append_history(cfg, to_notify, ai_text)

    if state_changed and not args.dry_run:
        save_state(state_path, state)
        logger.info("状态已更新: %s", state_path)
    if args.dry_run:
        logger.info("dry-run: 不写入状态文件")

    write_summary(build_summary(cfg, items, to_notify, first_run, source))
    set_output("new_count", len(to_notify))
    set_output("total_count", len(items))
    set_output("state_changed", str(state_changed and not args.dry_run).lower())
    return to_notify, items


# --------------------------------------------------------------------------- #
# 主流程：单值 + 规则引擎（与 WebMonitor 原生任务一致）
# --------------------------------------------------------------------------- #
def run_single_mode(cfg, args, html, state_path):
    state = load_state(state_path, cfg)
    first_run = not state_path.exists()
    content = parse_single_content(cfg, html)
    if not content:
        raise RuntimeError("未提取到内容，疑似页面结构变化")
    last_content = state.get("last_content") if not first_run else None
    rule = cfg.get("rule", "")
    status_code = is_changed(rule, content, last_content)
    logger.info("rule=%r status_code=%s content=%r", rule, status_code, content[:200])

    changed = status_code in (2, 3)
    to_notify = []
    if changed and not (first_run and not (args.notify_first_run or cfg.get("notify_on_first_run"))):
        to_notify = [{"title": cfg["name"], "summary": content, "url": cfg["url"]}]

    state_changed = first_run or status_code != 0
    state.update(
        {
            "id": cfg["id"],
            "name": cfg.get("name", cfg["id"]),
            "mode": cfg.get("mode", "single"),
            "url": cfg["url"],
            "last_content": content,
            "last_hash": digest(content),
            "last_run": datetime.now(CST).isoformat(timespec="seconds"),
            "last_count": 1,
        }
    )
    if to_notify:
        title = "【{}】内容发生变化".format(cfg["name"])
        msg = "{}\n\n来源：{}\n时间：{}".format(
            content, cfg["url"], datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S %Z")
        )
        channels = dispatch_notifications(cfg, title, msg, to_notify)
        logger.info("已通知通道: %s", channels)
    if state_changed and not args.dry_run:
        save_state(state_path, state)
    if args.dry_run:
        logger.info("dry-run: 不写入状态文件")
    write_summary(
        "### {} · WebMonitor 单次检查\n\n- 状态码：{}（0 无变化 / 2 命中规则 / 3 有变化无规则）\n- 当前值：`{}`\n".format(
            cfg["name"], status_code, content[:300].replace("\n", " ")
        )
    )
    set_output("new_count", len(to_notify))
    set_output("total_count", 1)
    set_output("state_changed", str(state_changed and not args.dry_run).lower())
    return to_notify, [{"title": content, "url": cfg["url"]}]


def state_path_for(cfg):
    state_path = Path(cfg["state_file"])
    if not state_path.is_absolute():
        state_path = ROOT / state_path
    return state_path


def run_one(cfg, args):
    """按 mode 执行单个任务。"""
    state_path = state_path_for(cfg)
    mode = cfg.get("mode", "list")
    print("=== 任务：{}（{}，mode={}）===".format(cfg.get("name", cfg["id"]), cfg["id"], mode))

    if mode == "rss":
        items, source = collect_rss_items(cfg)
        print("数据源: {}".format(source))
        to_notify, items = run_incremental_mode(cfg, args, items, state_path, source=source)
    elif mode == "page":
        html = fetch_text(cfg)
        logger.info("抓取成功，页面长度 %d", len(html))
        to_notify, items = run_page_mode(cfg, args, html, state_path)
    elif mode == "links":
        html = fetch_text(cfg)
        logger.info("抓取成功，页面长度 %d", len(html))
        to_notify, items = run_links_mode(cfg, args, html, state_path)
    elif mode == "auto":
        to_notify, items = run_auto_mode(cfg, args, state_path)
    else:
        html = fetch_text(cfg)
        logger.info("抓取成功，页面长度 %d", len(html))
        if mode == "list":
            items = parse_list_items(cfg, html)
            to_notify, items = run_incremental_mode(cfg, args, items, state_path, source="html")
        else:
            to_notify, items = run_single_mode(cfg, args, html, state_path)

    if to_notify:
        print(render_items(cfg, to_notify))
    else:
        print("无新增内容（当前 {} 条）".format(len(items)))
    return to_notify


def main():
    parser = argparse.ArgumentParser(description="WebMonitor GitHub Actions runner")
    parser.add_argument(
        "--config",
        required=True,
        action="append",
        help="监控配置文件/目录（.yml）；可重复指定，目录会遍历其中所有 yml/yaml",
    )
    parser.add_argument("--dry-run", action="store_true", help="只检查不写状态")
    parser.add_argument(
        "--notify-first-run",
        action="store_true",
        help="首次运行（无状态文件）时也对当前全部内容发送通知",
    )
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    config_paths = []
    for item in args.config:
        path = Path(item)
        if path.is_dir():
            config_paths.extend(sorted(path.glob("*.yml")))
            config_paths.extend(sorted(path.glob("*.yaml")))
        else:
            config_paths.append(path)
    if not config_paths:
        raise RuntimeError("未找到任何配置文件: {}".format(args.config))

    failures = []
    optional_failures = []
    total_tasks = 0
    for cfg_path in config_paths:
        if not cfg_path.exists():
            failures.append("{}: 文件不存在".format(cfg_path))
            logger.error("配置文件不存在: %s", cfg_path)
            continue
        try:
            configs = load_configs(cfg_path)
        except Exception as e:  # noqa: BLE001
            failures.append("{}: {}".format(cfg_path.name, e))
            logger.error("读取配置失败 %s: %s", cfg_path, e)
            continue
        if not configs:
            logger.info("%s 中没有可运行的订阅（订阅清单为空？）", cfg_path.name)
            continue
        for cfg in configs:
            total_tasks += 1
            try:
                run_one(cfg, args)
            except Exception as e:  # noqa: BLE001
                if cfg.get("optional"):
                    # 可选任务（如受平台风控的第三方接口）失败不影响整体结果
                    logger.warning("可选任务 %s 失败（不影响整体）: %s", cfg.get("id"), e)
                    optional_failures.append("{}: {}".format(cfg.get("id"), e))
                else:
                    logger.error("任务 %s 失败: %s", cfg.get("id"), e)
                    failures.append("{}: {}".format(cfg.get("id"), e))

    print(
        "完成：共 {} 个任务，失败 {} 个，可选任务失败 {} 个".format(
            total_tasks, len(failures), len(optional_failures)
        )
    )
    if optional_failures:
        logger.warning("可选任务失败（已忽略）：\n  - " + "\n  - ".join(optional_failures))
    if failures:
        raise RuntimeError("部分任务失败：\n  - " + "\n  - ".join(failures))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        logger.error("运行失败: %s", exc)
        sys.exit(1)
