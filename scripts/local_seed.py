#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
初始化本地 WebMonitor 的演示数据（幂等，可重复执行）
=====================================================

创建：
* 通知方式「本地回显Webhook」：自定义 POST，指向 scripts/local_echo_server.py 的 /hook
* 网页监控任务「红歌会网-天津搜索」：searchid=5269（取结果列表第 1 条做监监控）
* 网页监控任务「红歌会网-郝贵生搜索」：searchid=352
* RSS 监控任务「B站-红歌会网动态(RSSHub)」：rsshub.app 路由

用法：
    .venv/Scripts/python.exe scripts/local_seed.py
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "webmonitor.settings")

import django  # noqa: E402

django.setup()

from setting.models import Notification  # noqa: E402
from task.models import RSSTask, Task  # noqa: E402

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
HEADERS = json.dumps({"User-Agent": UA, "Referer": "https://www.szhgh.com/", "Accept-Language": "zh-CN,zh;q=0.9"})
NOTIFY_URL = "http://127.0.0.1:8765/hook{data={\"title\":{header},\"content\":{content}}}"

# 与 GitHub Action 配置对应的选择器：监控搜索结果第 1 条（新文章会顶到第 1 条）
SEARCH_SELECTOR = "\n".join(
    [
        'title{//div[@class="result_list"]/ul/li[1]//h2/a//text()}',
        'link{//div[@class="result_list"]/ul/li[1]//h2/a/@href}',
        'date{//div[@class="result_list"]/ul/li[1]//span[@class="newstime"]/text()}',
        'category{//div[@class="result_list"]/ul/li[1]//span[@class="aboutclass"]/a/text()}',
    ]
)
SEARCH_TEMPLATE = "{title}\n{link}\n{date} · {category}"


def main():
    notification, _ = Notification.objects.get_or_create(
        name="本地回显Webhook",
        defaults={"type": 4, "content": NOTIFY_URL},
    )
    if notification.content != NOTIFY_URL:
        notification.content = NOTIFY_URL
        notification.save()

    tasks = [
        ("红歌会网-天津搜索", "https://www.szhgh.com/e/search/result/?searchid=5269", 30),
        ("红歌会网-郝贵生搜索", "https://www.szhgh.com/e/search/result/?searchid=352", 30),
    ]
    for name, url, freq in tasks:
        task = Task.objects.filter(name=name).first()
        if not task:
            task = Task(
                name=name,
                url=url,
                selector_type=0,
                selector=SEARCH_SELECTOR,
                template=SEARCH_TEMPLATE,
                is_chrome=0,
                frequency=freq,
                regular_expression="",
                rule="",
                headers=HEADERS,
            )
            task.save()
            print("创建网页监控任务:", name, "id=", task.id)
        else:
            print("网页监控任务已存在:", name, "id=", task.id)
        task.notification.set([notification])

    rss_url = "https://rsshub.app/bilibili/user/dynamic/519972867"
    rss = RSSTask.objects.filter(name="B站-红歌会网动态(RSSHub)").first()
    if not rss:
        rss = RSSTask(name="B站-红歌会网动态(RSSHub)", url=rss_url, frequency=30)
        rss.save()
        print("创建RSS监控任务: id=", rss.id)
    else:
        print("RSS监控任务已存在: id=", rss.id)
    rss.notification.set([notification])

    print("完成。可用账号登录后台查看：见 docs/local-test.md")


if __name__ == "__main__":
    main()
