# -*- coding: utf-8 -*-
"""状态存储：本地文件（测试）或 COS 对象（云上）
两者接口一致：load() -> (state, etag) / save(state, etag) -> bool
"""
import json
import os
import threading

from zd_core import empty_state

_lock = threading.Lock()


class LocalStore:
    def __init__(self, path="zd_state.json"):
        self.path = path

    def load(self):
        if not os.path.exists(self.path):
            return empty_state(), "0"
        with open(self.path, encoding="utf-8") as f:
            st = json.load(f)
        etag = str(st.pop("_etag", "0"))
        return st, etag

    def save(self, st, etag):
        with _lock:
            cur = "0"
            if os.path.exists(self.path):
                try:
                    with open(self.path, encoding="utf-8") as f:
                        cur = str(json.load(f).get("_etag", "0"))
                except Exception:
                    cur = "0"
            if etag != cur and etag != "*":
                return False
            body = dict(st)
            body["_etag"] = str(int(cur) + 1)
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(body, f, ensure_ascii=False)
            return True


class CosStore:
    """状态存成一个 JSON 对象，体积几 KB，读写走内网，几十毫秒"""
    def __init__(self, secret_id, secret_key, region, bucket, key="zd-license/state.json", token=None):
        from qcloud_cos import CosConfig, CosS3Client
        cfg = CosConfig(Region=region, SecretId=secret_id, SecretKey=secret_key,
                        Token=token or None, Scheme="https")
        self.c = CosS3Client(cfg)
        self.bucket = bucket
        self.key = key

    def load(self):
        try:
            r = self.c.get_object(Bucket=self.bucket, Key=self.key)
            raw = r["Body"].get_raw_stream().read().decode("utf-8")
            st = json.loads(raw)
            etag = str(st.pop("_etag", "0"))
            return st, etag
        except Exception:
            return empty_state(), "0"

    def save(self, st, etag):
        body = dict(st)
        body["_etag"] = str(int(etag if etag.isdigit() else "0") + 1)
        try:
            self.c.put_object(Bucket=self.bucket, Key=self.key,
                              Body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                              ContentType="application/json")
            return True
        except Exception:
            return False


def build_store(env):
    if env.get("ZD_STORE") == "local" or not env.get("COS_BUCKET"):
        return LocalStore(env.get("ZD_STATE_FILE", "/tmp/zd_state.json"))
    # 云函数运行时自带临时密钥（TENCENTCLOUD_SECRETID/KEY/TOKEN），不必再填 AK/SK
    sid = env.get("COS_SECRET_ID") or env.get("TENCENTCLOUD_SECRETID", "")
    skey = env.get("COS_SECRET_KEY") or env.get("TENCENTCLOUD_SECRETKEY", "")
    tok = env.get("TENCENTCLOUD_SESSIONTOKEN") or env.get("COS_SESSION_TOKEN") or None
    return CosStore(sid, skey, env.get("COS_REGION", "ap-shanghai"), env["COS_BUCKET"],
                    env.get("COS_KEY", "zd-license/state.json"), tok)
