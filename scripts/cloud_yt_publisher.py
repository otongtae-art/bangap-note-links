"""24/7 PC-Off 클라우드 유튜브 자동 예약 발사대 (GitHub Actions 전용).

PC에서 미리 고퀄 실제 제품 시연 영상 + 대표님 CosyVoice3 보이스로 양산해
bangap-note-links/yt_queue.json 에 적재해 둔 영상들을,
PC가 완전히 꺼져 있어도 매일 15:00 KST에 3편씩 (08:00 / 18:00 / 22:00 KST)
유튜브에 자동 예약 업로드 + 전용 썸네일 부착합니다.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.sourcing import match_gate  # noqa: E402  (표준 라이브러리만 씀)

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

DAILY_SLOTS_KST = ["08:00:00", "18:00:00", "22:00:00"]
MIN_YT_UPLOAD_DATE = dt.date(2026, 12, 14)


def get_youtube_service():
    tok_json = os.environ.get("YOUTUBE_TOKEN_JSON", "").strip()
    if not tok_json:
        raise RuntimeError("YOUTUBE_TOKEN_JSON secret is missing")
    creds = Credentials.from_authorized_user_info(json.loads(tok_json))
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
    return build("youtube", "v3", credentials=creds)


KST = dt.timezone(dt.timedelta(hours=9))
MIN_LEAD = dt.timedelta(hours=1)  # YouTube 예약은 미래여야 한다: 지금+1시간보다 이른 칸은 건너뛴다


def next_publish_at(state: dict, now: dt.datetime | None = None) -> str:
    """다음 예약 칸(KST 08/18/22시). 저장된 칸이 이미 지났으면 앞으로 오는 첫 칸으로 당긴다."""
    now = now or dt.datetime.now(dt.timezone.utc)
    d = dt.date.fromisoformat(state.get("next_date", "2026-12-16"))
    idx = int(state.get("slot_idx", 0))
    while True:
        h, m, sec = (int(x) for x in DAILY_SLOTS_KST[idx].split(":"))
        slot = dt.datetime(d.year, d.month, d.day, h, m, sec, tzinfo=KST)
        if slot > now + MIN_LEAD:
            break
        idx += 1
        if idx >= len(DAILY_SLOTS_KST):
            idx = 0
            d = d + dt.timedelta(days=1)
    pub = f"{d.isoformat()}T{DAILY_SLOTS_KST[idx]}+09:00"
    idx += 1
    if idx >= len(DAILY_SLOTS_KST):
        idx = 0
        d = d + dt.timedelta(days=1)
    state["next_date"] = d.isoformat()
    state["slot_idx"] = idx
    return pub


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages-dir", required=True)
    ap.add_argument("--max-upload", type=int, default=3)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="유튜브에 올리지 않고 무엇을 언제 예약할지만 출력 (대기열 파일도 안 바꿈)")
    args = ap.parse_args()

    pages_dir = Path(args.pages_dir).resolve()
    q_path = pages_dir / "yt_queue.json"
    if not q_path.exists():
        print("[CLOUD YT] No yt_queue.json found; nothing to upload.")
        return

    q = json.loads(q_path.read_text(encoding="utf-8"))
    pending = q.get("pending", [])
    done = q.get("done", [])
    state = q.get("schedule_state", {"next_date": "2026-12-16", "slot_idx": 0})

    # 관문: 같은 제품 검증(same/same_design, 확신 0.75+)이 없는 3.0 영상은 올리지 않고 보류 칸으로 옮긴다
    held = q.setdefault(match_gate.HELD_KEY, [])
    blocked = [it for it in pending if not match_gate.item_passes(it)]
    if blocked:
        print(f"[MATCH GATE] 검증 안 된 3.0 영상 {len(blocked)}편 보류: {[it.get('code') for it in blocked]}")
        held.extend(blocked)
        pending = [it for it in pending if match_gate.item_passes(it)]
        q["pending"] = pending
        q_path.write_text(json.dumps(q, ensure_ascii=False, indent=2), encoding="utf-8")

    today_kst = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=9)).date()
    today_str = today_kst.isoformat()
    if not args.force and today_kst < MIN_YT_UPLOAD_DATE:
        print(f"[CLOUD YT] Waiting until {MIN_YT_UPLOAD_DATE} (pending={len(pending)} ready in cloud queue).")
        return

    if not args.force and state.get("last_upload_date") == today_str:
        print(f"[CLOUD YT] Already uploaded today ({today_str}); backup slot exiting cleanly.")
        return

    if not pending:
        print("[CLOUD YT] Queue empty (0 pending).")
        return

    if args.dry_run:
        st = dict(state)
        readable = 0
        for i, item in enumerate(pending):
            vid_rel = item.get("video_rel") or item.get("mp4")
            ok = bool(vid_rel) and (pages_dir / vid_rel).exists()
            readable += ok
            plan = next_publish_at(st) if (ok and i < args.max_upload) else "-"
            print(f"[DRY] {item.get('ep')}: file={'OK' if ok else 'MISSING'} gate={'pass' if match_gate.item_passes(item) else 'held'} 이번 실행 예약={plan}")
        print(f"[DRY] 읽힌 영상 {readable}/{len(pending)}, 이번 실행 최대 {args.max_upload}편, 다음 칸 상태 {st}")
        return

    yt = get_youtube_service()
    uploaded_now = 0
    remaining = []

    for item in pending:
        if uploaded_now >= args.max_upload:
            remaining.append(item)
            continue

        # 영상·썸네일 칸 이름: 예전 항목은 video_rel/thumb_rel, 새 항목(lh·v4)은 mp4/thumb
        vid_rel = item.get("video_rel") or item.get("mp4")
        thumb_rel = item.get("thumb_rel") or item.get("thumb") or ""
        if not vid_rel:
            print(f"[WARN] {item.get('ep')}: 영상 파일 칸이 없음 → 대기열에 그대로 두고 건너뜀", flush=True)
            remaining.append(item)
            continue
        mp4_p = pages_dir / vid_rel
        jpg_p = pages_dir / thumb_rel if thumb_rel else Path("/nonexistent")
        if not mp4_p.exists():
            print(f"[WARN] Missing video file {mp4_p}; 대기열에 그대로 두고 건너뜀", flush=True)
            remaining.append(item)
            continue

        pub_at = next_publish_at(state)
        body = {
            "snippet": {
                "title": item["title"][:100],
                "description": item["description"],
                "tags": item.get("tags", ["반값노트", "아이디어제품", "shorts"])[:15],
                "categoryId": "23",
                "defaultLanguage": "ko",
                "defaultAudioLanguage": "ko",
            },
            "status": {
                "privacyStatus": "private",
                "publishAt": pub_at,
                "selfDeclaredMadeForKids": False,
            },
        }
        try:
            media = MediaFileUpload(str(mp4_p), mimetype="video/mp4", resumable=True, chunksize=4 * 1024 * 1024)
            req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
            resp = None
            while resp is None:
                _, resp = req.next_chunk()
            vid = resp["id"]
            print(f"[CLOUD YT SCHEDULED] https://youtube.com/shorts/{vid} | {pub_at} | {item['title']}", flush=True)

            if jpg_p.exists():
                try:
                    yt.thumbnails().set(
                        videoId=vid,
                        media_body=MediaFileUpload(str(jpg_p), mimetype="image/jpeg"),
                    ).execute()
                    print(f"[CLOUD YT THUMB OK] {vid} <- {jpg_p.name}", flush=True)
                except Exception as te:
                    print(f"[CLOUD YT THUMB WARN] {vid}: {te}", flush=True)

            comment_txt = (item.get("pinned_comment") or "").strip()
            if comment_txt:
                try:
                    yt.commentThreads().insert(
                        part="snippet",
                        body={
                            "snippet": {
                                "videoId": vid,
                                "topLevelComment": {"snippet": {"textOriginal": comment_txt}},
                            }
                        },
                    ).execute()
                    print(f"[CLOUD YT COMMENT OK] {vid}", flush=True)
                except Exception as ce:
                    print(f"[CLOUD YT COMMENT WARN] {vid}: {ce}", flush=True)

            item["youtube_id"] = vid
            item["publish_at"] = pub_at
            done.append(item)
            uploaded_now += 1
        except Exception as e:
            print(f"[CLOUD YT ERROR] Stopping cleanly: {e}", flush=True)
            remaining.append(item)
            # Keep remaining items intact
            idx_cur = pending.index(item)
            remaining.extend(pending[idx_cur + 1:])
            break

    if uploaded_now > 0:
        state["last_upload_date"] = today_str
    q["pending"] = remaining
    q["done"] = done
    q["schedule_state"] = state
    q_path.write_text(json.dumps(q, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[CLOUD YT COMPLETE] uploaded={uploaded_now}, remaining={len(remaining)}, next_date={state['next_date']}")


if __name__ == "__main__":
    main()
