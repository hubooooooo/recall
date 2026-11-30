"""Import your own X posts from X's data export as old favourites (coarse, then read daily).

    python scripts/recall_import_x_archive.py ~/Downloads/twitter-2026-12-01.zip

Request the export in X → Settings → Your account → Download an archive of your data.
Your own posts become "my view" items; threads are merged; replies to others, quote
posts and reposts are skipped. Items already in Recall are left as they are.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    import app  # noqa: F401  (loads .env)
    from app import db
    from app.brain import backlog, config
    from app.brain.collectors import x_archive
    from app.data_access import user_scope

    owner = config.owner_id()
    if not owner:
        print("还没有设置主人：先运行 python scripts/recall_pair.py --init")
        return 1
    x_owner, tweets = x_archive.read_archive(argv[0])
    items = [i for i in x_archive.to_items(x_owner, tweets) if i.media != "text" or len(i.text.strip()) >= 15]
    db.init_db()
    with user_scope(owner):
        new = backlog.ingest_coarse(items)
    print(f"导出包里有 {len(tweets)} 条，按规则保留 {len(items)} 条，新入库 {new} 条（其余已在 Recall 里）。")
    print(f"它们现在就能搜到，之后每天精读 {config.deep_reads_per_day()} 条旧收藏。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
