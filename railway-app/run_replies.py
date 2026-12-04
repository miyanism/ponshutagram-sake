# -*- coding: utf-8 -*-
"""run_replies.py — ponshu-comment-reply サービスの起動コマンド（cron */15）。

IG返信bot（reply_comments.py）→ Threads返信bot（reply_threads.py）の順に動かす。
片方が失敗してももう片方は動かし、どちらかが失敗していれば終了コードを非0にして
Railway のクラッシュ通知を出す（state は同じ /data ボリュームに別ファイルで保存）。
"""
import subprocess
import sys
import os

here = os.path.dirname(os.path.abspath(__file__))
codes = []
for script in ("reply_comments.py", "reply_threads.py"):
    print(f"===== {script} =====", flush=True)
    codes.append(subprocess.call([sys.executable, os.path.join(here, script)]))
sys.exit(max(codes))
