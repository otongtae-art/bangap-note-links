"""3.0 대기열 관문: 영상 속 제품과 쿠팡 상품이 "같은 제품"으로 검증된 것만 대기열·게시로 보낸다.

규칙 (2026-12-13 대표 지시로 시스템화)
- 3.0 영상(남의 시연 영상 + 쿠팡 상품)은 Gemini 대조 결과가 same/same_design 이고 확신 0.75 이상일 때만 통과.
- 검증 기록이 없거나 통과 못 한 3.0 영상은 대기열에 넣지 않고, 이미 들어 있어도 게시하지 않는다.
- 3.0 이 아닌 콘텐츠(웹툰·코믹 등, 상품 자체를 그린 것)는 이 관문과 무관하다.

표준 라이브러리만 쓴다 (GitHub Actions·Render·PC 어디서나 import 가능).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

PASS_VERDICTS = {"same", "same_design"}
MIN_CONFIDENCE = 0.75
VIRAL_MIN_EP = 74          # EP.74 부터가 3.0 (남의 시연 영상 기반)
HELD_KEY = "held_mismatch"  # 대기열 JSON 안에서 보류 항목을 모아 두는 칸
STUDIO = Path(r"C:\Users\PC\video-studio")


def verdict_passes(v: dict | None) -> bool:
    if not isinstance(v, dict):
        return False
    try:
        conf = float(v.get("confidence") or 0)
    except (TypeError, ValueError):
        return False
    return v.get("verdict") in PASS_VERDICTS and conf >= MIN_CONFIDENCE


def match_record(v: dict | None, by: str) -> dict:
    v = v or {}
    return {"passed": verdict_passes(v), "verdict": v.get("verdict"), "confidence": v.get("confidence"),
            "by": by, "reason": str(v.get("reason") or "")[:200]}


def _ep_num(text: str) -> int | None:
    m = re.search(r"ep(\d+)", text or "")
    return int(m.group(1)) if m else None


def is_viral(item: dict) -> bool:
    """대기열 항목이 3.0 영상인지."""
    blob = " ".join(str(item.get(k) or "") for k in ("id", "slug", "source", "video_url", "video_rel"))
    if "ig-viral" in blob or "viral_3.0" in blob:
        return True
    n = _ep_num(str(item.get("ep") or ""))
    return n is not None and n >= VIRAL_MIN_EP


def item_passes(item: dict) -> bool:
    """대기열 항목이 게시돼도 되는지. 3.0 이 아니면 항상 True."""
    if not is_viral(item):
        return True
    m = item.get("match")
    return isinstance(m, dict) and m.get("passed") is True and verdict_passes(m)


def job_verdict(ep: str) -> dict | None:
    """PC 에서 만든 3.0 영상의 job.json 에 남은 대조 결과 (auto_viral_factory 가 기록)."""
    p = STUDIO / f"viral-{ep}" / "job.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8")).get("match_verdict")
    except Exception:  # noqa: BLE001
        return None


def ep_passes(ep: str) -> bool:
    n = _ep_num(ep)
    if n is None or n < VIRAL_MIN_EP:
        return True
    return verdict_passes(job_verdict(ep))
