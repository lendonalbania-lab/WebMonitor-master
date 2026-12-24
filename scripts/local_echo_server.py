#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
本地回声服务（纯标准库，无额外依赖）
===================================

用于本地验证 WebMonitor 的通知与抓取链路，不依赖外网：

* POST /hook                接收「自定义通知」的 JSON，追加写入 .workbuddy/local/notifications.jsonl
* GET  /page.html           返回一段固定文本，用于验证“无变化不通知”
* GET  /tick.html           返回当前时间，每次抓取都不同，用于验证“每次都有变化”
* GET  /bili.xml            返回一个模拟 RSSHub 的 B 站动态 RSS（2 条），用于离线验证 RSS 任务

用法：
    python scripts/local_echo_server.py            # 默认 127.0.0.1:8765
    ECHO_PORT=9000 python scripts/local_echo_server.py
"""
import json
import os
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / ".workbuddy" / "local"
OUT_FILE = OUT_DIR / "notifications.jsonl"
PORT = int(os.environ.get("ECHO_PORT", "8765"))
CST = timezone(timedelta(hours=8))

RSS_SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>红歌会网 B 站动态（本地样例）</title>
    <link>https://space.bilibili.com/519972867</link>
    <description>local fixture for WebMonitor RSS test</description>
    <item>
      <title>【中医截拳道④】罗先胜：从见症用药到见症组方20261219</title>
      <link>https://www.bilibili.com/video/BV1UhSFzREQz</link>
      <guid isPermaLink="false">1284180854840492034</guid>
      <pubDate>Mon, 21 Dec 2026 06:37:35 GMT</pubDate>
      <description>本地样例条目：用于验证 RSS 监控与通知链路。</description>
    </item>
    <item>
      <title>孟文社：19种不舒服症状的食疗配方20261210</title>
      <link>https://www.bilibili.com/video/BV1g1CxzSEjT</link>
      <guid isPermaLink="false">1280476497135534105</guid>
      <pubDate>Fri, 11 Dec 2026 07:02:47 GMT</pubDate>
      <description>本地样例条目：第二条。</description>
    </item>
  </channel>
</rss>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "WebMonitorEcho/1.0"

    def _send(self, status, body, content_type):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace")
        if self.path.startswith("/hook"):
            try:
                payload = json.loads(raw) if raw else {}
            except Exception:
                payload = {"raw": raw}
            OUT_DIR.mkdir(parents=True, exist_ok=True)
            record = {"received_at": datetime.now(CST).isoformat(timespec="seconds"), "payload": payload}
            with OUT_FILE.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
            print("[echo] 收到通知: {}".format(json.dumps(payload, ensure_ascii=False)[:300]), flush=True)
            self._send(200, json.dumps({"code": 0, "msg": "ok"}), "application/json; charset=utf-8")
        else:
            self._send(404, "not found", "text/plain; charset=utf-8")

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/health"):
            self._send(200, "ok", "text/plain; charset=utf-8")
        elif path == "/page.html":
            html = (
                "<html><head><meta charset='utf-8'><title>local page</title></head>"
                "<body><div class='result_list'><ul><li><h2><a href='http://127.0.0.1/page/1'>"
                "本地固定页面标题</a></h2><span class='newstime'>2026-12-24</span></li></ul></div></body></html>"
            )
            self._send(200, html, "text/html; charset=utf-8")
        elif path == "/tick.html":
            now = datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")
            html = (
                "<html><head><meta charset='utf-8'></head><body>"
                "<div id='clock'>{}</div></body></html>".format(now)
            )
            self._send(200, html, "text/html; charset=utf-8")
        elif path == "/bili.xml":
            self._send(200, RSS_SAMPLE, "application/xml; charset=utf-8")
        else:
            self._send(404, "not found", "text/plain; charset=utf-8")

    def log_message(self, fmt, *args):  # 简化日志输出
        print("[echo] {} {}".format(self.address_string(), fmt % args), flush=True)


if __name__ == "__main__":
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("本地回声服务已启动: http://127.0.0.1:{}/  (通知落盘: {})".format(PORT, OUT_FILE), flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
