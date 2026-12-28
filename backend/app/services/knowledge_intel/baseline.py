"""Which baseline questions the regression check asks.

The check can afford only a few questions (KI_REGRESSION_QUESTIONS), so they are spread over the SAP BRIM modules
instead of being the first lines of the file. The choice depends only on the file and the limit: no randomness, so
the same dataset always gives the same questions in the same order.
"""
from collections import Counter
from typing import Any, Dict, List

CROSS_MODULE = "Cross-module"
# Values of "module_tags" in the dataset, in the order in which modules get their question.
SUPPORTED_MODULES = ("CC", "CI", "FI-CA", "SOM", "CM", "Subscription Billing", "RAR")
MODULE_ORDER = SUPPORTED_MODULES + (CROSS_MODULE,)


def module_of(row: Dict[str, Any]) -> str:
    """The module a question belongs to; "Cross-module" for two or more, "" when it names no supported module."""
    tags = row.get("module_tags")
    modules = {tag for tag in tags if tag in SUPPORTED_MODULES} if isinstance(tags, list) else set()
    if len(modules) > 1:
        return CROSS_MODULE
    return modules.pop() if modules else ""


def select_balanced(rows: List[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
    """Up to `limit` questions, one module after the other, so module counts differ by at most one while every module
    still has questions. Within a module the least used question category comes first, then file order. Questions
    without a supported module only fill what is left, in file order: a custom dataset without module tags therefore
    behaves as before (its first `limit` questions)."""
    pools: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        pools.setdefault(module_of(row), []).append(row)
    selected: List[Dict[str, Any]] = []
    used: Counter = Counter()
    while len(selected) < limit and any(pools.get(module) for module in MODULE_ORDER):
        for module in MODULE_ORDER:
            pool = pools.get(module)
            if not pool or len(selected) >= limit:
                continue
            position = min(range(len(pool)), key=lambda i: (used[str(pool[i].get("category"))], i))
            row = pool.pop(position)
            used[str(row.get("category"))] += 1
            selected.append(row)
    return selected + pools.get("", [])[:max(0, limit - len(selected))]
