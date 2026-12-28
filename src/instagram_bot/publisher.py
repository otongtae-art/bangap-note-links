"""Instagram Graph API 릴스 발행 + 댓글 Private Reply(DM) 발송."""
from __future__ import annotations

import random
import time

import requests

from .. import config

GRAPH_IG = "https://graph.instagram.com/v24.0"
GRAPH_FB = "https://graph.facebook.com/v24.0"
GRAPH = GRAPH_IG


def graph_base_url(token: str) -> str:
    """Unified Login / Facebook 토큰(EA...)은 graph.facebook.com, IG 로그인 토큰(IG...)은 graph.instagram.com 사용."""
    return GRAPH_FB if (token or "").startswith("EA") else GRAPH_IG


def current_token(db) -> str:
    return db.kv_get("ig_token") or config.env("INSTAGRAM_ACCESS_TOKEN")


class InstagramPublisher:
    def __init__(self, token: str, user_id: str | None = None, dry_run: bool = False):
        self.token = token
        self.user_id = user_id or config.env("INSTAGRAM_USER_ID")
        self.dry_run = dry_run
        self.graph = graph_base_url(token)
        if not dry_run and not (token and self.user_id):
            raise RuntimeError("INSTAGRAM_USER_ID / INSTAGRAM_ACCESS_TOKEN 이 없습니다")
        self._fake = 0

    def _post(self, path: str, data: dict) -> dict:
        r = requests.post(
            f"{self.graph}/{path}",
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json; charset=utf-8"},
            json=data,
            timeout=30,
        )
        if r.status_code >= 400:
            raise RuntimeError(f"Instagram API {r.status_code}: {r.text[:300]}")
        return r.json()

    def _wait_ready(self, container_id: str, timeout: int = 300) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            r = requests.get(
                f"{self.graph}/{container_id}",
                params={"fields": "status_code,status", "access_token": self.token},
                timeout=30,
            )
            st = r.json()
            code = st.get("status_code")
            if code == "FINISHED":
                return
            if code in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"Instagram container {st}")
            time.sleep(6)
        raise TimeoutError("Instagram container not ready")

    def pick_trending_audio(self) -> dict | None:
        """Meta 공식 Instagram Audio API(/ig_audio)에서 현재 인기 릴스 음원 1곡을 자동 선택."""
        if self.dry_run or not self.token.startswith("EA"):
            return None
        try:
            r = requests.get(
                f"{self.graph}/ig_audio",
                params={"audio_type": "music", "user_id": self.user_id, "access_token": self.token},
                timeout=15,
            )
            if r.status_code == 200:
                tracks = [a for a in (r.json().get("audio") or []) if a.get("audio_id")]
                if tracks:
                    return random.choice(tracks[:8])
        except Exception:
            pass
        return None

    def publish_reel(self, video_url: str, caption: str, cover_url: str | None = None,
                     use_trending_audio: bool = True) -> str:
        if self.dry_run:
            self._fake += 1
            print(f"\n[DRY-RUN Instagram Reels]\nvideo_url: {video_url}\ncover_url: {cover_url}\n{caption}\n")
            return f"dry_ig_{self._fake}"
        payload: dict = {"media_type": "REELS", "video_url": video_url, "caption": caption, "share_to_feed": "true"}
        if cover_url:
            payload["cover_url"] = cover_url
        track = self.pick_trending_audio() if use_trending_audio else None
        if track:
            payload["audio_configuration"] = {
                "audio_id": str(track["audio_id"]),
                "audio_volume": 16,
                "video_volume": 100,
            }
            print(f"[IG Trending Audio] {track.get('title')} - {track.get('display_artist')} (id:{track['audio_id']})")
        try:
            container = self._post(f"{self.user_id}/media", payload)["id"]
        except Exception:
            if "audio_configuration" in payload:
                payload.pop("audio_configuration", None)
                container = self._post(f"{self.user_id}/media", payload)["id"]
            else:
                raise
        self._wait_ready(container)
        return self._post(f"{self.user_id}/media_publish", {"creation_id": container})["id"]

    def publish_story(self, video_url: str | None = None, image_url: str | None = None) -> str:
        """인스타그램 공식 Graph API(media_type=STORIES)로 릴스 영상 또는 커버 이미지를 스토리에 자동 발행."""
        if self.dry_run:
            print(f"[DRY-RUN IG STORY] video={video_url} image={image_url}")
            return "dry-story"
        payload: dict = {"media_type": "STORIES"}
        if video_url:
            payload["video_url"] = video_url
        elif image_url:
            payload["image_url"] = image_url
        else:
            raise ValueError("video_url 또는 image_url 중 하나는 필수입니다")
        container = self._post(f"{self.user_id}/media", payload)["id"]
        self._wait_ready(container)
        return self._post(f"{self.user_id}/media_publish", {"creation_id": container})["id"]

    def send_private_reply(self, comment_id: str, text: str) -> dict:
        """댓글 작성자에게 1회 Private Reply(DM) 텍스트 발송."""
        if self.dry_run:
            print(f"[DRY-RUN IG DM → comment:{comment_id}]\n{text}\n")
            return {"dry_run": True}
        return self._post(
            f"{self.user_id}/messages",
            {"recipient": {"comment_id": comment_id}, "message": {"text": text}},
        )

    def send_dm_text(self, recipient_id: str, text: str) -> dict:
        """DM 스레드가 열린 사용자(IGSID)에게 텍스트 메시지 발송."""
        if self.dry_run:
            print(f"[DRY-RUN IG DM → user:{recipient_id}]\n{text}\n")
            return {"dry_run": True}
        return self._post(
            f"{self.user_id}/messages",
            {"recipient": {"id": recipient_id}, "message": {"text": text}},
        )

    def send_button_card(
        self,
        recipient: dict,
        title: str,
        subtitle: str,
        buttons: list[dict],
        fallback_text: str = "",
    ) -> dict:
        """인스타그램 Generic Template 버튼 카드 DM 발송 (팔로우 확인·링크 버튼용)."""
        if self.dry_run:
            btn_str = " | ".join(b.get("title", "") for b in buttons)
            print(f"[DRY-RUN IG CARD → {recipient}]\n{title}\n{subtitle}\n[{btn_str}]\n")
            return {"dry_run": True}
        payload = {
            "recipient": recipient,
            "message": {
                "attachment": {
                    "type": "template",
                    "payload": {
                        "template_type": "generic",
                        "elements": [
                            {
                                "title": title[:80],
                                "subtitle": subtitle[:80],
                                "buttons": buttons[:3],
                            }
                        ],
                    },
                }
            },
        }
        try:
            return self._post(f"{self.user_id}/messages", payload)
        except Exception:
            if fallback_text:
                return self._post(
                    f"{self.user_id}/messages",
                    {"recipient": recipient, "message": {"text": fallback_text}},
                )
            raise

    def get_media_caption(self, media_id: str) -> str:
        """Render DB에 없는 게시물(로컬 발행/재시작 등)도 캡션으로 상품을 역매칭하기 위해 조회."""
        if self.dry_run or not media_id:
            return ""
        try:
            r = requests.get(
                f"{self.graph}/{media_id}",
                params={"fields": "caption", "access_token": self.token},
                timeout=10,
            )
            if r.status_code == 200:
                return str(r.json().get("caption") or "")
        except Exception:
            pass
        return ""

    def check_is_follower(self, ig_user_id: str) -> bool | None:
        """댓글 작성자의 팔로우 여부 확인.

        Meta User Profile API의 is_user_follow_business 필드를 조회한다.
        권한/앱 검수 전이거나 조회 불가 시 None을 반환해 DM 발송이 막히지 않도록 안전 처리.
        """
        if self.dry_run or not ig_user_id:
            return None
        try:
            r = requests.get(
                f"{self.graph}/{ig_user_id}",
                params={"fields": "is_user_follow_business", "access_token": self.token},
                timeout=10,
            )
            if r.status_code == 200:
                val = r.json().get("is_user_follow_business")
                if isinstance(val, bool):
                    return val
        except Exception:
            pass
        return None

    def reply_comment(self, comment_id: str, message: str) -> dict:
        if self.dry_run:
            print(f"[DRY-RUN IG 대댓글 → comment:{comment_id}] {message}")
            return {"dry_run": True}
        return self._post(f"{comment_id}/replies", {"message": message})
