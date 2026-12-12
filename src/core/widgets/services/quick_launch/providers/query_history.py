from typing import Any

from core.widgets.services.quick_launch import query_history_store
from core.widgets.services.quick_launch.base_provider import (
    BaseProvider,
    ProviderMenuAction,
    ProviderMenuActionResult,
    ProviderResult,
)
from core.widgets.services.quick_launch.fuzzy import fuzzy_score
from core.widgets.services.quick_launch.providers.resources.icons import ICON_HISTORY
from core.widgets.services.quick_launch.query_history_store import HistoryEntry


class QueryHistoryProvider(BaseProvider):
    """Queries typed into Quick Launch before; picking one types it in the search box again."""

    name = "query_history"
    display_name = "Query History"
    input_placeholder = "Search query history..."
    icon = ICON_HISTORY

    def __init__(self, config: dict[str, Any] | None = None):
        super().__init__(config)
        self.max_items: int = self.config.get("max_items", query_history_store.DEFAULT_MAX_ITEMS)

    def get_results(self, text: str, **kwargs: Any) -> list[ProviderResult]:
        query = self.get_query_text(text)
        entries = query_history_store.entries()[: self.max_items]
        if query:
            # Best match first; among equal matches the newest first, as sorted() keeps their order
            scored = [(score, e) for e in entries if (score := fuzzy_score(query, e.query)) is not None]
            entries = [e for _, e in sorted(scored, key=lambda item: -item[0])]
        return [self._result(e) for e in entries[: self.max_results]]

    @staticmethod
    def _description(entry: HistoryEntry) -> str:
        if not entry.result:
            return "Search again"
        if entry.provider:
            return f"Last result: {entry.result} · {entry.provider}"
        return f"Last result: {entry.result}"

    def _result(self, entry: HistoryEntry) -> ProviderResult:
        query = entry.query
        return ProviderResult(
            title=query,
            description=self._description(entry),
            icon_char=ICON_HISTORY,
            provider=self.name,
            id=f"query_history:{query}",
            action_data={"query": query},
        )

    def execute(self, result: ProviderResult) -> bool | None:
        from core.widgets.yasb.quick_launch import QuickLaunchWidget

        widget = QuickLaunchWidget.active_instance()
        if widget is not None:
            widget.replace_search_query(result.action_data["query"])
        return None

    def get_context_menu_actions(self, result: ProviderResult) -> list[ProviderMenuAction]:
        return [
            ProviderMenuAction(id="remove", label="Remove from history"),
            ProviderMenuAction(id="clear", label="Clear history", separator_before=True),
        ]

    def execute_context_menu_action(self, action_id: str, result: ProviderResult) -> ProviderMenuActionResult:
        if action_id == "remove":
            query_history_store.remove(result.action_data["query"])
            return ProviderMenuActionResult(refresh_results=True)
        if action_id == "clear":
            query_history_store.clear()
            return ProviderMenuActionResult(refresh_results=True)
        return ProviderMenuActionResult()
