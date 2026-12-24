#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
向 monitor/subscriptions.yml 追加一条订阅。

用于 GitHub Actions 的 workflow_dispatch（在网页上填网址即可添加监控），
也可本地手动运行：

    python scripts/add_subscription.py --url https://example.com/feed.xml --type rss --name 某某博客
"""
import argparse
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SUB_FILE = ROOT / "monitor" / "subscriptions.yml"

HEADER = """# WebMonitor 订阅清单（由 add_subscription.py / GitHub Actions 维护）
# 每条只需 name / url / type（rss / links / page / auto）

subscriptions:
"""


def load_doc():
    if not SUB_FILE.exists():
        return {"subscriptions": []}
    doc = yaml.safe_load(SUB_FILE.read_text(encoding="utf-8")) or {}
    if not isinstance(doc, dict):
        raise SystemExit("subscriptions.yml 格式错误：顶层应为映射")
    subs = doc.get("subscriptions")
    if subs is None:
        doc["subscriptions"] = []
    elif not isinstance(subs, list):
        raise SystemExit("subscriptions.yml 格式错误：subscriptions 应为列表")
    return doc


def render_item(item):
    block = yaml.safe_dump(
        [item], allow_unicode=True, sort_keys=False, default_flow_style=False
    )
    return "\n".join("  " + line for line in block.rstrip("\n").split("\n"))


def main():
    parser = argparse.ArgumentParser(description="向订阅清单追加一条网址/RSS")
    parser.add_argument("--url", required=True, help="要监控的网址或 RSS 地址")
    parser.add_argument(
        "--type",
        default="auto",
        choices=["rss", "links", "page", "auto"],
        help="rss=RSS订阅 / links=新链接 / page=页面变化 / auto=自动判断",
    )
    parser.add_argument("--name", default="", help="显示名称，留空则用地址")
    args = parser.parse_args()

    url = args.url.strip()
    if not re.match(r"^https?://", url):
        raise SystemExit("url 必须以 http:// 或 https:// 开头")
    name = args.name.strip() or url

    doc = load_doc()
    for item in doc["subscriptions"]:
        if isinstance(item, dict) and str(item.get("url", "")).strip() == url:
            print("已存在相同订阅，跳过：{}".format(url))
            return

    if not SUB_FILE.exists():
        SUB_FILE.parent.mkdir(parents=True, exist_ok=True)
        SUB_FILE.write_text(HEADER, encoding="utf-8")

    text = SUB_FILE.read_text(encoding="utf-8")
    if "subscriptions:" not in text:
        text = text.rstrip("\n") + "\nsubscriptions:\n"
    if not text.endswith("\n"):
        text += "\n"
    text += render_item({"name": name, "url": url, "type": args.type}) + "\n"
    SUB_FILE.write_text(text, encoding="utf-8")

    print("已添加订阅：{}（{}，type={}）".format(name, url, args.type))
    print("文件：{}".format(SUB_FILE))


if __name__ == "__main__":
    main()
