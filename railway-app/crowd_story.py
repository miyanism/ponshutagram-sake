# -*- coding: utf-8 -*-
"""
crowd_story.py — 第二のオフィス（@ponshutagram_sake）に混雑状況ストーリーズを毎時自動投稿（Railway cron）

営業日の JST 18:05〜23:05 の毎時（cron UTC: 5 9-14 * * *）に、LINE混雑bot（claude.line）の
GET /status を読み、占有卓数（全7卓）に応じた7段階の画像から1枚をストーリーズに投稿する。
TableCheck には新しく接続しない（LINE botが15〜30分おきに読んだ結果を使うだけ）。

段階→画像（「満席」の語は出さない＝7以上・ご予約で満席の夜は「大変混雑しております」の crowd_7）:
  0→crowd_0 / 1→crowd_1 / 2→crowd_2 / 3→crowd_3 / 4→crowd_4 / 5〜6→crowd_5 / 7以上・予約満席→crowd_7

投稿しない条件:
  - currentGroups == -1（休業日）                         … 無音でスキップ
  - 火曜 23時台（LINE botと同じく営業終了扱い）            … 無音でスキップ
  - JST 18〜23時の外（手動実行の保険）                     … 無音でスキップ
  - lastCheck が40分以上古い／lastCheck より新しい lastCheckError がある … オーナーLINEに通知してスキップ
    （LINE bot は成功しても lastCheckError を消さないので、時刻を比べて新しい時だけエラー扱い）

★安全ガード:
  - 投稿先は IG_SAKE_ACCESS_TOKEN（sake 専用の変数）だけ。bar の IG_ACCESS_TOKEN には絶対にフォールバックしない。
  - 公開前に /me の username が IG_SAKE_USERNAME（既定 ponshutagram_sake）と一致するか確かめる。違えば止める。
  - CROWD_STORY_PUBLISH=1 の時だけ本番公開（既定はコンテナ作成のみ＝非公開）。bar の STORY_PUBLISH とは別。

必要な環境変数:
  IG_SAKE_ACCESS_TOKEN  … @ponshutagram_sake の content_publish 入り長期トークン
  IG_SAKE_USERNAME      … 省略可（既定 ponshutagram_sake）
  CROWD_STORY_PUBLISH   … "1" で本番公開（既定 未公開）
  CROWD_IMAGE_BASE      … 省略可（画像の公開URLのベース。crowd_N.jpg をこの下に置く）
  CROWD_STATUS_URL      … 省略可（LINE混雑botの /status）
  CROWD_MAX_AGE_MIN     … 省略可（鮮度の閾値・分。既定 40）
  RAILWAY_TOKEN         … 週1回（月曜18時台）のトークン自動更新で、共有変数 IG_SAKE_ACCESS_TOKEN を上書きするため
  LINE_CHANNEL_TOKEN / LINE_TO_USER_ID … 失敗通知先（共有変数）

使い方（ローカル検証）:
  python crowd_story.py --dry            … /status を読んで、出す画像を表示するだけ（IGに触らない）
  python crowd_story.py --groups 3 --dry … 段階の判定だけ試す
"""
import os
import sys
import json
import argparse
import datetime
import urllib.parse
import urllib.request

import story_publish  # post_story / IGAuthError / _api_get を再利用（投稿先だけ sake に差し替える）
import story_rotate   # notify_line を再利用

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

UTC = datetime.timezone.utc
JST = datetime.timezone(datetime.timedelta(hours=9))

STATUS_URL = os.environ.get(
    "CROWD_STATUS_URL", "https://ponshutagram-line-bot-production.up.railway.app/status")
IMAGE_BASE = os.environ.get(
    "CROWD_IMAGE_BASE", "https://miyanism.github.io/ponshutagram-stories/crowd/")
MAX_AGE_MIN = int(os.environ.get("CROWD_MAX_AGE_MIN", "40"))
SAKE_TOKEN = os.environ.get("IG_SAKE_ACCESS_TOKEN", "")
SAKE_USERNAME = os.environ.get("IG_SAKE_USERNAME", "ponshutagram_sake")
DO_PUBLISH = os.environ.get("CROWD_STORY_PUBLISH") == "1"

MAX_TABLES = 7          # 店内の総卓数（LINE botの MAX_TABLES と同じ）
OPEN_HOURS_JST = range(18, 24)  # 18〜23時台
TAG = "第二のオフィス 混雑ストーリーズ"


def stage_file(groups: int, night_tables: int) -> str:
    """占有卓数→画像ファイル名。予約満席の夜（nightTables>=7）も「大変混雑」の crowd_7。"""
    if groups >= MAX_TABLES or night_tables >= MAX_TABLES:
        return "crowd_7.jpg"
    if groups >= 5:
        return "crowd_5.jpg"
    return f"crowd_{max(groups, 0)}.jpg"


def _parse_time(s):
    if not s:
        return None
    try:
        return datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def decide(status: dict, now_utc: datetime.datetime):
    """/status と現在時刻から (action, detail) を返す。
    action: "post"（detail=ファイル名）/ "skip"（detail=理由・無音）/ "alert"（detail=理由・LINE通知）"""
    jst = now_utc.astimezone(JST)
    if jst.hour not in OPEN_HOURS_JST:
        return "skip", f"営業時間外（JST {jst:%H:%M}）"
    if story_rotate.is_paused(now_utc):
        return "skip", "定期分を止める日（PAUSE_DATES_JST）"
    if jst.weekday() == 1 and jst.hour >= 23:  # 火曜23時以降＝営業終了（LINE botと同じ判定）
        return "skip", "火曜23時以降＝営業終了"

    groups = status.get("currentGroups")
    if groups == -1:
        return "skip", "休業日（currentGroups=-1）"

    last = status.get("lastCheck") or {}
    last_t = _parse_time(last.get("time"))
    err = status.get("lastCheckError") or {}
    err_t = _parse_time(err.get("time"))
    if err_t and (last_t is None or err_t > last_t):
        return "alert", f"LINE混雑botの直近チェックがエラー: {str(err.get('error'))[:200]}"
    if last_t is None:
        return "alert", "LINE混雑botの lastCheck が空（再起動直後など）"
    age_min = (now_utc - last_t).total_seconds() / 60
    if age_min >= MAX_AGE_MIN:
        return "alert", f"LINE混雑botのデータが {int(age_min)}分前のまま（{MAX_AGE_MIN}分以上古い）"
    if last.get("closed"):
        return "skip", "休業日（lastCheck.closed）"
    if not isinstance(groups, int) or groups < 0:
        return "alert", f"currentGroups が想定外: {groups!r}"

    return "post", stage_file(groups, int(last.get("nightTables") or 0))


REFRESH_WEEKDAY_JST = 0   # 月曜
REFRESH_HOUR_JST = 18     # 18:05 の回でだけ更新（週1回）


def maybe_refresh_sake_token(now_utc: datetime.datetime):
    """週1回（月曜18時台の回）、sake の長期トークンを延長し、共有変数 IG_SAKE_ACCESS_TOKEN を上書きする。
    bar の ig_token_refresh.py の関数を再利用（既存サービス・bar の変数には触らない）。
    休業日でも走る（投稿判定より前）。失敗してもこの回の投稿は止めず、LINE で知らせる。"""
    global SAKE_TOKEN
    jst = now_utc.astimezone(JST)
    if not (jst.weekday() == REFRESH_WEEKDAY_JST and jst.hour == REFRESH_HOUR_JST):
        return
    import ig_token_refresh as itr
    try:
        if not itr.RAILWAY_TOKEN:
            raise RuntimeError("RAILWAY_TOKEN 未設定（トークン自動更新ができない）")
        res = itr.refresh_token(SAKE_TOKEN)
        new_token = res["access_token"]
        expiry = itr.expiry_from_now(int(res["expires_in"]), now_utc)
        itr.railway_upsert_shared("IG_SAKE_ACCESS_TOKEN", new_token)
        SAKE_TOKEN = new_token
        msg = f"🔑 {TAG}：@{SAKE_USERNAME} のトークンを更新しました（期限 {expiry.astimezone(JST):%Y-%m-%d}）"
        print(msg)
        story_rotate.notify_line(msg)
    except Exception as e:
        msg = (f"❌ {TAG}：@{SAKE_USERNAME} のトークン自動更新に失敗（このままだと約60日で失効）\n"
               f"{type(e).__name__}: {str(e)[:300]}")
        print(f"[WARN] {msg}")
        story_rotate.notify_line(msg)


def fetch_status() -> dict:
    with urllib.request.urlopen(STATUS_URL, timeout=30) as r:
        return json.load(r)


def use_sake_account() -> str:
    """story_publish の投稿先を sake に切り替え、/me の username を確かめて IG user_id を返す。"""
    if not SAKE_TOKEN:
        raise RuntimeError("IG_SAKE_ACCESS_TOKEN 未設定")
    if SAKE_TOKEN == os.environ.get("IG_ACCESS_TOKEN"):
        raise RuntimeError("IG_SAKE_ACCESS_TOKEN が bar のトークンと同じ（投稿先の取り違え防止で停止）")
    story_publish.TOKEN = SAKE_TOKEN
    me = story_publish._api_get("me", {"fields": "user_id,username"})
    if me.get("username") != SAKE_USERNAME:
        raise RuntimeError(f"トークンのアカウントが @{me.get('username')}（期待 @{SAKE_USERNAME}）")
    uid = str(me.get("user_id") or os.environ.get("IG_SAKE_USER_ID") or "")
    if not uid:
        raise RuntimeError("/me から user_id が取れない（IG_SAKE_USER_ID で指定可）")
    story_publish.IG_USER_ID = uid
    return uid


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true", help="IGに触らず、出す画像を表示するだけ")
    ap.add_argument("--groups", type=int, help="（検証用）占有卓数を指定して判定だけ試す")
    args = ap.parse_args()

    now = datetime.datetime.now(UTC)
    if args.groups is not None:
        print(f"[stage] groups={args.groups} → {stage_file(args.groups, 0)}")
        return

    if not args.dry and SAKE_TOKEN:
        maybe_refresh_sake_token(now)

    try:
        status = fetch_status()
    except Exception as e:
        msg = f"❌ {TAG}：LINE混雑botの /status が読めない＝投稿しません\n{type(e).__name__}: {e}"
        print(f"[FATAL] {msg}")
        if not args.dry:
            story_rotate.notify_line(msg)
        sys.exit(1)

    action, detail = decide(status, now)
    print(f"[decide] {now.astimezone(JST):%m/%d %H:%M} JST groups={status.get('currentGroups')} "
          f"nightTables={(status.get('lastCheck') or {}).get('nightTables')} → {action}: {detail}")
    if action == "skip":
        return
    if action == "alert":
        msg = f"⚠️ {TAG}：今回は投稿しませんでした\n{detail}"
        if not args.dry:
            story_rotate.notify_line(msg)
        return  # データ側の問題＝このcronのクラッシュ扱いにはしない（LINEで知らせる）

    url = IMAGE_BASE + detail
    if args.dry:
        print(f"[dry] 投稿するなら {url}（IGには触っていません）")
        return
    try:
        uid = use_sake_account()
        print(f"[start] @{SAKE_USERNAME} (user_id={uid}) image={url} "
              f"publish={'ON' if DO_PUBLISH else 'OFF(コンテナ作成のみ)'}")
        res = story_publish.post_story(url, DO_PUBLISH)
        print(f"[done] {res}")
    except story_publish.IGAuthError as e:
        msg = f"❌ {TAG}：トークン認可エラー（要再発行）\n{e}"
        print(f"[FATAL] {msg}")
        story_rotate.notify_line(msg)
        sys.exit(1)
    except Exception as e:
        msg = f"❌ {TAG}：投稿に失敗\n{type(e).__name__}: {e}"
        print(f"[FATAL] {msg}")
        story_rotate.notify_line(msg)
        sys.exit(1)


if __name__ == "__main__":
    main()
