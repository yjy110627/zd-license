# -*- coding: utf-8 -*-
"""HTTP 云函数（Web 函数）入口：把 HTTP 请求转成事件，喂给 index.handle()。
监听端口由平台注入（默认 9000），与 index.main_handler 共用同一套业务逻辑。
"""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import index


class Handler(BaseHTTPRequestHandler):
    def _do(self):
        try:
            u = urlparse(self.path)
            n = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(n).decode("utf-8") if n else "{}"
            ev = {
                "path": u.path,
                "httpMethod": self.command,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": raw,
                "isBase64Encoded": False,
            }
            out = index.handle(ev)
        except Exception as e:
            out = {"statusCode": 500,
                   "headers": {"content-type": "application/json; charset=utf-8",
                               "access-control-allow-origin": "*"},
                   "body": json.dumps({"ok": False, "e": "SERVER", "msg": str(e)},
                                      ensure_ascii=False)}
        body = (out.get("body") or "").encode("utf-8")
        self.send_response(out.get("statusCode", 200))
        for k, v in (out.get("headers") or {}).items():
            self.send_header(k, v)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_OPTIONS = _do

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT") or os.environ.get("SCF_PORT") or 9000)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
