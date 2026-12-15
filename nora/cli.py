from __future__ import annotations

import json

from .config import Config
from .evaluation import evaluate_library
from .store import Store


def main() -> None:
    config = Config.from_env()
    store = Store(config.database_path)
    history = store.get_closes(limit=10_000)
    result = evaluate_library(
        [row[0] for row in history], [row[1] for row in history],
        cost_bps=float(config.max_spread_bps + 2 * config.max_slippage_bps),
    )
    print(json.dumps({"bars": len(history), "results": result}, indent=2))


if __name__ == "__main__":
    main()
