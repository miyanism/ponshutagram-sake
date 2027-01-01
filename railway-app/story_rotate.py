# -*- coding: utf-8 -*-
"""
story_rotate.py — ストーリーズ6枠/日ローテ投稿（Railway cron から実行）

毎日6枠（JST 14/16/17/19/20/22時 ＝ UTC 05/07/08/10/11/13時）に1枚ずつ、
画像セットを巡回してストーリーズに自動公開する。

cron想定（UTCで6時刻）:  0 5,7,8,10,11,13 * * *

メディア（画像／動画）:
  GitHub Pages で公開ホストしたメディアを巡回。一覧は docs/ig-stories/manifest.json
  （{"images": ["bio_01.jpg", ..., "story_01.mp4"]}）から読む。同じ枠が別日に再登場してOK（刷り込み運用）。
  メディアURL = STORY_IMAGE_BASE + <filename>（既定 https://miyanism.github.io/ponshutagram-sake/ig-stories/）
  画像(.jpg)／動画(.mp4)の別は story_publish.post_story がURL拡張子で自動判定（動画は非同期処理の完了待ちを内包）。

期間限定の差し込み（イベント告知など）:
  manifest.json に "overrides": [{"date":"2026-11-18","slot_jst":22,"file":"aramasa1125_1118.jpg"}] を足すと、
  JSTのその日付×その枠だけ通常ローテの代わりにそのファイルを出す。日付が過ぎれば自然に通常ローテへ戻る。

巡回インデックス（状態を持たない決定論的方式）:
  グローバル枠番号 = 日付序数 * 6 + その日の枠index(0..5)  →  画像 = images[番号 % 枚数]
  ＝毎投稿+1で進み、枚数を一周したら頭に戻る。cronが多重発火しても同じ枠なら同じ画像＝冪等寄り。

★安全ガード:
  STORY_PUBLISH=1 の時だけ実際に公開する（既定はコンテナ作成のみ＝非公開）。
  ＝「無人ローテON」はこの環境変数で最終有効化する（オーナー最終GO後にRailwayで 1 にする）。

失敗（トークン失効・API失敗）は無音にしない＝LINEでオーナーに通知（[[自動化の認証と失敗検知の設計原則]]）。

必要な環境変数:
  IG_ACCESS_TOKEN / IG_USER_ID / IG_GRAPH_BASE … story_publish.py と共有（Railway共有変数）
  STORY_PUBLISH      … "1" で本番公開（既定 未公開）
  STORY_IMAGE_BASE   … 省略可（画像公開URLのベース）
  LINE_CHANNEL_TOKEN / LINE_TO_USER_ID … 失敗通知先（共有変数）
"""
import os
import sys
import json
import datetime
import urllib.request

import story_publish  # 同ディレクトリ。post_story / IGAuthError を再利用

SLOTS_UTC = [5, 7, 8, 10, 11, 13]  # 6枠（UTC時）＝ JST 14/16/17/19/20/22時
# 差し込み専用の枠（UTC時）＝ JST 15/18時。overrides にその日×その枠の指定がある時だけ投稿し、無ければ何もしない。
# 通常ローテ（6枠/日）の巡回順は変えない。cron に 6,9 を足して使う（0 5,6,7,8,9,10,11,13 * * *）。
EXTRA_SLOTS_UTC = [6, 9]
# 定期のストーリーズを出さない日（JST）。2026-12-30 オーナー指示＝12/30・12/31は既存の分を止める。
# overrides（差し込み）はこの日でも出す。日付が過ぎれば自動で元に戻る。crowd_story.py も同じ一覧を見る。
PAUSE_DATES_JST = {"2026-12-30", "2026-12-31"} | {f"2027-01-{d:02d}" for d in range(1, 32)}
# 2027-01-01 オーナー指示「止めて」：1月版に入れ替えるまで12月の33本を止める（差し込み overrides は出る）。入れ替えの時にこの1月分を外す
IMAGE_BASE = os.environ.get(
    "STORY_IMAGE_BASE",
    "https://miyanism.github.io/ponshutagram-sake/ig-stories/")
# manifestも画像と同じGitHub Pagesの公開URLから取得する（RailwayのRoot=railway-appだと
# リポジトリ直下の docs/ はコンテナに入らないため。公開URLが唯一のソース＝画像と一元管理）。
MANIFEST_URL = IMAGE_BASE + "manifest.json"
DO_PUBLISH = os.environ.get("STORY_PUBLISH") == "1"

LINE_TOKEN = os.environ.get("LINE_CHANNEL_TOKEN", "")
LINE_TO = os.environ.get("LINE_TO_USER_ID", "")


def notify_line(msg: str):
    if not (LINE_TOKEN and LINE_TO):
        print("  [LINE未設定] " + msg.replace("\n", " / "))
        return
    body = json.dumps({"to": LINE_TO, "messages": [{"type": "text", "text": msg[:4900]}]}).encode()
    req = urllib.request.Request(
        "https://api.line.me/v2/bot/message/push", data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {LINE_TOKEN}"})
    try:
        urllib.request.urlopen(req, timeout=30)
    except Exception as e:
        print(f"  [LINE送信失敗] {e}")


def load_manifest() -> dict:
    with urllib.request.urlopen(MANIFEST_URL, timeout=30) as r:
        m = json.load(r)
    if not m.get("images"):
        raise RuntimeError(f"manifest の images が空: {MANIFEST_URL}")
    return m


def load_images() -> list:
    return load_manifest()["images"]


def find_override(now_utc: datetime.datetime, overrides: list):
    """期間限定の差し込み。manifest の overrides = [{"date":"YYYY-MM-DD","slot_jst":22,"file":"x.jpg"}]。
    JSTの日付×時刻（枠）が一致した時だけそのファイルを返す。日付が過ぎれば一致しなくなる＝自動で通常ローテに戻る
    （消し忘れ防止）。定刻外の手動実行は _nearest_slot と同じ丸めで枠を決める。"""
    if not overrides:
        return None
    jst = now_utc + datetime.timedelta(hours=9)
    if now_utc.hour in EXTRA_SLOTS_UTC:
        slot_utc = now_utc.hour          # 差し込み専用枠は丸めない（14時の指定を15時に食わせない）
    elif now_utc.hour in SLOTS_UTC:
        slot_utc = now_utc.hour
    else:
        slot_utc = SLOTS_UTC[_nearest_slot(now_utc.hour)]
    slot_jst = (slot_utc + 9) % 24
    for o in overrides:
        if o.get("date") == jst.date().isoformat() and int(o.get("slot_jst", -1)) == slot_jst:
            return o.get("file")
    return None


def is_paused(now_utc: datetime.datetime) -> bool:
    """定期のストーリーズを止める日（JST）か。"""
    return (now_utc + datetime.timedelta(hours=9)).date().isoformat() in PAUSE_DATES_JST


def pick_index(now_utc: datetime.datetime, n: int) -> int:
    """状態を持たない巡回index。今の時刻がどの枠かを判定し、日付序数×6＋枠index を n で割る。"""
    hour = now_utc.hour
    slot = SLOTS_UTC.index(hour) if hour in SLOTS_UTC else _nearest_slot(hour)
    global_slot = now_utc.date().toordinal() * len(SLOTS_UTC) + slot
    return global_slot % n


def _nearest_slot(hour: int) -> int:
    """定刻外（手動実行など）の保険: 一番近い枠に丸める。"""
    return min(range(len(SLOTS_UTC)), key=lambda i: abs(SLOTS_UTC[i] - hour))


def main():
    if not os.environ.get("IG_ACCESS_TOKEN"):
        print("[FATAL] IG_ACCESS_TOKEN 未設定")
        sys.exit(1)

    now = datetime.datetime.now(datetime.timezone.utc)
    try:
        manifest = load_manifest()
        images = manifest["images"]
        idx = pick_index(now, len(images))
        ov = find_override(now, manifest.get("overrides", []))
        if now.hour in EXTRA_SLOTS_UTC and not ov:
            print(f"[skip] {now.isoformat()} 差し込み専用枠（JST {(now.hour + 9) % 24}時）に指定なし＝投稿しない")
            return
        if is_paused(now) and not ov:
            print(f"[skip] {now.isoformat()} 定期分を止める日（PAUSE_DATES_JST）＝投稿しない")
            return
        fname = ov or images[idx]
        url = IMAGE_BASE + fname
        kind = "video" if fname.lower().endswith((".mp4", ".mov")) else "image"
        print(f"[start] {now.isoformat()} slot→idx={idx}/{len(images)} {kind}={fname} "
              f"{'OVERRIDE ' if ov else ''}publish={'ON' if DO_PUBLISH else 'OFF(dry)'}")
        res = story_publish.post_story(url, DO_PUBLISH)
        print(f"[done] {res}")
    except story_publish.IGAuthError as e:
        msg = f"❌ ストーリー自動投稿：トークン認可エラー（要再発行）\n{e}"
        print(f"[FATAL] {msg}")
        notify_line(msg)
        sys.exit(1)
    except Exception as e:
        msg = f"❌ ストーリー自動投稿に失敗\n{type(e).__name__}: {e}"
        print(f"[FATAL] {msg}")
        notify_line(msg)
        sys.exit(1)


if __name__ == "__main__":
    main()
