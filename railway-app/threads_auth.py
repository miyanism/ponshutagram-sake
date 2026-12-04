# -*- coding: utf-8 -*-
"""threads_auth.py — Threads の長期アクセストークンを取って Railway に入れる（ローカルで1回だけ）。

トークンの値は画面に出さない・ファイルに残さない。Railway の変数 THREADS_ACCESS_TOKEN に直接入れる。

使い方（PowerShell）:
  $env:THREADS_APP_ID="（Threads アプリID）"
  $env:THREADS_APP_SECRET="（Threads アプリシークレット）"
  python threads_auth.py
  → 表示されたURLをブラウザで開いて許可 → 飛んだ先のURL（?code=… 付き）を丸ごと貼る

前提: Meta for Developers のアプリで
  - Threads API のユースケース、権限 threads_basic / threads_read_replies / threads_manage_replies
  - リダイレクトURI に REDIRECT_URI（下）を登録
  - @ponshutagram_bar を Threads テスターに追加し、Threads アプリ側で招待を承認
"""
import os
import sys
import json
import subprocess
import urllib.parse
import urllib.request

APP_ID = os.environ.get("THREADS_APP_ID", "")
APP_SECRET = os.environ.get("THREADS_APP_SECRET", "")
REDIRECT_URI = os.environ.get("THREADS_REDIRECT_URI", "https://miyanism.github.io/ponshutagram-stories/")
SCOPES = "threads_basic,threads_read_replies,threads_manage_replies"
SERVICE = "ponshu-comment-reply"


def _json(req):
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def main():
    if not (APP_ID and APP_SECRET):
        print("THREADS_APP_ID と THREADS_APP_SECRET を環境変数に入れてから実行してください。")
        sys.exit(1)
    url = "https://threads.net/oauth/authorize?" + urllib.parse.urlencode({
        "client_id": APP_ID, "redirect_uri": REDIRECT_URI, "scope": SCOPES, "response_type": "code"})
    print("このURLをブラウザで開いて「許可」してください:\n" + url + "\n")
    back = input("許可したあと飛んだ先のURLを丸ごと貼って Enter: ").strip()
    code = urllib.parse.parse_qs(urllib.parse.urlparse(back).query).get("code", [back])[0]
    code = code.split("#")[0]

    short = _json(urllib.request.Request(
        "https://graph.threads.net/oauth/access_token", method="POST",
        data=urllib.parse.urlencode({"client_id": APP_ID, "client_secret": APP_SECRET,
                                     "grant_type": "authorization_code", "redirect_uri": REDIRECT_URI,
                                     "code": code}).encode()))
    long_ = _json("https://graph.threads.net/access_token?" + urllib.parse.urlencode({
        "grant_type": "th_exchange_token", "client_secret": APP_SECRET,
        "access_token": short["access_token"]}))
    token = long_["access_token"]
    days = int(long_.get("expires_in", 0)) // 86400

    me = _json("https://graph.threads.net/v1.0/me?" + urllib.parse.urlencode(
        {"fields": "id,username", "access_token": token}))
    print(f"取得OK: @{me.get('username')}（有効 約{days}日）")

    # 値はコマンドライン引数に載せず標準入力で渡す
    r = subprocess.run(["railway", "variables", "--service", SERVICE, "--skip-deploys",
                        "--set-from-stdin", "THREADS_ACCESS_TOKEN"],
                       input=token, capture_output=True, text=True)
    if r.returncode != 0:
        print("Railway への登録に失敗しました（トークンは表示しません）。railway login / link を確認してください。")
        print(r.stderr[-500:])
        sys.exit(1)
    print(f"Railway の {SERVICE} に THREADS_ACCESS_TOKEN を登録しました（次の15分のcronから有効）。")


if __name__ == "__main__":
    main()
