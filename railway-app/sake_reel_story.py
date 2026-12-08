# -*- coding: utf-8 -*-
"""
sake_reel_story.py — 第二のオフィス（@ponshutagram_sake）の公開済みリールを、毎日12:00 JSTにストーリーズへ1本（Railway cron）

オーナー決定（2026-12-07・申し送り from second-brain）:
  - 毎日（休業日も含む）12:00 JST（cron UTC: 0 3 * * *）に1本。中身はそのまま（加工・文字・スタンプなし）。
  - 素材は @ponshutagram_sake の公開済みリールだけ。
      1) 前日（JST）に公開された新しいリールがあれば、それ（複数なら一番新しいもの）
      2) 無ければ、ストーリーズに流していないリール（新しい順）→ 全部流し済みなら、流した日が一番古いもの
  - 長さ超過などでストーリーズにできないリール（動画コンテナが ERROR）は飛ばして次の候補へ（ログとLINEに残す）。
  - 混雑ストーリーズ（crowd-story・18〜23時）や bar のストーリーズとは別枠。

流した記録（状態）:
  Railway のサービス変数 SAKE_REEL_STORY_STATE（JSON）に置く。cron のコンテナは毎回まっさらなので、
  実行時に GraphQL で読み、投稿後に書き戻す（skipDeploys）。
    {"last_run": "YYYY-MM-DD", "posted": {"<reel media_id>": "YYYY-MM-DD", ...}}
  last_run が今日（JST）なら投稿しない＝手動実行とcronの二重投稿を防ぐ。

★安全ガード（crowd_story と同じ）:
  - 投稿先は IG_SAKE_ACCESS_TOKEN だけ。bar の IG_ACCESS_TOKEN にはフォールバックしない。
  - /me の username が ponshutagram_sake であることを確かめてから投稿。
  - SAKE_REEL_STORY_PUBLISH=1 の時だけ公開（既定はコンテナ作成まで＝非公開）。
  - 公開後のリトライはしない（二重投稿防止）。失敗は LINE で知らせる。

使い方:
  python sake_reel_story.py --dry          … 候補リールと選ばれる1本を表示するだけ（IGに書き込まない・状態も書かない）
  python sake_reel_story.py --now          … 12時台以外でも実行（初回の手動1回用）
"""
import os
import sys
import json
import argparse
import datetime

import story_publish
import story_rotate          # notify_line
import crowd_story           # use_sake_account（/me 確認つきで投稿先を sake に切り替え）
import ig_token_refresh as itr  # railway_gql

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

UTC = datetime.timezone.utc
JST = datetime.timezone(datetime.timedelta(hours=9))

DO_PUBLISH = os.environ.get("SAKE_REEL_STORY_PUBLISH") == "1"
STATE_VAR = "SAKE_REEL_STORY_STATE"
SERVICE_ID = os.environ.get("RAILWAY_SERVICE_ID", "")   # Railway が自動で入れる（このサービス自身）
RUN_HOUR_JST = 12
MAX_TRIES = 3          # 1回の実行で試すリールの最大数（ERROR で飛ばす分を含む）
TAG = "第二のオフィス リール→ストーリーズ"


# ---------- 選定（純粋関数・テスト対象） ----------

def _jst_date(ts: str) -> str:
    """IG の timestamp（例 2026-12-07T10:00:00+0000）→ JST の YYYY-MM-DD。"""
    s = ts.replace("Z", "+00:00")
    if len(s) >= 5 and s[-5] in "+-" and s[-3] != ":":
        s = s[:-2] + ":" + s[-2:]
    return datetime.datetime.fromisoformat(s).astimezone(JST).date().isoformat()


def is_reel(m: dict) -> bool:
    return m.get("media_product_type") == "REELS" and m.get("media_type") == "VIDEO" and bool(m.get("media_url"))


def order_candidates(media: list, posted: dict, today_jst: str) -> list:
    """投稿候補のリールを優先順に並べて返す。"""
    reels = [m for m in media if is_reel(m)]
    yesterday = (datetime.date.fromisoformat(today_jst) - datetime.timedelta(days=1)).isoformat()
    by_new = sorted(reels, key=lambda m: m["timestamp"], reverse=True)
    first = [m for m in by_new if _jst_date(m["timestamp"]) == yesterday and m["id"] not in posted]
    never = [m for m in by_new if m["id"] not in posted and m not in first]
    done = sorted([m for m in reels if m["id"] in posted], key=lambda m: (posted[m["id"]], m["timestamp"]))
    return first + never + done


# ---------- 状態（Railway サービス変数） ----------

def load_state() -> dict:
    if not (itr.RAILWAY_TOKEN and SERVICE_ID):
        raise RuntimeError("RAILWAY_TOKEN / RAILWAY_SERVICE_ID が無い＝流した記録を読めない")
    q = ("query($p:String!,$e:String!,$s:String!){ variables(projectId:$p, environmentId:$e, serviceId:$s, unrendered:true) }")
    r = itr.railway_gql(q, {"p": itr.PROJECT_ID, "e": itr.ENVIRONMENT_ID, "s": SERVICE_ID})
    raw = ((r.get("data") or {}).get("variables") or {}).get(STATE_VAR)
    if not raw:
        return {"last_run": "", "posted": {}}
    st = json.loads(raw)
    st.setdefault("last_run", "")
    st.setdefault("posted", {})
    return st


def save_state(st: dict) -> None:
    q = "mutation($in:VariableUpsertInput!){ variableUpsert(input:$in) }"
    r = itr.railway_gql(q, {"in": {"projectId": itr.PROJECT_ID, "environmentId": itr.ENVIRONMENT_ID,
                                   "serviceId": SERVICE_ID, "name": STATE_VAR,
                                   "value": json.dumps(st, ensure_ascii=False, separators=(",", ":")),
                                   "skipDeploys": True}})
    if (r.get("data") or {}).get("variableUpsert") is not True:
        raise RuntimeError(f"状態の書き込みに失敗: {json.dumps(r, ensure_ascii=False)[:200]}")


# ---------- IG ----------

def fetch_media(uid: str) -> list:
    res = story_publish._api_get(f"{uid}/media", {
        "fields": "id,media_type,media_product_type,media_url,timestamp,permalink,caption", "limit": 100})
    return res.get("data") or []


def try_post(m: dict) -> dict:
    """1本をストーリーズへ。動画コンテナが ERROR（長さ超過など）なら ValueError で返して次の候補へ。"""
    cid = story_publish.create_video_story_container(m["media_url"])
    print(f"[container] creation_id={cid} reel={m['id']} {m.get('permalink')}")
    if not DO_PUBLISH:
        print("[dry] SAKE_REEL_STORY_PUBLISH 未設定のため公開しません（コンテナ作成のみ・非公開）")
        return {"creation_id": cid, "published": False}
    try:
        story_publish.wait_container_finished(cid)
    except RuntimeError as e:
        if "status_code=ERROR" in str(e) or "status_code=EXPIRED" in str(e):
            raise ValueError(str(e)[:300]) from e
        raise
    mid = story_publish.publish_container(cid)
    print(f"[published] media_id={mid}  ★ストーリーに公開されました")
    return {"creation_id": cid, "media_id": mid, "published": True}


def _label(m: dict) -> str:
    cap = (m.get("caption") or "").replace("\n", " ")[:30]
    return f"{_jst_date(m['timestamp'])}公開「{cap}」{m.get('permalink', '')}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true", help="候補を表示するだけ（IG・状態に書き込まない）")
    ap.add_argument("--now", action="store_true", help="12時台以外でも実行（初回の手動実行用）")
    args = ap.parse_args()

    now = datetime.datetime.now(UTC)
    jst = now.astimezone(JST)
    today = jst.date().isoformat()
    if not (args.now or args.dry) and jst.hour != RUN_HOUR_JST:
        print(f"[skip] JST {jst:%H:%M} は12時台ではない（--now で手動実行）")
        return

    try:
        st = {"last_run": "", "posted": {}} if (args.dry and not SERVICE_ID) else load_state()
        if st["last_run"] == today and not args.dry:
            print(f"[skip] 今日（{today}）はもう流した＝二重投稿しない")
            return
        uid = crowd_story.use_sake_account()
        cands = order_candidates(fetch_media(uid), st["posted"], today)
    except Exception as e:
        msg = f"❌ {TAG}：準備で失敗＝今日は流していません\n{type(e).__name__}: {str(e)[:300]}"
        print(f"[FATAL] {msg}")
        if not args.dry:
            story_rotate.notify_line(msg)
        sys.exit(1)

    print(f"[cands] {len(cands)}本（先頭から試す）")
    for m in cands[:5]:
        print(f"  - {m['id']} {_label(m)} 流した日={st['posted'].get(m['id'], 'なし')}")
    if not cands:
        msg = f"⚠️ {TAG}：公開済みリールが見つからない＝今日は流していません"
        print(msg)
        if not args.dry:
            story_rotate.notify_line(msg)
        return
    if args.dry:
        print(f"[dry] 今日流すなら: {cands[0]['id']} {_label(cands[0])}")
        return

    skipped = []
    for m in cands[:MAX_TRIES]:
        try:
            res = try_post(m)
        except ValueError as e:
            print(f"[skip-reel] {m['id']} はストーリーズにできない（長さ超過など）: {e}")
            skipped.append(f"{_label(m)}：{str(e)[:120]}")
            continue
        except Exception as e:
            msg = f"❌ {TAG}：投稿に失敗\n{_label(m)}\n{type(e).__name__}: {str(e)[:300]}"
            print(f"[FATAL] {msg}")
            story_rotate.notify_line(msg)
            sys.exit(1)
        if not res.get("published"):
            return  # 非公開テスト＝状態は書かない
        st["last_run"] = today
        st["posted"][m["id"]] = today
        try:
            save_state(st)
        except Exception as e:
            story_rotate.notify_line(f"⚠️ {TAG}：投稿はできたが、流した記録の保存に失敗（明日同じリールが出るかも）\n{e}")
        if skipped:
            story_rotate.notify_line(f"⚠️ {TAG}：ストーリーズにできないリールを飛ばしました\n" + "\n".join(skipped))
        print(f"[done] {today} {_label(m)} media_id={res['media_id']}")
        return

    msg = f"❌ {TAG}：候補{len(skipped)}本すべてストーリーズにできず＝今日は流していません\n" + "\n".join(skipped)
    print(f"[FATAL] {msg}")
    story_rotate.notify_line(msg)
    sys.exit(1)


if __name__ == "__main__":
    main()
