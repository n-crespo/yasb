# pyright: reportPrivateUsage=false

import sys
import winreg
from pathlib import Path
from threading import Event

import pytest

from core.widgets.services.quick_launch import settings_catalog
from core.widgets.services.quick_launch.base_provider import ProviderResult
from core.widgets.services.quick_launch.providers import settings as settings_provider
from core.widgets.services.quick_launch.providers.settings import SettingsProvider
from core.widgets.services.quick_launch.settings_catalog import SettingsEntry, condition_met, launch_command
from core.widgets.services.quick_launch.workers import lift_strong_matches

_PERFORMANCE = r"%windir%\system32\SystemPropertiesPerformance.exe"


def _content(filename: str, name: str, body: str = "", keywords: str = "", attributes: str = "") -> str:
    return f"""<SearchableContent {attributes}>
      <Filename>{filename}</Filename>
      {body}
      <SettingInformation><Description>{name}</Description><HighKeywords>{keywords}</HighKeywords></SettingInformation>
    </SearchableContent>"""


def _link(target: str, condition: str = "") -> str:
    condition = f"<Condition>{condition}</Condition>" if condition else ""
    return f"<ApplicationInformation><DeepLink>{target}</DeepLink>{condition}</ApplicationInformation>"


def _parse(tmp_path: Path, *contents: str) -> dict[str, SettingsEntry]:
    path = tmp_path / "AllSystemSettings_{TEST}.xml"
    path.write_text(f"<PCSettings>{''.join(contents)}</PCSettings>", encoding="utf-8")
    return {e.name: e for e in settings_catalog.parse_catalog(path)}


@pytest.fixture
def catalog(monkeypatch: pytest.MonkeyPatch) -> list[SettingsEntry]:
    """A loaded catalog, so no provider reads the one on this PC."""
    entries = [
        SettingsEntry("Adjust the appearance and performance of Windows", _PERFORMANCE, ("sluggish", "visual effects")),
        SettingsEntry("Set tablet buttons to perform certain tasks", "Microsoft.TabletPCSettings"),
        SettingsEntry("Display settings", "ms-settings:display", ("projector",), is_page=True),
        SettingsEntry("Night light", "ms-settings:display"),
        SettingsEntry("Night light strength", "ms-settings:display"),
    ]
    monkeypatch.setattr(settings_catalog, "_entries", entries)
    return entries


def _titles(provider: SettingsProvider, text: str) -> list[str]:
    return [r.title for r in provider.get_results(text)]


def test_finds_settings_by_name_and_keyword(catalog: list[SettingsEntry]):
    provider = SettingsProvider({"prefix": "*"})
    for query in ("performance", "sluggish", "visual eff"):
        assert _titles(provider, query) == ["Adjust the appearance and performance of Windows"]
    # Initials and scattered letters do not match
    assert "Set tablet buttons to perform certain tasks" not in _titles(provider, "st")


def test_catalog_extends_the_built_in_pages(catalog: list[SettingsEntry]):
    provider = SettingsProvider({"prefix": "@"})
    assert _titles(provider, "@ projector") == ["Display"]
    assert _titles(provider, "@ night light") == ["Night light", "Night light strength"]
    display, strength = provider.get_results("@ display")[0], provider.get_results("@ strength")[0]
    assert strength.icon_char == display.icon_char


def test_built_in_pages_work_without_a_catalog(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    loaded = Event()
    monkeypatch.setattr(settings_catalog, "_entries", None)
    (tmp_path / "AllSystemSettings_{BAD}.xml").write_text("not xml", encoding="utf-8")
    monkeypatch.setattr(settings_catalog, "CATALOG_DIR", tmp_path)
    settings_catalog.load(loaded.set)
    assert loaded.wait(10)
    assert settings_catalog.entries() == []

    provider = SettingsProvider({"prefix": "@"})
    assert len(provider.get_results("@ ")) == len(settings_provider._SETTINGS_PAGES)
    for page in settings_provider._SETTINGS_PAGES:
        for query in (page["title"], *page["keywords"]):
            assert page["title"] in _titles(provider, f"@ {query}"), query


def test_combined_results_are_capped(monkeypatch: pytest.MonkeyPatch):
    entries = [SettingsEntry(f"Gadget {i}", f"ms-settings:{i}") for i in range(40)]
    monkeypatch.setattr(settings_catalog, "_entries", entries)
    assert len(SettingsProvider({"prefix": "*"}).get_results("gadget")) == settings_provider._MAX_COMBINED_RESULTS
    assert len(SettingsProvider({"prefix": "@"}).get_results("@ gadget")) == 40


def test_parses_pages_and_classic_links(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings_catalog, "_control_panel_items", lambda: {"microsoft.mouse"})
    node = "<SettingPaths><Path><Node Type='Page'>SettingsPageTaskbar</Node><Node Type='Group'>G</Node></Path></SettingPaths>"
    page_id = "<SettingPaths><Path><PageID>SettingsPageTaskbar</PageID></Path></SettingPaths>"
    entries = _parse(
        tmp_path,
        _content("AAA_SettingsPageTaskbar", "Taskbar settings", node),
        _content("AAA_Hide", "Hide it", page_id, "auto hide; dock ;auto hide"),
        _content("AAA_Unknown", "Unknown page", "<Path><PageID>SettingsPageNope</PageID></Path>"),
        _content("Classic_1", "Performance", _link(_PERFORMANCE)),
        _content("Classic_2", "Pointer", _link(r"Microsoft.Mouse\2")),
        _content("Classic_3", "Not on this PC", _link("Microsoft.WorkFolders")),
        _content("Classic_4", "Missing program", _link(r"%windir%\system32\nope-yasb.exe")),
        _content("Classic_5", "Troubleshooter", _link(r"%windir%\system32\msdt.exe -id X")),
        _content("Classic_6", "Server only", _link("shell:::{0}", "shcond://v1#RegkeyExists;0;Regkey;HKEY_X\\A")),
    )
    assert list(entries) == ["Taskbar settings", "Hide it", "Performance", "Pointer"]
    assert entries["Taskbar settings"].is_page
    assert entries["Hide it"].target == "ms-settings:taskbar"
    assert entries["Hide it"].keywords == ("auto hide", "dock")
    assert entries["Hide it"].description == "Taskbar settings"
    assert entries["Pointer"].description == "Control Panel"


def test_keeps_one_wording_of_a_setting(tmp_path: Path):
    page = "<Path><PageID>SettingsPageNetworkWiFi</PageID></Path>"
    entries = _parse(
        tmp_path,
        _content("AAA_SettingsPageNetworkWiFi-2", "WLAN settings", page, attributes='IncludeWithFeature="X"'),
        _content("AAA_SettingsPageNetworkWiFi", "Wi-Fi settings", page, "a", attributes='ExcludeWithFeature="X"'),
        _content("AAA_Other", "Wi-Fi settings", page, "b"),
    )
    assert list(entries) == ["Wi-Fi settings"]
    assert entries["Wi-Fi settings"].keywords == ("a", "b")


def test_conditions():
    key = r"Regkey;HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows NT\CurrentVersion"
    is_server = sys.getwindowsversion().product_type != 1
    assert condition_met(f"shcond://v1#RegkeyExists;0;{key}")
    assert not condition_met(f"shcond://v1#RegkeyExists;1;{key}")
    assert not condition_met(f"shcond://v1#RegvalExists;0;{key};Regval;NopeYasb")
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
        build = winreg.QueryValueEx(k, "CurrentBuild")[0]
    assert condition_met(f"shcond://v1#RegvalEquals;0;{key};Regval;CurrentBuild;RegvalExpected;{build}")
    assert condition_met("shcond://v1#IsServer;1") != is_server


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("ms-settings:display", ("ms-settings:display", None)),
        ("shell:::{26EE0668}\\3", ("shell:::{26EE0668}\\3", None)),
        ("Microsoft.PowerOptions", ("control.exe", "/name Microsoft.PowerOptions")),
        (r"Microsoft.Mouse\2", ("control.exe", "/name Microsoft.Mouse /page 2")),
        (r"C:\W\cttune.exe", (r"C:\W\cttune.exe", None)),
        (r"C:\W\mmc.exe C:\W\certmgr.msc", (r"C:\W\mmc.exe", r"C:\W\certmgr.msc")),
    ],
)
def test_launch_command(target: str, expected: tuple[str, str | None]):
    assert launch_command(target) == expected


def test_strong_matches_move_above_weak_ones_only():
    good, weak1, weak2 = (ProviderResult(t, is_weak_match=t.startswith("weak")) for t in ("good", "weak1", "weak2"))
    other = ProviderResult("other")
    strong, late = ProviderResult("strong", is_strong_match=True), ProviderResult("late")
    results = [good, weak1, weak2, other, strong, late]
    assert [r.title for r in lift_strong_matches(results)] == ["good", "strong", "weak1", "weak2", "other", "late"]
    # Without weak matches the provider order stays
    assert lift_strong_matches([good, other, strong]) == [good, other, strong]
