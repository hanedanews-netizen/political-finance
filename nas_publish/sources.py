"""Registered official publication authorities; never enables any collector.

authorities.json is the shared public registry: 47 prefectures in code order,
followed by the Ministry of Internal Affairs and Communications (MIC).
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import urllib.parse


_registry = json.loads(Path(__file__).with_name("authorities.json").read_text(encoding="utf-8"))
_records = _registry["records"]
if (_registry.get("schema_version") != 1 or len(_records) != 48
        or len({item["name"] for item in _records}) != 48
        or [item["code"] for item in _records] != [f"{number:02d}" for number in range(1, 48)] + ["MIC"]):
    raise ValueError("公開用の届出先登録情報を確認してください。")
AUTHORITY_ORDER = tuple(item["name"] for item in _records)
AUTHORITY_HOSTS = {item["name"]: tuple(item["domains"]) for item in _records}
for _domains in AUTHORITY_HOSTS.values():
    if not _domains or any(not re.fullmatch(r"[a-z0-9.-]+\.jp", domain) for domain in _domains):
        raise ValueError("公開用の公式ドメイン登録情報を確認してください。")


def ordered_authorities(names) -> list[str]:
    """Return only the supplied authorities, in registry order."""
    selected = set(names)
    if not selected <= set(AUTHORITY_ORDER):
        raise ValueError("未登録の届出先があります。")
    return [name for name in AUTHORITY_ORDER if name in selected]


def official(url: str | None, authority: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(url or "")
        host = (parsed.hostname or "").lower()
        domains = AUTHORITY_HOSTS.get(authority, ())
        return bool(domains and parsed.scheme == "https" and not parsed.username
                    and not parsed.password and parsed.port in (None, 443)
                    and not re.search(r"[\x00-\x20\x7f]", url or "")
                    and any(host == domain or host.endswith("." + domain) for domain in domains))
    except (ValueError, TypeError):
        return False
