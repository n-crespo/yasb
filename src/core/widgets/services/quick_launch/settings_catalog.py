"""Classic Control Panel tasks and tools from the settings search catalog Windows ships for the Start menu.

Windows keeps it in ImmersiveControlPanel\\Settings\\AllSystemSettings_{GUID}.xml. Its entries for the Settings app are
left out.
"""

import logging
import os
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from core.utils.win32.app_loader import enumerate_control_panel_items
from core.utils.win32.bindings.shlwapi import SHLoadIndirectString

CATALOG_DIR = Path(os.environ.get("SystemRoot", r"C:\Windows"), "ImmersiveControlPanel", "Settings")

# Still in the catalog, but retired by Microsoft: the troubleshooters, the Internet Explorer options, Steps Recorder and
# Windows To Go. The Internet Options window itself (Microsoft.InternetOptions) stays.
_RETIRED = re.compile(r"\\msdt\.exe|\binetcpl\.cpl|\\psr\.exe|\bpwlauncher\.dll|^ms-contact-support:", re.IGNORECASE)
# Control Panel items that Windows 11 redirects to the Settings app
_OPENS_SETTINGS = {"microsoft.defaultprograms", "microsoft.fonts", "microsoft.system", "microsoft.taskbar"}
_WORD = re.compile(r"\w+")
_PROGRAM = re.compile(r".*?\.exe\b", re.IGNORECASE)


@dataclass(frozen=True)
class SettingsEntry:
    """A setting that can be opened. The target is a shell path or a command line."""

    name: str
    target: str


def search(entries: Iterable[SettingsEntry], query: str) -> list[SettingsEntry]:
    """Entries with every query word at the start of a word in their name, those starting with the query first."""
    query = query.lower()
    words = _WORD.findall(query)
    matches = [
        e for e in entries if words and all(any(n.startswith(w) for n in _WORD.findall(e.name.lower())) for w in words)
    ]
    return sorted(matches, key=lambda e: (not e.name.lower().startswith(query), len(e.name)))


def launch_command(target: str) -> tuple[str, str | None]:
    """The file and parameters to open a target with."""
    program = _PROGRAM.match(target)
    return (program[0], target[program.end() :].strip() or None) if program else (target, None)


def _classic_target(deep_link: str, control_panel_items: set[str]) -> str | None:
    """What to open for an entry, or None when it is retired, missing on this PC or part of the Settings app."""
    target = os.path.expandvars(deep_link.strip())
    if _RETIRED.search(target):
        return None
    if target.lower().startswith("microsoft."):
        item, _, page = target.partition("\\")
        command = f"control.exe /name {item}" + (f" /page {page}" if page else "")
        return command if item.lower() in control_panel_items - _OPENS_SETTINGS else None
    program = _PROGRAM.match(target)
    return target if program is None or os.path.isfile(program[0]) else None


def parse_catalog(path: Path) -> list[SettingsEntry]:
    """Read a catalog file and keep the classic entries that can be opened, without duplicates."""
    control_panel_items = {canonical.lower() for _, _, canonical, _ in enumerate_control_panel_items()}
    found: dict[SettingsEntry, None] = {}
    for element in ET.parse(path).getroot().iter("SearchableContent"):
        # Entries without a link are pages and controls of the Settings app
        target = _classic_target(element.findtext(".//DeepLink", ""), control_panel_items)
        name = element.findtext(".//Description", "").strip()
        if target and name.startswith("@"):
            name = SHLoadIndirectString(name)
        if target and name:
            found[SettingsEntry(name, target)] = None
    return list(found)


@cache
def load() -> list[SettingsEntry]:
    """The catalog of this PC, or an empty list when it cannot be read."""
    # Windows ships several catalogs and does not say which one it uses. The largest has the most settings.
    files = sorted(CATALOG_DIR.glob("AllSystemSettings_*.xml"), key=lambda p: p.stat().st_size, reverse=True)
    for path in files:
        try:
            if entries := parse_catalog(path):
                return entries
        except Exception:
            logging.warning("Quick Launch could not read the settings catalog %s", path, exc_info=True)
    return []
