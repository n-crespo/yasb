"""Queries typed into Quick Launch whose result the user ran, newest first.

The UI thread records them and the query worker thread reads them, so every access holds the lock.
"""

import json
import logging
import os
from pathlib import Path
from threading import Lock
from typing import Any, cast

from core.utils.system import app_data_path

DEFAULT_MAX_ITEMS = 100

_lock = Lock()
_entries: list[str] | None = None


def _path() -> Path:
    return app_data_path("quick_launch_query_history.json")


def _load() -> list[str]:
    global _entries
    if _entries is None:
        _entries = []
        try:
            path = _path()
            if path.is_file():
                data: Any = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    _entries = [q for q in cast(list[Any], data) if isinstance(q, str) and q.strip()]
        except Exception:
            logging.warning("Could not read the Quick Launch query history", exc_info=True)
    return _entries


def _save(entries: list[str]) -> None:
    try:
        path = _path()
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, path)
    except Exception:
        logging.warning("Could not save the Quick Launch query history", exc_info=True)


def record(query: str, max_items: int = DEFAULT_MAX_ITEMS) -> None:
    """Put the query at the top, removing an earlier copy of it, and keep at most max_items."""
    query = query.strip()
    if not query:
        return
    max_items = max(1, max_items)
    with _lock:
        entries = _load()
        if entries and entries[0] == query and len(entries) <= max_items:
            return
        if query in entries:
            entries.remove(query)
        entries.insert(0, query)
        del entries[max_items:]
        _save(entries)


def entries() -> list[str]:
    """A copy of the history, newest first."""
    with _lock:
        return list(_load())


def remove(query: str) -> None:
    with _lock:
        entries = _load()
        if query in entries:
            entries.remove(query)
            _save(entries)


def clear() -> None:
    with _lock:
        _load().clear()
        _save([])


def reset() -> None:
    """Forget what was read from disk, so the next access reads it again. For tests."""
    global _entries
    with _lock:
        _entries = None
