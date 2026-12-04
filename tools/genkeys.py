# -*- coding: utf-8 -*-
"""一把生成全部密钥：Ed25519 签名对 + 三个随机串。
用法： python genkeys.py
输出可直接粘进 wrangler secret put / Android 客户端常量。
"""
import base64
import secrets
import sys

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError:
    sys.exit("pip install cryptography")


def main():
    sk = Ed25519PrivateKey.generate()
    pkcs8 = sk.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    raw = sk.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    print("=== 服务端 secret ===")
    print("ED_PRIV_PKCS8  =", base64.b64encode(pkcs8).decode())
    print("LICENSE_HMAC_KEY =", secrets.token_urlsafe(24))   # 必须与卡密工具/APK 内 KEY 同一把
    print("APP_SECRET       =", secrets.token_hex(32))
    print("ADMIN_TOKEN      =", secrets.token_hex(24))
    print()
    print("=== 客户端常量（写进 Java / Python） ===")
    print("ED_PUB_RAW_B64 =", base64.b64encode(raw).decode())
    print("ED_PUB_RAW_HEX =", raw.hex())
    print()
    print("=== 一键写入 ===")
    print('wrangler secret put ED_PRIV_PKCS8     # 粘上面 base64')
    print('wrangler secret put LICENSE_HMAC_KEY  # 粘上面 hmac key')
    print('wrangler secret put APP_SECRET')
    print('wrangler secret put ADMIN_TOKEN')


if __name__ == "__main__":
    main()
