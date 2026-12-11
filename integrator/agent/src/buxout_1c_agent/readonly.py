"""A 1C connection that can only read.

Phase 1 of the integrator is read-only. Besides a read-only 1C user, the agent itself refuses
every HTTP method except GET, so a bug or a crafted job cannot change 1C data.
"""

from __future__ import annotations

from typing import Any

from python_1c_odata import Infobase


class WriteBlocked(PermissionError):
    pass


class ReadOnlyInfobase(Infobase):
    async def request(self, method: str, url: str, **kwargs: Any) -> Any:
        if method.upper() != "GET":
            raise WriteBlocked(f"read-only agent refused {method} {url}")
        return await super().request(method, url, **kwargs)
