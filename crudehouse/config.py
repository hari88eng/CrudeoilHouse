"""Settings from the environment, or from a .env file in the current folder."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def _env_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    out: dict[str, str] = {}
    for line in path.read_text().splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and not key.startswith("#"):
            out[key.strip()] = value.strip().strip("'\"")
    return out


@dataclass(frozen=True)
class Settings:
    token: str = field(default="", repr=False)
    db_path: Path = Path("var/market.db")
    share_path: Path = Path("/var/lib/crudehouse/prices.db")  # a copy for Timon's agents
    symbol: str = "CRUDEOIL"
    dashboard_host: str = "127.0.0.1"
    dashboard_port: int = 8050
    timon_url: str = ""  # shown as a tab on the dashboard
    api_url: str = "https://api.upstox.com"
    assets_url: str = "https://assets.upstox.com/market-quote/instruments/exchange"


def load_settings(env_path: Path = Path(".env")) -> Settings:
    env = {**_env_file(env_path), **os.environ}
    return Settings(
        token=env.get("UPSTOX_ANALYTICS_TOKEN", ""),
        db_path=Path(env.get("CRUDEHOUSE_DB", "var/market.db")),
        share_path=Path(env.get("CRUDEHOUSE_SHARE", "/var/lib/crudehouse/prices.db")),
        dashboard_host=env.get("DASHBOARD_HOST", "127.0.0.1"),
        dashboard_port=int(env.get("DASHBOARD_PORT", "8050")),
        timon_url=env.get("TIMON_URL", ""),
    )
