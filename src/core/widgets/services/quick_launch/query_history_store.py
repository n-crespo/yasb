"""Queries typed into Quick Launch whose result the user ran, newest first, with the result last picked for each.

The UI thread records them and the query worker thread reads them, so every access holds the lock.
"""

import json
import logging
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Lock
from typing import Any, cast

from core.utils.system import app_data_path

DEFAULT_MAX_ITEMS = 100


@dataclass(frozen=True)
class HistoryEntry:
    query: str
    # Title of the result picked last time and the display name of its provider; empty when unknown
    result: str = ""
    provider: str = ""


_lock = Lock()
_entries: list[HistoryEntry] | None = None


def _path() -> Path:
    return app_data_path("quick_launch_query_history.json")


def _parse(item: Any) -> HistoryEntry | None:
    # Plain strings are queries saved before results were kept
    if isinstance(item, str):
        return HistoryEntry(item) if item.strip() else None
    if isinstance(item, dict):
        data = cast(dict[str, Any], item)
        query, result, provider = data.get("query"), data.get("result", ""), data.get("provider", "")
        if isinstance(query, str) and query.strip() and isinstance(result, str) and isinstance(provider, str):
            return HistoryEntry(query, result, provider)
    return None


def _load() -> list[HistoryEntry]:
    global _entries
    if _entries is None:
        _entries = []
        try:
            path = _path()
            if path.is_file():
                data: Any = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    _entries = [e for item in cast(list[Any], data) if (e := _parse(item)) is not None]
        except Exception:
            logging.warning("Could not read the Quick Launch query history", exc_info=True)
    return _entries


def _save(entries: list[HistoryEntry]) -> None:
    try:
        path = _path()
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps([asdict(e) for e in entries], indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, path)
    except Exception:
        logging.warning("Could not save the Quick Launch query history", exc_info=True)


def _without(entries: list[HistoryEntry], query: str) -> list[HistoryEntry]:
    return [e for e in entries if e.query != query]


def record(query: str, result: str = "", provider: str = "", max_items: int = DEFAULT_MAX_ITEMS) -> None:
    """Put the query at the top with the result picked for it, replacing an earlier copy, and keep at most max_items."""
    query = query.strip()
    if not query:
        return
    with _lock:
        entries = _load()
        # One line, as a multi-line title (clipboard text, say) is shown as a description
        result = " ".join(result.split())
        entries[:] = [HistoryEntry(query, result, provider), *_without(entries, query)][:max_items]
        _save(entries)


def entries() -> list[HistoryEntry]:
    """A copy of the history, newest first."""
    with _lock:
        return list(_load())


def remove(query: str) -> None:
    with _lock:
        entries = _load()
        kept = _without(entries, query)
        if len(kept) != len(entries):
            entries[:] = kept
            _save(entries)


def clear() -> None:
    with _lock:
        _load().clear()
        _save([])
