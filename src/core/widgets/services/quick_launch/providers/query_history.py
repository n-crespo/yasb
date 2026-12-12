from typing import Any

from core.widgets.services.quick_launch import query_history
from core.widgets.services.quick_launch.base_provider import (
    BaseProvider,
    ProviderMenuAction,
    ProviderMenuActionResult,
    ProviderResult,
)
from core.widgets.services.quick_launch.fuzzy import fuzzy_score
from core.widgets.services.quick_launch.providers.resources.icons import ICON_HISTORY

# Keeps the star import in providers/__init__.py from replacing this submodule with the store module
__all__ = ["QueryHistoryProvider"]


class QueryHistoryProvider(BaseProvider):
    """Queries typed into Quick Launch before; picking one types it in the search box again."""

    name = "query_history"
    display_name = "Query History"
    input_placeholder = "Search query history..."
    icon = ICON_HISTORY

    def __init__(self, config: dict[str, Any] | None = None):
        super().__init__(config)
        self.max_items: int = max(1, int(self.config.get("max_items", query_history.DEFAULT_MAX_ITEMS)))

    def get_results(self, text: str, **kwargs: Any) -> list[ProviderResult]:
        query = self.get_query_text(text)
        queries = query_history.entries()[: self.max_items]
        if query:
            # Best match first; among equal matches the newest first, as sorted() keeps their order
            scored = [(score, q) for q in queries if (score := fuzzy_score(query, q)) is not None]
            queries = [q for _, q in sorted(scored, key=lambda item: -item[0])]
        return [self._result(q) for q in queries[: self.max_results]]

    def _result(self, query: str) -> ProviderResult:
        return ProviderResult(
            title=query,
            description="Search again",
            icon_char=ICON_HISTORY,
            provider=self.name,
            id=f"query_history:{query}",
            action_data={"query": query},
        )

    def execute(self, result: ProviderResult) -> bool | None:
        query = result.action_data.get("query")
        if not isinstance(query, str):
            return None
        from core.widgets.yasb.quick_launch import QuickLaunchWidget

        widget = QuickLaunchWidget.active_instance()
        if widget is not None:
            widget.replace_search_query(query)
        return None

    def get_context_menu_actions(self, result: ProviderResult) -> list[ProviderMenuAction]:
        if "query" not in result.action_data:
            return []
        return [
            ProviderMenuAction(id="remove", label="Remove from history"),
            ProviderMenuAction(id="clear", label="Clear history", separator_before=True),
        ]

    def execute_context_menu_action(self, action_id: str, result: ProviderResult) -> ProviderMenuActionResult:
        if action_id == "remove":
            query_history.remove(str(result.action_data.get("query", "")))
            return ProviderMenuActionResult(refresh_results=True)
        if action_id == "clear":
            query_history.clear()
            return ProviderMenuActionResult(refresh_results=True)
        return ProviderMenuActionResult()
