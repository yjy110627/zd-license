# -*- coding: utf-8 -*-
"""本地启动器：首次运行自动生成密钥并写入 zd.env，之后直接复用。
用法： python run.py [端口]
"""
import base64
import os
import secrets
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ENVF = os.path.join(HERE, "zd.env")
# 与 APK / 卡密工具保持一致，老卡才能直接激活
DEFAULT_HMAC = "zd-pay-2026-v1-secret-32bytes!"


def read_env():
    d = {}
    if os.path.exists(ENVF):
        for line in open(ENVF, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip()
    return d


def gen_env():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    sk = Ed25519PrivateKey.generate()
    der = sk.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                           serialization.NoEncryption())
    pub = sk.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    d = {
        "ZD_HMAC_KEY": DEFAULT_HMAC,
        "ZD_APP_SECRET": secrets.token_hex(32),
        "ZD_ADMIN_TOKEN": secrets.token_hex(16),
        "ZD_ED_PRIV": base64.b64encode(der).decode(),
        "ZD_ED_PUB": base64.b64encode(pub).decode(),
        "ZD_PORT": "8787",
    }
    with open(ENVF, "w", encoding="utf-8") as f:
        f.write("# zd-license 配置，别泄露。ZD_ED_PUB 填到客户端 ED_PUB_RAW_B64\n")
        for k, v in d.items():
            f.write("%s=%s\n" % (k, v))
    print("已生成配置 zd.env")
    print("  客户端 ED_PUB_RAW_B64 =", d["ZD_ED_PUB"])
    print("  管理口令 ADMIN_TOKEN  =", d["ZD_ADMIN_TOKEN"])
    print("  APP_SECRET            =", d["ZD_APP_SECRET"])
    return d


def main():
    d = read_env()
    if "ZD_ED_PRIV" not in d:
        d = gen_env()
    for k, v in d.items():
        os.environ.setdefault(k, v)
    if len(sys.argv) > 1:
        os.environ["ZD_PORT"] = sys.argv[1]
    sys.path.insert(0, HERE)
    import zd_server
    zd_server.main()


if __name__ == "__main__":
    main()
