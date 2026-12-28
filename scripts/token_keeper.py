r"""토큰 지킴이: 계정별 토큰을 공식 API 로 확인·갱신하고, 새 값은 GitHub Secrets(와 Render 환경변수)에만 저장한다.

- 비밀번호 저장·브라우저 자동 로그인은 하지 않는다. 공식 갱신 엔드포인트만 쓴다.
- 토큰 값은 화면·로그·파일에 남기지 않는다 (GitHub Actions ::add-mask::, gh secret set 은 표준입력으로 전달).
- 목록: config/token_accounts.yaml

GitHub Actions 에서 (token-keeper.yml):
  ALL_SECRETS='${{ toJSON(secrets) }}' python scripts/token_keeper.py
로컬 점검(저장 안 함):
  python scripts/token_keeper.py --dry-run   (환경변수에 토큰이 있어야 함)

필요한 Secret
  META_APP_ID, META_APP_SECRET          : instagram_page 확인(debug_token)용
  TOKEN_KEEPER_PAT                       : 갱신한 토큰을 Secret 에 다시 쓰는 GitHub 토큰 (이 저장소 Secrets 쓰기 권한만)
  RENDER_API_KEY, RENDER_SERVICE_ID      : (선택) Render 서버 환경변수도 갱신할 때
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID   : (선택) 문제가 생기면 텔레그램 알림
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
GRAPH_FB = "https://graph.facebook.com/v24.0"
WARN_DAYS = 14  # 만료가 이만큼 남으면 경고


def mask(value: str) -> None:
    if value and os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{value}", flush=True)


def load_secrets() -> dict:
    raw = os.environ.get("ALL_SECRETS")
    secrets = json.loads(raw) if raw else {}
    for k, v in os.environ.items():  # 로컬 점검 때는 환경변수에서
        secrets.setdefault(k, v)
    for v in secrets.values():
        if isinstance(v, str) and len(v) > 12:
            mask(v)
    return secrets


# ---------------------------------------------------------------- 저장

def save_secret(name: str, value: str, secrets: dict, dry: bool) -> str:
    mask(value)
    if dry:
        return "dry-run: 저장 안 함"
    pat = secrets.get("TOKEN_KEEPER_PAT")
    repo = os.environ.get("GITHUB_REPOSITORY") or secrets.get("TOKEN_KEEPER_REPO")
    if not (pat and repo):
        raise RuntimeError("TOKEN_KEEPER_PAT 또는 저장소 이름이 없어 Secret 을 갱신할 수 없습니다")
    subprocess.run(["gh", "secret", "set", name, "--repo", repo], input=value, text=True, check=True,
                   env={**os.environ, "GH_TOKEN": pat}, stdout=subprocess.DEVNULL)
    return "Secret 갱신"


def save_render_env(key: str, value: str, secrets: dict, dry: bool) -> str:
    api, sid = secrets.get("RENDER_API_KEY"), secrets.get("RENDER_SERVICE_ID")
    if not (api and sid):
        return "Render 키 없음: 건너뜀"
    if dry:
        return "dry-run: Render 저장 안 함"
    h = {"Authorization": f"Bearer {api}", "Accept": "application/json", "Content-Type": "application/json"}
    r = requests.put(f"https://api.render.com/v1/services/{sid}/env-vars/{key}", headers=h,
                     json={"value": value}, timeout=30)
    r.raise_for_status()
    return "Render 환경변수 갱신"


def redeploy_render(secrets: dict) -> None:
    api, sid = secrets.get("RENDER_API_KEY"), secrets.get("RENDER_SERVICE_ID")
    if api and sid:
        requests.post(f"https://api.render.com/v1/services/{sid}/deploys",
                      headers={"Authorization": f"Bearer {api}", "Accept": "application/json"},
                      json={}, timeout=30).raise_for_status()


# ---------------------------------------------------------------- 종류별 처리

def check_instagram_page(token: str, secrets: dict) -> dict:
    app_id, app_secret = secrets.get("META_APP_ID"), secrets.get("META_APP_SECRET")
    if not (app_id and app_secret):
        raise RuntimeError("META_APP_ID / META_APP_SECRET Secret 이 없어 확인할 수 없습니다")
    r = requests.get(f"{GRAPH_FB}/debug_token",
                     params={"input_token": token, "access_token": f"{app_id}|{app_secret}"}, timeout=30)
    d = r.json().get("data", {})
    if not d.get("is_valid"):
        err = d.get("error", {})
        raise RuntimeError(f"인스타 토큰이 무효입니다 ({err.get('code')} {err.get('message', '')[:120]})")
    exp = int(d.get("expires_at") or 0)
    data_exp = int(d.get("data_access_expires_at") or 0)
    out = {"type": d.get("type"), "expires": "없음" if exp == 0 else time.strftime("%Y-%m-%d", time.gmtime(exp))}
    if data_exp:
        out["data_access_expires"] = time.strftime("%Y-%m-%d", time.gmtime(data_exp))
    soon = [t for t in (exp, data_exp) if t and t - time.time() < WARN_DAYS * 86400]
    if soon:
        out["warn"] = "만료 임박: scripts/meta_page_token_setup.py 로 페이지 토큰을 다시 받아야 합니다"
    if d.get("type") not in ("PAGE", "SYSTEM_USER"):
        out["warn"] = "페이지/시스템 사용자 토큰이 아닙니다(60일 만료 사용자 토큰일 수 있음). meta_page_token_setup.py 로 교체하세요"
    return out


def refresh_simple(url: str, grant: str, token: str) -> tuple[str, int]:
    r = requests.get(url, params={"grant_type": grant, "access_token": token}, timeout=30)
    j = r.json()
    if r.status_code >= 400 or "access_token" not in j:
        err = j.get("error", {})
        raise RuntimeError(f"갱신 실패 ({err.get('code')} {str(err.get('message', j))[:120]})")
    return j["access_token"], int(j.get("expires_in", 0))


def check_youtube(token_json: str) -> dict:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds = Credentials.from_authorized_user_info(json.loads(token_json))
    creds.refresh(Request())  # invalid_grant 면 예외 → 재승인 필요
    mask(creds.token)
    return {"refresh_token": "살아 있음"}


# ---------------------------------------------------------------- 실행

def notify(text: str, secrets: dict) -> None:
    bot, chat = secrets.get("TELEGRAM_BOT_TOKEN"), secrets.get("TELEGRAM_CHAT_ID")
    if bot and chat:
        try:
            requests.post(f"https://api.telegram.org/bot{bot}/sendMessage",
                          data={"chat_id": chat, "text": text}, timeout=20)
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="확인만 하고 저장하지 않음")
    args = ap.parse_args()

    cfg = yaml.safe_load((ROOT / "config" / "token_accounts.yaml").read_text(encoding="utf-8"))
    secrets = load_secrets()
    problems: list[str] = []
    render_changed = False

    for acc in cfg.get("accounts", []):
        name, kind, sec = acc["name"], acc["kind"], acc["secret"]
        token = secrets.get(sec)
        if not token:
            msg = f"{name}: Secret {sec} 이 없습니다"
            if kind == "threads":
                print(f"[SKIP] {msg} (선택 항목 - 중단 상태)", flush=True)
            else:
                print(f"[MISSING] {msg}", flush=True)
                problems.append(msg)
            continue
        try:
            if kind == "instagram_page":
                info = check_instagram_page(token, secrets)
                if info.get("warn"):
                    problems.append(f"{name}: {info['warn']}")
                print(f"[OK] {name}: {info}", flush=True)
            elif kind in ("instagram_login", "threads"):
                url, grant = {
                    "instagram_login": ("https://graph.instagram.com/refresh_access_token", "ig_refresh_token"),
                    "threads": ("https://graph.threads.net/refresh_access_token", "th_refresh_token"),
                }[kind]
                new, expires_in = refresh_simple(url, grant, token)
                mask(new)
                notes = [save_secret(sec, new, secrets, args.dry_run)]
                if acc.get("render_env"):
                    notes.append(save_render_env(acc["render_env"], new, secrets, args.dry_run))
                    render_changed = render_changed or not args.dry_run
                print(f"[REFRESHED] {name}: 새 토큰 {expires_in // 86400}일 유효 · " + " · ".join(notes), flush=True)
            elif kind == "youtube":
                print(f"[OK] {name}: {check_youtube(token)}", flush=True)
            else:
                problems.append(f"{name}: 모르는 kind {kind}")
        except Exception as e:  # noqa: BLE001
            msg = f"{name}: {e}"
            print(f"[FAIL] {msg}", flush=True)
            problems.append(msg)

    if render_changed:
        try:
            redeploy_render(secrets)
            print("[RENDER] 새 토큰 반영을 위해 재배포 요청", flush=True)
        except Exception as e:  # noqa: BLE001
            problems.append(f"Render 재배포 실패: {e}")

    if problems:
        notify("⚠️ 반값노트 토큰 지킴이\n" + "\n".join(f"- {p}" for p in problems), secrets)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
