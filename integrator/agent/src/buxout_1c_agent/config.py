"""Agent configuration.

Secrets are never stored in the config file: each password / token is named by an environment
variable (on Windows the service wrapper fills it from Credential Manager).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class EntityConfig:
    """One 1C entity set to sync, e.g. ``Document_ПоступлениеНаРасчетныйСчет``."""

    name: str
    #: Field that holds the organisation reference; rows of other organisations are rejected.
    org_field: str | None = None

    @property
    def kind(self) -> str:
        return self.name.split("_", 1)[0]

    @property
    def is_document(self) -> bool:
        return self.kind == "Document"


@dataclass(frozen=True)
class InfobaseConfig:
    alias: str
    server: str
    infobase: str
    username: str
    password_env: str
    #: Company tax id (СТИР). Must match the site's company record.
    stir: str
    #: ``Catalog_Организации`` Ref_Key of this company inside the infobase.
    org_ref_key: str | None = None
    entities: tuple[EntityConfig, ...] = ()

    def password(self) -> str:
        value = os.environ.get(self.password_env)
        if not value:
            raise ConfigError(f"{self.alias}: environment variable {self.password_env} is not set")
        return value


@dataclass(frozen=True)
class AgentConfig:
    agent_id: str
    site_url: str
    token_env: str
    state_path: Path
    infobases: tuple[InfobaseConfig, ...] = field(default_factory=tuple)
    page_size: int = 500
    batch_size: int = 200
    heartbeat_seconds: int = 60
    sync_interval_seconds: int = 900

    def token(self) -> str:
        value = os.environ.get(self.token_env)
        if not value:
            raise ConfigError(f"environment variable {self.token_env} is not set")
        return value


_SECRET_KEYS = {"password", "token", "secret"}


def _entities(raw: list[Any], alias: str) -> tuple[EntityConfig, ...]:
    out = []
    for item in raw:
        if isinstance(item, str):
            item = {"name": item}
        name = item.get("name", "")
        if "_" not in name:
            raise ConfigError(f"{alias}: entity {name!r} must look like Kind_Name")
        out.append(EntityConfig(name=name, org_field=item.get("org_field")))
    return tuple(out)


def load_config(path: str | Path) -> AgentConfig:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    for key in data:
        if key.lower() in _SECRET_KEYS:
            raise ConfigError(f"secret {key!r} must not be in the config file; use *_env")
    infobases = []
    for ib in data.get("infobases", []):
        for key in ib:
            if key.lower() in _SECRET_KEYS:
                raise ConfigError(f"{ib.get('alias')}: secret {key!r} in config; use password_env")
        stir = str(ib["stir"])
        if not (stir.isdigit() and len(stir) == 9):
            raise ConfigError(f"{ib['alias']}: stir {stir!r} must be 9 digits")
        infobases.append(
            InfobaseConfig(
                alias=ib["alias"],
                server=ib["server"],
                infobase=ib["infobase"],
                username=ib["username"],
                password_env=ib["password_env"],
                stir=stir,
                org_ref_key=ib.get("org_ref_key"),
                entities=_entities(ib.get("entities", []), ib["alias"]),
            )
        )
    aliases = [ib.alias for ib in infobases]
    if len(aliases) != len(set(aliases)):
        raise ConfigError("infobase aliases must be unique")
    site_url = data["site_url"]
    if not site_url.startswith("https://") and not data.get("allow_insecure_site", False):
        raise ConfigError("site_url must be https:// (set allow_insecure_site only for tests)")
    return AgentConfig(
        agent_id=data["agent_id"],
        site_url=site_url.rstrip("/"),
        token_env=data["token_env"],
        state_path=Path(data.get("state_path", "agent_state.sqlite3")),
        infobases=tuple(infobases),
        page_size=int(data.get("page_size", 500)),
        batch_size=int(data.get("batch_size", 200)),
        heartbeat_seconds=int(data.get("heartbeat_seconds", 60)),
        sync_interval_seconds=int(data.get("sync_interval_seconds", 900)),
    )
