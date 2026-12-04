# -*- coding: utf-8 -*-
"""把 cloudbase/ 打成云函数上传包：zd-license.zip
用法： python 打包.py
"""
import os
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "zd-license.zip")
FILES = ["index.py", "zd_core.py", "store.py"]

with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
    for f in FILES:
        z.write(os.path.join(HERE, f), f)
    for junk in ("__pycache__",):
        pass

print("已生成", OUT, "%.1f KB" % (os.path.getsize(OUT) / 1024))
print("上传到：云函数 → 函数代码 → 上传 ZIP 包")
