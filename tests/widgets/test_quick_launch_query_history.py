# pyright: reportPrivateUsage=false

import json
from collections.abc import Iterator

import pytest
from PyQt6.QtWidgets import QApplication

from core.utils.system import app_data_path
from core.validation.widgets.yasb.quick_launch import QuickLaunchConfig
from core.widgets.services.quick_launch import query_history_store
from core.widgets.services.quick_launch.base_provider import ProviderResult
from core.widgets.services.quick_launch.providers import QueryHistoryProvider
from core.widgets.services.quick_launch.query_history_store import HistoryEntry
from core.widgets.services.quick_launch.service import QuickLaunchService
from core.widgets.yasb.quick_launch import QuickLaunchWidget


@pytest.fixture(autouse=True)
def empty_history() -> Iterator[None]:
    # conftest.py points LOCALAPPDATA at a temporary folder, so this is never the real history
    app_data_path("quick_launch_query_history.json").unlink(missing_ok=True)
    query_history_store._entries = None
    yield
    query_history_store._entries = None


@pytest.fixture
def widget(qapp: QApplication) -> Iterator[QuickLaunchWidget]:
    config = QuickLaunchConfig.model_validate(
        {
            "providers": {
                "apps": {"enabled": False},
                "color": {"enabled": False},
                "calculator": {"enabled": True},
                "query_history": {"enabled": True, "max_items": 5},
            }
        }
    )
    widget = QuickLaunchWidget(config)
    widget._popup = widget._create_popup()
    QuickLaunchWidget._active_instance = widget
    yield widget
    QuickLaunchWidget._active_instance = None
    widget._popup.close()
    widget.close()
    service = QuickLaunchService.instance()
    service._stop_workers()
    QuickLaunchService._instance = None


def _titles(provider: QueryHistoryProvider, text: str) -> list[str]:
    return [r.title for r in provider.get_results(text)]


def _queries() -> list[str]:
    return [e.query for e in query_history_store.entries()]


def test_record_dedups_caps_and_persists():
    for query in ["a", "b", "c", "b", "  ", ""]:
        query_history_store.record(query, max_items=10)
    assert _queries() == ["b", "c", "a"]

    query_history_store.record("d", "Result\n  on two lines", "Clipboard History", max_items=2)
    assert _queries() == ["d", "b"]

    path = app_data_path("quick_launch_query_history.json")
    assert json.loads(path.read_text(encoding="utf-8")) == [
        {"query": "d", "result": "Result on two lines", "provider": "Clipboard History"},
        {"query": "b", "result": "", "provider": ""},
    ]
    query_history_store._entries = None
    assert query_history_store.entries() == [
        HistoryEntry("d", "Result on two lines", "Clipboard History"),
        HistoryEntry("b"),
    ]


def test_loads_history_saved_as_plain_queries():
    path = app_data_path("quick_launch_query_history.json")
    path.write_text(json.dumps(["= 2*3", "", 5, {"query": "notepad", "result": "Notepad"}]), encoding="utf-8")
    assert query_history_store.entries() == [HistoryEntry("= 2*3"), HistoryEntry("notepad", "Notepad")]


def test_shows_the_last_result():
    query_history_store.record("old")
    query_history_store.record("x", "Notepad")
    query_history_store.record("= 2*3", "6", "Calculator")
    provider = QueryHistoryProvider({"prefix": "h"})
    assert [r.description for r in provider.get_results("h ")] == [
        "Last result: 6 · Calculator",
        "Last result: Notepad",
        "Search again",
    ]


def test_lists_newest_first_and_filters_by_best_match():
    for query in ["= 2*pi", "notepad", "? python tutorial", "note"]:
        query_history_store.record(query)
    provider = QueryHistoryProvider({"prefix": "h"})

    assert _titles(provider, "h ") == ["note", "? python tutorial", "notepad", "= 2*pi"]
    # Both start with "note" (same tier), so the newest stays first; the subsequence match comes last
    assert _titles(provider, "h note") == ["note", "notepad"]
    assert _titles(provider, "h pi") == ["= 2*pi", "? python tutorial"]


def test_context_menu_removes_and_clears():
    for query in ["a", "b", "c"]:
        query_history_store.record(query)
    provider = QueryHistoryProvider({"prefix": "h"})
    b = next(r for r in provider.get_results("h ") if r.title == "b")

    assert [a.id for a in provider.get_context_menu_actions(b)] == ["remove", "clear"]
    assert provider.execute_context_menu_action("remove", b).refresh_results
    assert _queries() == ["c", "a"]
    assert provider.execute_context_menu_action("clear", b).refresh_results
    assert _queries() == []


def test_picking_an_entry_refills_the_query_with_its_own_prefix(widget: QuickLaunchWidget):
    assert widget._popup is not None
    query_history_store.record("= 2*pi")
    widget.set_prefix_chip("h", "")
    provider = widget._get_provider("query_history")
    assert isinstance(provider, QueryHistoryProvider)

    assert provider.execute(provider.get_results("h ")[0]) is None
    assert widget._active_prefix == "="
    assert widget._popup.search_input.text() == "2*pi"

    # An entry without a prefix drops the "h" chip, even when the text already matches
    widget.set_prefix_chip("h", "notepad")
    widget.replace_search_query("notepad")
    assert widget._active_prefix is None
    assert widget._popup.search_input.text() == "notepad"


def test_running_a_result_records_the_full_query(widget: QuickLaunchWidget):
    assert widget._popup is not None and widget._result_model is not None
    widget.set_prefix_chip("=", "2*3")
    calc = ProviderResult(title="6", provider="calculator", action_data={"value": "6"})
    home = ProviderResult(title="=", provider="calculator", action_data={"_home": True, "prefix": "="})
    widget._result_model.set_results([calc, home], 16, 1.0)

    widget._execute_result(0)
    assert query_history_store.entries() == [HistoryEntry("= 2*3", "6", "Calculator")]

    # A home page tile only activates its prefix
    widget.set_prefix_chip("=", "4*5")
    widget._execute_result(1)
    assert _queries() == ["= 2*3"]

    # Picking a history entry refills the query and does not record it again
    query_history_store.record("notepad")
    widget.set_prefix_chip("h", "")
    entry = next(r for r in widget._get_provider("query_history").get_results("h ") if r.title == "= 2*3")  # type: ignore[union-attr]
    widget._result_model.set_results([entry], 16, 1.0)
    widget._execute_result(0)
    assert _queries() == ["notepad", "= 2*3"]
    assert widget._active_prefix == "="
