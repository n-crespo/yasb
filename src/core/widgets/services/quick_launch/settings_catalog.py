"""The settings search catalog Windows ships for the Start menu, loaded once in the background.

Windows keeps it in ImmersiveControlPanel\\Settings\\AllSystemSettings_{GUID}.xml. It covers the pages and controls of
the Settings app and the classic Control Panel tasks, with names in the display language.
"""

import logging
import os
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path

from core.utils.win32.app_loader import enumerate_control_panel_items
from core.utils.win32.bindings.shlwapi import SHLoadIndirectString
from core.widgets.services.quick_launch.settings_pages import SETTINGS_PAGE_URIS

CATALOG_DIR = Path(os.environ.get("SystemRoot", r"C:\Windows"), "ImmersiveControlPanel", "Settings")

# Still in the catalog, but retired by Microsoft: the troubleshooters, the Internet Explorer options, Steps Recorder and
# Windows To Go. The Internet Options window itself (Microsoft.InternetOptions) stays.
_RETIRED = re.compile(r"\\msdt\.exe|\binetcpl\.cpl|\\psr\.exe|\bpwlauncher\.dll|^ms-contact-support:", re.IGNORECASE)
_WORD = re.compile(r"\w+")
_PROGRAM = re.compile(r".*?\.exe\b", re.IGNORECASE)
_VARIANT_SUFFIX = re.compile(r"-\d+$")


@dataclass(frozen=True)
class SettingsEntry:
    """A setting that can be opened. The target is a URI, a shell path or a command line."""

    name: str
    target: str
    description: str = ""
    is_page: bool = False


def search(entries: Iterable[SettingsEntry], query: str) -> list[SettingsEntry]:
    """Entries with every query word at the start of a word in their name, those starting with the query first."""
    query = query.lower()
    words = _WORD.findall(query)
    matches = [
        e for e in entries if all(any(n.startswith(w) for n in _WORD.findall(e.name.lower())) for w in words) and words
    ]
    return sorted(matches, key=lambda e: (not e.name.lower().startswith(query), not e.is_page, len(e.name)))


def launch_command(target: str) -> tuple[str, str | None]:
    """The file and parameters to open a target with."""
    program = _PROGRAM.match(target)
    return (program[0], target[program.end() :].strip() or None) if program else (target, None)


def _classic_target(deep_link: str, control_panel_items: set[str]) -> str | None:
    """What to open for a classic entry, or None when it is retired or missing on this PC."""
    target = os.path.expandvars(deep_link.strip())
    if _RETIRED.search(target):
        return None
    if target.lower().startswith("microsoft."):
        item, _, page = target.partition("\\")
        command = f"control.exe /name {item}" + (f" /page {page}" if page else "")
        return command if item.lower() in control_panel_items else None
    program = _PROGRAM.match(target)
    return target if program is None or os.path.isfile(program[0]) else None


def _page_uri(element: ET.Element) -> str | None:
    """The first known page the setting is on. It is a Node in one catalog file and a PageID in the others."""
    ids = ((n.text or "").strip() for path in element.iter("Path") for n in path)
    return next((SETTINGS_PAGE_URIS[i] for i in ids if i in SETTINGS_PAGE_URIS), None)


def parse_catalog(path: Path) -> list[SettingsEntry]:
    """Read a catalog file and keep the settings that can be opened, without duplicates."""
    # Windows ships alternative wordings of a setting as X, X-2, X-3 and picks one by feature flags we cannot read.
    # Take the wording for a feature that is off, which is also the one without regional names such as WLAN.
    variants: dict[str, list[ET.Element]] = {}
    for element in ET.parse(path).getroot().iter("SearchableContent"):
        key = _VARIANT_SUFFIX.sub("", element.findtext("Filename", ""))
        variants.setdefault(key, []).append(element)

    control_panel_items = {canonical.lower() for _, _, canonical, _ in enumerate_control_panel_items()}
    found: dict[tuple[str, str], SettingsEntry] = {}
    page_names: dict[str, str] = {}
    for filename, elements in variants.items():
        element = min(elements, key=lambda e: "IncludeWithFeature" in e.attrib)
        deep_link = element.findtext(".//DeepLink")
        target = _classic_target(deep_link, control_panel_items) if deep_link else _page_uri(element)
        name = element.findtext(".//Description", "").strip()
        if name.startswith("@"):
            name = SHLoadIndirectString(name) or ""
        if target is None or not name:
            continue
        is_page = filename.removeprefix("AAA_") in SETTINGS_PAGE_URIS
        if is_page:
            page_names[target] = name
        key = (name.casefold(), target.casefold())
        if is_page or key not in found:
            description = "Control Panel" if deep_link else "Windows Settings"
            found[key] = SettingsEntry(name, target, description, is_page)
    return [e if e.is_page else replace(e, description=page_names.get(e.target, e.description)) for e in found.values()]


@cache
def load() -> list[SettingsEntry]:
    """The catalog of this PC, or an empty list when it cannot be read. Takes about a second the first time."""
    # Windows ships several catalogs and does not say which one it uses. The largest has the most settings.
    files = sorted(CATALOG_DIR.glob("AllSystemSettings_*.xml"), key=lambda p: p.stat().st_size, reverse=True)
    for path in files:
        try:
            if entries := parse_catalog(path):
                return entries
        except Exception:
            logging.warning("Quick Launch could not read the settings catalog %s", path, exc_info=True)
    return []
