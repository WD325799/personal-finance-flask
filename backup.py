# -*- coding: utf-8 -*-
"""数据备份：把 data/finance.db 冷拷贝一份到 data/backup/，只保留最近 30 份。
用法： py -3.14 backup.py      （服务器上用 python3 backup.py）
配合定时任务（cron / 计划任务）每天跑一次即可。
"""
import datetime
import os
import sqlite3

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, "data", "finance.db")
OUT = os.path.join(BASE, "data", "backup")
KEEP = 30

if not os.path.exists(DB):
    raise SystemExit("没找到数据库：" + DB + "（先运行一次 app.py 生成）")

os.makedirs(OUT, exist_ok=True)
ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
dst = os.path.join(OUT, "finance_%s.db" % ts)

# 用 SQLite 官方 backup 接口：服务正在写也能拿到一致的数据
src = sqlite3.connect(DB, timeout=15)
dst_conn = sqlite3.connect(dst)
with dst_conn:
    src.backup(dst_conn)
dst_conn.close()
src.close()

files = sorted(f for f in os.listdir(OUT) if f.endswith(".db"))
for f in files[:-KEEP]:
    try:
        os.remove(os.path.join(OUT, f))
    except OSError:
        pass

print("备份完成：%s（当前共 %d 份）" % (dst, min(len(files), KEEP)))
