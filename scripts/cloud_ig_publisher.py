"""24/7 PC-Off GitHub Actions 인스타 릴스 단일 클라우드 발행기.

Render 환경변수 누락/슬립과 무관하게, GitHub Secrets의 살아있는 INSTAGRAM_ACCESS_TOKEN으로
ig_queue.json에서 검증 통과(match_gate)된 다음 1편을 하루 2회(최소 6시간 간격 가드) 발행합니다.
"""
from __future__ import annotations

import datetime as dt
import os
import re
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.instagram_bot.publisher import InstagramPublisher
from src.sourcing import match_gate

IG_QUEUE_URL = "https://otongtae-art.github.io/bangap-note-links/ig_queue.json"
DEFAULT_IG_UID = "17841412611365459"
MIN_HOURS = 5.5
MAX_PER_DAY = 2
KST = dt.timezone(dt.timedelta(hours=9))


def fetch_live_media(pub: InstagramPublisher, limit: int = 50) -> list[dict]:
    r = requests.get(
        f"{pub.graph}/{pub.user_id}/media",
        params={"fields": "id,caption,timestamp,permalink", "limit": limit, "access_token": pub.token},
        timeout=20,
    )
    if r.status_code >= 400:
        raise RuntimeError(f"Live media fetch failed {r.status_code}: {r.text[:300]}")
    return r.json().get("data") or []


def count_today_kst(live_media: list[dict]) -> int:
    today_kst = dt.datetime.now(KST).date()
    cnt = 0
    for m in live_media:
        ts = m.get("timestamp")
        if not ts:
            continue
        parsed = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        if parsed.astimezone(KST).date() == today_kst:
            cnt += 1
    return cnt


def within_interval(live_media: list[dict], min_hours: float) -> bool:
    if not live_media:
        return False
    ts = live_media[0].get("timestamp")
    if not ts:
        return False
    last = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if last.tzinfo is None:
        last = last.replace(tzinfo=dt.timezone.utc)
    gap_h = (dt.datetime.now(dt.timezone.utc) - last).total_seconds() / 3600.0
    print(f"[ALGO GUARD] Latest IG post was {gap_h:.2f}h ago ({ts})", flush=True)
    return gap_h < min_hours


def resolve_page_token(token: str, target_ig_uid: str) -> str:
    """If token is a Facebook USER token (EA...), auto-resolve the linked Page Access Token via /me/accounts."""
    if not token.startswith("EA"):
        return token
    try:
        r = requests.get(
            "https://graph.facebook.com/v24.0/me/accounts",
            params={"fields": "id,name,access_token,instagram_business_account{id,username}", "access_token": token},
            timeout=20,
        )
        if r.status_code != 200:
            print(f"[PAGE TOKEN] /me/accounts status={r.status_code}; keeping original token", flush=True)
            return token
        pages = r.json().get("data") or []
        for pg in pages:
            ig = pg.get("instagram_business_account") or {}
            if str(ig.get("id", "")) == str(target_ig_uid) and pg.get("access_token"):
                print(f"[PAGE TOKEN OK] Resolved Page token for '{pg.get('name')}' (@{ig.get('username')})", flush=True)
                return pg["access_token"]
        if pages and pages[0].get("access_token"):
            print(f"[PAGE TOKEN OK] Resolved fallback Page token for '{pages[0].get('name')}'", flush=True)
            return pages[0]["access_token"]
        print(f"[PAGE TOKEN] No pages returned ({len(pages)}); keeping original token", flush=True)
    except Exception as e:
        print(f"[PAGE TOKEN WARN] {e}; keeping original token", flush=True)
    return token


def main() -> None:
    raw_token = os.environ.get("INSTAGRAM_ACCESS_TOKEN", "").strip()
    uid = os.environ.get("INSTAGRAM_USER_ID", DEFAULT_IG_UID).strip() or DEFAULT_IG_UID
    if not raw_token:
        raise RuntimeError("INSTAGRAM_ACCESS_TOKEN secret is missing")

    token = resolve_page_token(raw_token, uid)
    pub = InstagramPublisher(token=token, user_id=uid, dry_run=False)

    now_kst = dt.datetime.now(KST)
    allow_any = os.environ.get("ALLOW_ANY_HOUR", "0") == "1"
    if not allow_any and not (10 <= now_kst.hour <= 22):
        print(f"[SKIP] Outside KST golden hours (10:00~22:59, now={now_kst.strftime('%H:%M KST')}); avoiding dead-night publish.")
        return

    live_media = fetch_live_media(pub, limit=50)
    today_cnt = count_today_kst(live_media)
    print(f"[DAILY GUARD] Published today (KST): {today_cnt}/{MAX_PER_DAY}", flush=True)
    if today_cnt >= MAX_PER_DAY:
        print(f"[SKIP] Daily cap ({MAX_PER_DAY}/day KST) reached; exiting cleanly.")
        return
    if within_interval(live_media, MIN_HOURS):
        print(f"[SKIP] Within {MIN_HOURS}h interval guard; exiting cleanly.")
        return

    r = requests.get(IG_QUEUE_URL, timeout=20)
    r.raise_for_status()
    queue = (r.json() or {}).get("items") or []
    print(f"[QUEUE] Loaded {len(queue)} items from ig_queue.json", flush=True)

    live_pids: set[int] = set()
    live_heads: set[str] = set()
    for m in live_media:
        cap = m.get("caption") or ""
        for mm in re.finditer(r"(?:노트|NOTE|#)\s*0*(\d{1,4})|0*(\d{1,4})\s*번", cap, re.I):
            live_pids.add(int(mm.group(1) or mm.group(2)))
        head = cap.splitlines()[0].strip()[:24] if cap.splitlines() else ""
        if head:
            live_heads.add(head)

    target = None
    for item in queue:
        if not match_gate.item_passes(item):
            continue
        pid = int(item.get("product_id") or 0)
        cap = item.get("caption") or ""
        head = cap.splitlines()[0].strip()[:24] if cap.splitlines() else ""
        if pid and pid in live_pids:
            continue
        if head and head in live_heads:
            continue
        target = item
        break

    if not target:
        print("[EMPTY] No unpublished verified reels left in queue.")
        return

    print(
        f"[PUBLISHING] id={target.get('id')} | #{target.get('code')} | {target['caption'].splitlines()[0][:45]}",
        flush=True,
    )
    attempts = [
        ("trending+cover", target.get("cover_url"), True),
        ("orig+cover", target.get("cover_url"), False),
        ("orig+nocover", None, False),
    ]
    media_id = None
    last_err = None
    for label, cov, trend in attempts:
        try:
            print(f"[TRY {label}] cover={'yes' if cov else 'no'}, trending={trend}", flush=True)
            media_id = pub.publish_reel(
                target["video_url"],
                target["caption"],
                cover_url=cov,
                use_trending_audio=trend,
            )
            break
        except Exception as e:
            last_err = e
            print(f"[WARN {label}] {e}", flush=True)
    if not media_id:
        raise RuntimeError(f"All publish attempts failed: {last_err}")
    print(f"[IG PUBLISHED OK] media_id={media_id} | #{target.get('code')}", flush=True)

    # 릴스 발행 직후 똑같은 영상을 스토리에도 자동 공유 (실패해도 릴스 발행 결과에 영향 없음)
    try:
        story_id = pub.publish_story(video_url=target["video_url"])
        print(f"[IG STORY OK] story_id={story_id} | #{target.get('code')}", flush=True)
    except Exception as se:
        print(f"[IG STORY WARN] Video story failed ({se}); trying cover image story...", flush=True)
        if target.get("cover_url"):
            try:
                story_id = pub.publish_story(image_url=target["cover_url"])
                print(f"[IG STORY OK (IMG)] story_id={story_id} | #{target.get('code')}", flush=True)
            except Exception as se2:
                print(f"[IG STORY SKIP] {se2}", flush=True)


if __name__ == "__main__":
    main()
