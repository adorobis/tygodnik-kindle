"""Wczytywanie config.env (bez interpolacji, więc hasła mogą zawierać dowolne znaki)."""
from pathlib import Path

REQUIRED = ("TP_LOGIN", "TP_PASSWORD", "GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "KINDLE_EMAIL")


class ConfigError(Exception):
    pass


def load(path: Path, required=REQUIRED) -> dict:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as e:
        raise ConfigError(f"nie mogę odczytać {path}: {e.strerror}") from e
    cfg = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        cfg[key.strip()] = value
    missing = [k for k in required if not cfg.get(k)]
    if missing:
        raise ConfigError("brakuje w config.env: " + ", ".join(missing))
    cfg["GMAIL_APP_PASSWORD"] = "".join(cfg.get("GMAIL_APP_PASSWORD", "").split())
    try:
        cfg["CHECK_MINUTES"] = max(15, int(cfg.get("CHECK_MINUTES") or 60))
    except ValueError:
        raise ConfigError("CHECK_MINUTES musi być liczbą") from None
    return cfg
