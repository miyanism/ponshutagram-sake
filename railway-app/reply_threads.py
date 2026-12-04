# -*- coding: utf-8 -*-
"""
reply_threads.py  —  Railway cron 実行（案: */15 * * * *）

Threads（@ponshutagram_bar）の投稿についた返信（コメント）を取得し、
IG返信bot（reply_comments.py）と同じ仕組みで返信する。

  - 分類（auto / review / skip）・文体・議論の軸・常連の扱い・検証パスは reply_comments.py をそのまま使う
    （SYSTEM_PROMPT / ANALYZE_INSTRUCTION / analyze_comment / verify_reply / notify_review）。
  - review は IG と同じ LINE の通知先へ。本文に「🧵Threads」の印を付ける。
  - 投稿の文脈は、API で取った Threads 投稿の本文そのもの（最後の行のタグ `投稿:threads/YYYY-MM-DD_N` は除く）。
    second-brain は読まない（クラウド実行のため）。

IG版から変えたところ:
  - 二重返信防止: IG は「返信が1件でも付いていればスキップ」だったが、Threads API は返信の作者が取れるので
    「自分（店）がそのコメントに返信済みならスキップ」にした（他の人の返信が付いていても対象にする）。
  - ラリー: 店の返信にさらに付いた返信は is_rally として必ず review に回す（IG は作者が取れないので未対応だった）。
  - DRY_RUN 中は LINE に送らずコンソールに出すだけ（THREADS_DRY_RUN_NOTIFY=1 で送る）。
  - state は threads_state.json（IG とは別ファイル）。

必要な環境変数:
  THREADS_ACCESS_TOKEN  … Threads の長期アクセストークン
                           （threads_basic / threads_read_replies / threads_manage_replies）
  ANTHROPIC_API_KEY     … Claude API キー
  THREADS_REPLY_AFTER   … 省略可。この時刻以前の返信は無視（例 "2026-12-03T15:00:00+0000"＝12/4 0:00 JST）
  THREADS_LOOKBACK      … 省略可。直近何件の投稿を巡回するか（既定 15）
  DRY_RUN               … "1" なら生成だけして投稿しない
  REGULAR_USERNAMES / LINE_CHANNEL_TOKEN / LINE_TO_USER_ID / STATE_DIR … IG版と共通

ローカル試験（API なし）:
  python reply_threads.py --fixture fixture.json
  fixture = {"post": {"id","text","permalink"}, "comments": [{"id","username","text","timestamp"}]}
"""
import os
import re
import sys
import json
import time
import urllib.parse
import urllib.request
import urllib.error

import reply_comments as rc  # 文体・分類・検証・通知を共有（.env.local の読込もここで済む）

GRAPH = os.environ.get("THREADS_GRAPH_BASE", "https://graph.threads.net/v1.0")
TOKEN = os.environ.get("THREADS_ACCESS_TOKEN", "")
LOOKBACK = int(os.environ.get("THREADS_LOOKBACK", "15"))
DRY_RUN = os.environ.get("DRY_RUN") == "1"
REPLY_AFTER = os.environ.get("THREADS_REPLY_AFTER", "")
DRY_RUN_NOTIFY = os.environ.get("THREADS_DRY_RUN_NOTIFY") == "1"
# 既定は IG と同じ「auto は自動公開・微妙なものだけ review」（2026-12-04 オーナー決定）。
# "1" にすると auto も公開せず全件 review（本人判定）に回す（様子見したい時の非常スイッチ）。
ALL_REVIEW = os.environ.get("THREADS_ALL_REVIEW", "0") == "1"

STATE_PATH = os.path.join(os.environ.get("STATE_DIR", os.path.dirname(__file__)), "threads_state.json")

THREADS_TAG = re.compile(r"投稿:threads/([^\s#、。,]+)")


# ---------------- Threads API ----------------
def api_get(path: str, params: dict) -> dict:
    params = dict(params)
    params["access_token"] = TOKEN
    url = f"{GRAPH}/{path}?{urllib.parse.urlencode(params)}"
    return rc._api_call(lambda: urllib.request.urlopen(url, timeout=30), f"GET {path}")


def api_post(path: str, data: dict) -> dict:
    data = dict(data)
    data["access_token"] = TOKEN
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(f"{GRAPH}/{path}", data=body, method="POST")
    return rc._api_call(lambda: urllib.request.urlopen(req, timeout=30), f"POST {path}")


def fetch_me() -> dict:
    return api_get("me", {"fields": "id,username"})


def fetch_recent_posts() -> list:
    res = api_get("me/threads", {
        "fields": "id,text,timestamp,permalink,media_type,is_quote_post",
        "limit": LOOKBACK,
    })
    # リポスト（REPOST_FACADE）は自分の投稿ではないので除く
    return [p for p in res.get("data", []) if p.get("media_type") != "REPOST_FACADE"]


def fetch_conversation(post_id: str, max_pages: int = 5) -> list:
    """投稿の下の返信を全階層で取る（/conversation）。"""
    out = []
    res = api_get(f"{post_id}/conversation", {
        "fields": "id,text,username,timestamp,replied_to,is_reply_owned_by_me,hide_status",
        "reverse": "false",
        "limit": 100,
    })
    for _ in range(max_pages):
        out.extend(res.get("data", []))
        nxt = (res.get("paging") or {}).get("next")
        if not nxt:
            break
        res = rc._api_call(lambda: urllib.request.urlopen(nxt, timeout=30), f"GET {post_id}/conversation(next)")
    return out


def publish_reply(reply_to_id: str, text: str) -> str:
    """Threads の返信は2段階: コンテナ作成 → 公開。"""
    c = api_post("me/threads", {"media_type": "TEXT", "text": text, "reply_to_id": reply_to_id})
    time.sleep(3)
    p = api_post("me/threads_publish", {"creation_id": c["id"]})
    return p.get("id", "")


# ---------------- 文脈 ----------------
def post_tag(text: str) -> str:
    m = THREADS_TAG.search(text or "")
    return f"threads/{m.group(1)}" if m else "threads/タグなし"


def build_threads_context(post_text: str) -> str:
    body_text = "\n".join(ln for ln in (post_text or "").splitlines()
                          if not THREADS_TAG.search(ln)).strip()
    body = ("【返信トーン指針】この投稿はThreadsのテキスト投稿（店主ミヤーンの短い考え・つぶやき）。"
            "動画やリールではない。コメントは投稿の考えへの共感・反論・補足・言葉遊びが中心。"
            "軽い共感や言葉遊びには盛り上げ役のトーンで短く返し、反論・論戦には下の投稿本文に立脚して"
            "信念を持って応じる（論破・攻撃はしない）。投稿本文に無い数字・固有名詞・事実は創作しない。"
            "相手が正しい知識を足してくれたら、素直に受け取って面白がる（言い返さない・投稿を守るために反例を否定しない）。"
            "★コメントが投稿の主張への反例・訂正・知識の補足・注文（〜すべき）なら、tier は必ず review にする。\n\n"
            f"投稿本文:\n{body_text or '（本文なし）'}")
    return (f"{body}\n\n【店舗情報（聞かれた時だけ・確定値）】\n{rc.STORE_FACTS}"
            f"\n\n【誤情報の固定訂正（最優先・厳守）】\n{rc.FACT_CONSTANTS}")


# ---------------- state ----------------
def load_state() -> dict:
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH, encoding="utf-8") as f:
            d = json.load(f)
        return {"handled": set(d.get("handled", [])), "replied": set(d.get("replied", []))}
    return {"handled": set(), "replied": set()}


def save_state(state: dict):
    os.makedirs(os.path.dirname(STATE_PATH) or ".", exist_ok=True)
    out = {"handled": sorted(state["handled"])[-5000:], "replied": sorted(state["replied"])[-5000:]}
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)


def notify(item: dict):
    item = dict(item)
    item["tag"] = f"🧵Threads {item['tag']}"
    if DRY_RUN and not DRY_RUN_NOTIFY:
        print("    [DRY_RUN: LINE送信なし]")
        return
    rc.notify_review(item)


# ---------------- 本体 ----------------
def classify_items(post_id: str, items: list, own_username: str):
    """conversation を「対象コメント」に仕分ける。
    戻り値: [(item, is_rally, is_followup)]"""
    def mine(x):
        return x.get("is_reply_owned_by_me") or (x.get("username") or "").lower() == own_username.lower()

    by_id = {x["id"]: x for x in items}
    own_ids = {x["id"] for x in items if mine(x)}
    answered = {(x.get("replied_to") or {}).get("id") for x in items if mine(x)}
    replied_users = {(by_id.get(t) or {}).get("username", "").lower() for t in answered if t in by_id}

    out = []
    for x in items:
        if mine(x) or x.get("hide_status") not in (None, "NOT_HUSHED", "UNHUSHED"):
            continue
        parent = (x.get("replied_to") or {}).get("id")
        is_top = parent == post_id
        is_rally = parent in own_ids
        if not (is_top or is_rally):
            continue  # 他の人どうしのやり取りには入らない
        if x["id"] in answered:
            continue  # 店が返信済み（手動を含む）
        is_followup = (x.get("username") or "").lower() in replied_users
        out.append((x, is_rally, is_followup))
    return out


def handle(item, is_rally, is_followup, context, tag, permalink, post_id, state, counts):
    cid = item["id"]
    username = item.get("username") or "?"
    text = (item.get("text") or "").strip()
    if not text:
        return
    is_regular = username.lower() in rc.REGULAR_USERNAMES

    try:
        res = rc.analyze_comment(text, context, is_rally=is_rally, is_followup=is_followup,
                                 is_regular=is_regular)
    except Exception as e:
        print(f"  [warn] 分析失敗（次回再試行）: @{username} {type(e).__name__}: {e}")
        return
    label = res.get("label", "不明")
    tier = res.get("tier", "review")
    reply = (res.get("reply") or "").strip()
    reflection = res.get("reflection", "")

    if is_followup and label == "称賛" and not is_rally:
        print(f"  [rally-close] ({tag}) @{username}: {text[:30]}")
        counts["skipped"] += 1
        state["handled"].add(cid)
        return

    if tier == "skip" or not reply:
        print(f"  [skip] ({tag}) [{label}] @{username}: {text[:40]}")
        counts["skipped"] += 1
        state["handled"].add(cid)
        return

    if tier == "auto":
        try:
            v = rc.verify_reply(text, context, reply, is_regular=is_regular)
        except Exception as e:
            v = {"verdict": "escalate", "revised_reply": "", "issues": f"検証API失敗: {type(e).__name__}"}
        verdict = v.get("verdict", "escalate")
        if verdict == "ok":
            final = reply
        elif verdict == "revise" and (v.get("revised_reply") or "").strip():
            final = v["revised_reply"].strip()
        else:
            print(f"  [auto→REVIEW] ({tag}) [{label}] @{username}: {text[:40]}\n"
                  f"      案: {reply}\n      理由: {v.get('issues','')}")
            notify({"tag": tag, "label": f"{label}・要確認", "username": username, "comment": text,
                    "reply": reply, "reflection": f"{reflection}\n⚠️検証: {v.get('issues','')}",
                    "permalink": permalink})
            counts["review"] += 1
            state["handled"].add(cid)
            return
        v_mark = "検証ok" if verdict == "ok" else "検証→修正"
        if ALL_REVIEW:
            print(f"  [auto候補→REVIEW/{v_mark}] ({tag}) [{label}] @{username}: {text[:40]}\n      案: {final}")
            notify({"tag": tag, "label": f"{label}・auto候補", "username": username, "comment": text,
                    "reply": final, "reflection": f"{reflection}\n（立ち上げ期間のため全件確認）",
                    "permalink": permalink})
            counts["review"] += 1
            state["handled"].add(cid)
            return
        print(f"  [auto/{v_mark}] ({tag}) [{label}] @{username}: {text[:40]}\n      → {final}")
        if not DRY_RUN:
            try:
                publish_reply(cid, final)
            except rc.IGAuthError as e:
                print(f"[FATAL] Threads認可エラー: {e}")
                sys.exit(1)
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, KeyError) as e:
                print(f"  [warn] 自動返信の投稿失敗→手動対応へ: {e}")
                notify({"tag": tag, "label": f"{label}・自動返信失敗", "username": username,
                        "comment": text, "reply": final,
                        "reflection": f"{reflection}\n⚠️ APIエラーで自動投稿できず。手動で返信してください。",
                        "permalink": permalink})
                counts["review"] += 1
                state["handled"].add(cid)
                return
        counts["auto"] += 1
        state["handled"].add(cid)
        state["replied"].add(f"{post_id}:{username.lower()}")
    else:
        print(f"  [REVIEW] ({tag}) [{label}{'・ラリー' if is_rally else ''}] @{username}: {text[:40]}\n"
              f"      案: {reply}\n      {reflection}")
        notify({"tag": tag, "label": label + ("・ラリー" if is_rally else ""), "username": username,
                "comment": text, "reply": reply, "reflection": reflection, "permalink": permalink})
        counts["review"] += 1
        state["handled"].add(cid)


def run_fixture(path: str):
    global DRY_RUN
    DRY_RUN = True
    with open(path, encoding="utf-8") as f:
        fx = json.load(f)
    post = fx["post"]
    context = build_threads_context(post.get("text", ""))
    tag = post_tag(post.get("text", ""))
    state = {"handled": set(), "replied": set()}
    counts = {"auto": 0, "review": 0, "skipped": 0}
    print(f"[fixture] {tag} comments={len(fx['comments'])} regulars={len(rc.REGULAR_USERNAMES)}人")
    for c in fx["comments"]:
        handle(c, c.get("is_rally", False), False, context, tag, post.get("permalink", ""),
               post.get("id", "fx"), state, counts)
    print(f"[done] auto={counts['auto']}, review={counts['review']}, skipped={counts['skipped']}")


def main():
    if not TOKEN:
        # トークン設定前は何もしない（IG返信botと同じサービスで続けて動くため、落とさない）
        print("[threads] THREADS_ACCESS_TOKEN 未設定のためスキップ")
        return
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("[FATAL] ANTHROPIC_API_KEY が未設定")
        sys.exit(1)
    state = load_state()
    counts = {"auto": 0, "review": 0, "skipped": 0}
    backlog = 0
    try:
        me = fetch_me()
        posts = fetch_recent_posts()
    except rc.IGAuthError as e:
        print(f"[FATAL] Threads認可エラー: {e}")
        sys.exit(1)
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as e:
        print(f"[warn] 投稿取得が一時失敗（次回再試行）: {e}")
        return
    own = me.get("username", "")
    print(f"[start] threads=@{own} posts={len(posts)} dry_run={DRY_RUN} "
          f"reply_after={REPLY_AFTER or '(なし)'} regulars={len(rc.REGULAR_USERNAMES)}人")

    for p in posts:
        tag = post_tag(p.get("text", ""))
        context = build_threads_context(p.get("text", ""))
        try:
            items = fetch_conversation(p["id"])
        except rc.IGAuthError as e:
            print(f"[FATAL] Threads認可エラー: {e}")
            sys.exit(1)
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as e:
            print(f"  [warn] 返信取得失敗（この投稿をスキップ）: ({tag}) {e}")
            continue
        for x, is_rally, is_followup in classify_items(p["id"], items, own):
            if x["id"] in state["handled"]:
                continue
            if REPLY_AFTER and x.get("timestamp", "") <= REPLY_AFTER:
                backlog += 1
                continue
            is_followup = is_followup or f"{p['id']}:{(x.get('username') or '').lower()}" in state["replied"]
            handle(x, is_rally, is_followup, context, tag, p.get("permalink", ""), p["id"], state, counts)

    if not DRY_RUN:
        save_state(state)
    print(f"[done] auto={counts['auto']}, review={counts['review']}, "
          f"skipped={counts['skipped']}, backlog_ignored={backlog}")


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--fixture":
        run_fixture(sys.argv[2])
    else:
        main()
