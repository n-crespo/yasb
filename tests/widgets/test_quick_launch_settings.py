# pyright: reportPrivateUsage=false

from pathlib import Path

import pytest

from core.widgets.services.quick_launch import settings_catalog
from core.widgets.services.quick_launch.providers import settings as settings_provider
from core.widgets.services.quick_launch.providers.settings import SettingsProvider
from core.widgets.services.quick_launch.settings_catalog import SettingsEntry, launch_command


def _content(name: str, target: str = "") -> str:
    link = f"<ApplicationInformation><DeepLink>{target}</DeepLink></ApplicationInformation>" if target else ""
    return f"<SearchableContent>{link}<Description>{name}</Description></SearchableContent>"


def _titles(provider: SettingsProvider, text: str) -> list[str]:
    return [r.title for r in provider.get_results(text)]


def test_finds_control_panel_tasks_by_title(monkeypatch: pytest.MonkeyPatch):
    performance = "Adjust the appearance and performance of Windows"
    entries = [
        SettingsEntry("Calibrate display color", "dccw.exe"),
        SettingsEntry(performance, "SystemPropertiesPerformance.exe"),
        SettingsEntry("Set tablet buttons to perform certain tasks", "tablet.exe"),
    ]
    monkeypatch.setattr(settings_catalog, "load", lambda: entries)
    provider = SettingsProvider({"prefix": "@"})
    provider._load_catalog()

    assert _titles(provider, "@ performance") == [performance]
    assert _titles(provider, "@ appear perf") == [performance]
    assert _titles(provider, "@ display") == ["Display", "Calibrate display color"]
    # Initials and scattered letters do not match
    assert "Set tablet buttons to perform certain tasks" not in _titles(provider, "@ st")


def test_built_in_pages_work_without_a_catalog(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    (tmp_path / "AllSystemSettings_{BAD}.xml").write_text("not xml", encoding="utf-8")
    monkeypatch.setattr(settings_catalog, "CATALOG_DIR", tmp_path)
    monkeypatch.setattr(settings_catalog, "load", settings_catalog.load.__wrapped__)
    assert settings_catalog.load() == []

    provider = SettingsProvider({"prefix": "@"})
    provider._load_catalog()
    assert len(provider.get_results("@ ")) == len(settings_provider._SETTINGS_PAGES)
    assert _titles(provider, "@ wifi") == ["Wi-Fi"]


def test_keeps_classic_entries_that_can_be_opened(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    items = [("", "", name, None) for name in ("Microsoft.Mouse", "Microsoft.System")]
    monkeypatch.setattr(settings_catalog, "enumerate_control_panel_items", lambda: items)
    contents = [
        _content("Performance", r"%windir%\system32\SystemPropertiesPerformance.exe"),
        _content("Performance", r"%windir%\system32\SystemPropertiesPerformance.exe"),
        _content("Pointer", r"Microsoft.Mouse\2"),
        _content("Settings app page"),
        _content("Redirected to Settings", "Microsoft.System"),
        _content("Not on this PC", "Microsoft.WorkFolders"),
        _content("Missing program", r"%windir%\system32\nope-yasb.exe"),
        _content("Troubleshooter", r"%windir%\system32\msdt.exe -id X"),
    ]
    path = tmp_path / "AllSystemSettings_{TEST}.xml"
    path.write_text(f"<PCSettings>{''.join(contents)}</PCSettings>", encoding="utf-8")

    entries = settings_catalog.parse_catalog(path)
    assert [e.name for e in entries] == ["Performance", "Pointer"]
    assert entries[1].target == "control.exe /name Microsoft.Mouse /page 2"


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("ms-settings:display", ("ms-settings:display", None)),
        (r"C:\W\cttune.exe", (r"C:\W\cttune.exe", None)),
        (r"C:\W\mmc.exe C:\W\certmgr.msc", (r"C:\W\mmc.exe", r"C:\W\certmgr.msc")),
    ],
)
def test_launch_command(target: str, expected: tuple[str, str | None]):
    assert launch_command(target) == expected
