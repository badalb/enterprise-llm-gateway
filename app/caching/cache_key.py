import json
from dataclasses import asdict
from hashlib import sha256

from app.caching.cache_models import CacheScope
from app.models.chat import GatewayRequest


def cache_key(request: GatewayRequest, scope: CacheScope, *, semantic: bool = False) -> str:
    # Called after resolution. Only the final user text may vary for semantic reuse.
    data = request.model_dump(mode="json", exclude={"cache_bypass"})
    data["required_capabilities"] = sorted(set(request.required_capabilities))
    if semantic:
        data["messages"][-1]["content"] = ""
    canonical = json.dumps([asdict(scope), data], sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode()).hexdigest()
