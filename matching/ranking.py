from __future__ import annotations
from config import MATCH_WEIGHTS

def weighted_score(parts: dict[str, float]) -> float:
    total = sum(MATCH_WEIGHTS.values())
    if not total:
        return 0.0
    return round(max(0.0, min(100.0, sum(MATCH_WEIGHTS[k] * max(0, min(100, parts.get(k, 0)))
                                           for k in MATCH_WEIGHTS) / total)), 1)
