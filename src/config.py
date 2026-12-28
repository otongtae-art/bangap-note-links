"""설정/환경변수 로딩."""
from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

_cache: dict[str, dict] = {}


def _load(name: str) -> dict:
    if name not in _cache:
        with open(ROOT / "config" / name, encoding="utf-8") as f:
            _cache[name] = yaml.safe_load(f) or {}
    return _cache[name]


def settings() -> dict:
    return _load("settings.yaml")


def persona() -> dict:
    return _load("persona.yaml")


def env(key: str, default: str = "") -> str:
    return (os.getenv(key) or default).split(" #")[0].strip()


def db_path() -> Path:
    p = Path(env("APP_DB_PATH") or settings().get("db_path", "data/app.db"))
    if not p.is_absolute():
        p = ROOT / p
    p.parent.mkdir(parents=True, exist_ok=True)
    return p
