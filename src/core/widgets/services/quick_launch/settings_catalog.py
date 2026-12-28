"""The settings search catalog Windows ships for the Start menu, loaded once in the background.

Windows keeps it in ImmersiveControlPanel\\Settings\\AllSystemSettings_{GUID}.xml. It covers the pages and controls of
the Settings app and the classic Control Panel tasks, with a name and search keywords in the display language.
"""

import logging
import os
import re
import sys
import winreg
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable
from ctypes import byref
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock, Thread

from core.utils.win32.bindings.kernel32 import kernel32
from core.utils.win32.bindings.ole32 import CoInitialize, CoUninitialize
from core.utils.win32.bindings.shlwapi import SHLoadIndirectString
from core.utils.win32.bindings.user32 import GetSystemMetrics
from core.utils.win32.constants import (
    BATTERY_FLAG_NO_BATTERY,
    NID_EXTERNAL_PEN,
    NID_EXTERNAL_TOUCH,
    NID_INTEGRATED_PEN,
    NID_INTEGRATED_TOUCH,
    SM_DIGITIZER,
    SM_TABLETPC,
    VER_NT_WORKSTATION,
)
from core.utils.win32.registry_keys import CLSID_KEY, CONTROL_PANEL_NAMESPACE_KEY, WINDOWS_NT_CURRENT_VERSION_KEY
from core.utils.win32.structs import SYSTEM_POWER_STATUS
from core.widgets.services.quick_launch.settings_pages import SETTINGS_PAGE_URIS

CATALOG_DIR = Path(os.environ.get("SystemRoot", r"C:\Windows"), "ImmersiveControlPanel", "Settings")

_PAGE_FILENAME_PREFIX = "AAA_SettingsPage"
_REGISTRY_ROOTS = {
    "HKEY_LOCAL_MACHINE": winreg.HKEY_LOCAL_MACHINE,
    "HKEY_CURRENT_USER": winreg.HKEY_CURRENT_USER,
}
# Still in the catalog, but retired by Microsoft: the troubleshooters, the Internet Explorer options, Steps Recorder and
# Windows To Go. The Internet Options window itself (Microsoft.InternetOptions) stays.
_RETIRED = re.compile(r"\\msdt\.exe|\binetcpl\.cpl|\\psr\.exe|\bpwlauncher\.dll|^ms-contact-support:", re.IGNORECASE)
_WORD = re.compile(r"\w+")
_VARIANT_SUFFIX = re.compile(r"-\d+$")

# Match tiers, best first. From STRONG_MATCH up, a result is worth showing above a weak app match.
_NAME_EXACT, _NAME_PREFIX, _NAME_WORDS, STRONG_MATCH, _KEYWORD_WORDS, _WORD_PREFIXES, _SUBSTRING = range(7, 0, -1)


def _words(text: str) -> tuple[str, ...]:
    return tuple(_WORD.findall(text.lower()))


@dataclass(frozen=True)
class SettingsEntry:
    """A setting that can be searched and opened. The target is a URI, a shell path or a command line."""

    name: str
    target: str
    keywords: tuple[str, ...] = ()
    description: str = ""
    icon: str = ""
    is_page: bool = False
    _name_words: tuple[str, ...] = field(init=False, repr=False, compare=False)
    _keyword_words: frozenset[str] = field(init=False, repr=False, compare=False)
    _phrases: frozenset[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        phrases = frozenset(" ".join(_words(k)) for k in self.keywords)
        object.__setattr__(self, "_name_words", _words(self.name))
        object.__setattr__(self, "_phrases", phrases)
        object.__setattr__(self, "_keyword_words", frozenset(w for p in phrases for w in p.split()))

    def score(self, query: str) -> int:
        """How well the query matches, as a match tier, or 0 for no match.

        Unlike fuzzy_score, initials and scattered letters do not count: names are sentences, so short queries would
        match most of them.
        """
        words = _words(query)
        if not words:
            return 0
        phrase = " ".join(words)
        name = " ".join(self._name_words)
        if name in (phrase, f"{phrase} settings"):
            return _NAME_EXACT
        if name.startswith(f"{phrase} "):
            return _NAME_PREFIX
        if all(w in self._name_words for w in words):
            return _NAME_WORDS
        if phrase in self._phrases or _all_prefixes(words, self._name_words):
            return STRONG_MATCH
        if all(w in self._name_words or w in self._keyword_words for w in words):
            return _KEYWORD_WORDS
        if _all_prefixes(words, (*self._name_words, *self._keyword_words)):
            return _WORD_PREFIXES
        # Languages written without spaces have no word boundaries, so any part of a name counts there
        if (len(phrase) >= 3 or not phrase.isascii()) and phrase in name:
            return _SUBSTRING
        return 0


def _all_prefixes(words: Iterable[str], targets: Iterable[str]) -> bool:
    return all(any(t.startswith(w) for t in targets) for w in words)


def search(entries: Iterable[SettingsEntry], query: str) -> list[tuple[int, SettingsEntry]]:
    """Matching entries with their match tier, best first. Whole pages come before single settings in a tier."""
    phrase = " ".join(_words(query))
    scored = [(score, e) for e in entries if (score := e.score(query))]
    scored.sort(key=lambda s: (-s[0], not s[1].is_page, phrase not in s[1]._phrases, len(s[1].name)))  # pyright: ignore[reportPrivateUsage]
    return scored


def _read_registry(path: str, value: str | None = None) -> object | None:
    """A registry value, or True for an existing key when no value is named. None when missing."""
    root, _, key_path = path.partition("\\")
    try:
        with winreg.OpenKey(_REGISTRY_ROOTS[root], key_path) as key:
            return True if value is None else winreg.QueryValueEx(key, value)[0]
    except KeyError, OSError:
        return None


def _has_battery() -> bool:
    status = SYSTEM_POWER_STATUS()
    return bool(kernel32.GetSystemPowerStatus(byref(status))) and not status.BatteryFlag & BATTERY_FLAG_NO_BATTERY


def _is_home_edition() -> bool:
    edition = _read_registry(f"HKEY_LOCAL_MACHINE\\{WINDOWS_NT_CURRENT_VERSION_KEY}", "EditionID")
    return isinstance(edition, str) and edition.startswith("Core")


def _test(name: str, args: dict[str, str]) -> bool:
    match name:
        case "RegkeyExists":
            return _read_registry(args["Regkey"]) is not None
        case "RegvalExists":
            return _read_registry(args["Regkey"], args["Regval"]) is not None
        case "RegvalEquals":
            return str(_read_registry(args["Regkey"], args["Regval"])).lower() == args["RegvalExpected"].lower()
        case "SkuEquals":
            return args["Sku"] == "anyhome" and _is_home_edition()
        case "IsServer":
            return sys.getwindowsversion().product_type != VER_NT_WORKSTATION
        case "IsPenAvailable":
            return bool(GetSystemMetrics(SM_DIGITIZER) & (NID_INTEGRATED_PEN | NID_EXTERNAL_PEN))
        case "IsTouchAvailable":
            return bool(GetSystemMetrics(SM_DIGITIZER) & (NID_INTEGRATED_TOUCH | NID_EXTERNAL_TOUCH))
        case "IsTabletPC":
            return bool(GetSystemMetrics(SM_TABLETPC))
        case "IsMobilePC" | "IsMobilityCenterEnabled" | "IsPresentationSettingsEnabled":
            return _has_battery()
        case "COMCondition" | "IsUserAdmin":
            # BitLocker's own checks, and admin tasks that ask for elevation when opened
            return True
        case _:
            # Domain membership, offline files, infrared and Tap and send: rare enough to assume they are off
            return False


def condition_met(condition: str) -> bool:
    """Evaluate a catalog condition such as shcond://v1#IsServer;1, where the 1 negates the test."""
    name, _, rest = condition.partition("#")[2].partition(";")
    negate, *pairs = rest.split(";")
    try:
        return _test(name, dict(zip(pairs[::2], pairs[1::2], strict=False))) != (negate == "1")
    except KeyError:
        logging.debug("Unexpected settings catalog condition: %s", condition)
        return True


def _control_panel_items() -> set[str]:
    """Canonical names of the Control Panel items on this PC, in lower case."""
    names: set[str] = set()
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, CONTROL_PANEL_NAMESPACE_KEY) as namespace:
            clsids = [winreg.EnumKey(namespace, i) for i in range(winreg.QueryInfoKey(namespace)[0])]
    except OSError:
        return names
    for clsid in clsids:
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, f"{CLSID_KEY}\\{clsid}") as key:
                names.add(str(winreg.QueryValueEx(key, "System.ApplicationName")[0]).lower())
        except OSError:
            continue
    return names


def split_command(command: str) -> tuple[str, str]:
    """Split an expanded catalog command line into the program and its arguments."""
    program, extension, arguments = re.split(r"(\.exe)\b", command, maxsplit=1, flags=re.IGNORECASE)
    return program + extension, arguments.strip()


def launch_command(target: str) -> tuple[str, str | None]:
    """The file and parameters to open a target with."""
    if target.lower().startswith("microsoft."):
        name, _, page = target.partition("\\")
        return "control.exe", f"/name {name} /page {page}" if page else f"/name {name}"
    if re.search(r"\.exe\b", target, re.IGNORECASE):
        program, arguments = split_command(target)
        return program, arguments or None
    return target, None


def _classic_target(deep_link: str, control_panel_items: set[str]) -> str | None:
    """What to open for a classic entry, or None when it is retired or missing on this PC."""
    target = os.path.expandvars(deep_link.strip())
    if _RETIRED.search(target):
        return None
    if target.lower().startswith("microsoft."):
        return target if target.partition("\\")[0].lower() in control_panel_items else None
    if re.search(r"\.exe\b", target, re.IGNORECASE):
        return target if os.path.isfile(split_command(target)[0]) else None
    return target


def _page_uri(element: ET.Element) -> tuple[str, str] | None:
    """The first known page the setting is on, as (page ID, URI)."""
    for path in element.iter("Path"):
        # The deepest page comes last. The page is a Node in one catalog file and a PageID in the others.
        for node in reversed(path.findall("Node[@Type='Page']") + path.findall("PageID")):
            page = (node.text or "").strip()
            if uri := SETTINGS_PAGE_URIS.get(page):
                return page, uri
    return None


def _resolve(text: str | None) -> list[str]:
    """Resolve a resource string, or several joined ones such as @@shell32.dll,-1@shell32.dll,-2."""
    text = (text or "").strip()
    if not text:
        return []
    if not text.startswith("@"):
        return [text]
    references = [text] if text.startswith("@{") else [f"@{part}" for part in text.split("@") if part]
    return [value for r in references if (value := SHLoadIndirectString(r, 8192))]


def parse_catalog(path: Path) -> list[SettingsEntry]:
    """Read a catalog file and keep the settings that apply to this PC and can be opened, without duplicates."""
    # Windows ships alternative wordings of a setting as X, X-2, X-3 and picks one by feature flags we cannot read.
    # Take the wording for a feature that is off, which is also the one without regional names such as WLAN.
    variants: dict[str, list[ET.Element]] = {}
    for element in ET.parse(path).getroot().iter("SearchableContent"):
        condition = element.findtext(".//Condition")
        if condition is None or condition_met(condition):
            key = _VARIANT_SUFFIX.sub("", element.findtext("Filename", ""))
            variants.setdefault(key, []).append(element)

    control_panel_items = _control_panel_items()
    found: dict[tuple[str, str], SettingsEntry] = {}
    pages: dict[str, str] = {}
    page_of: dict[tuple[str, str], str] = {}
    for filename, elements in variants.items():
        element = min(elements, key=lambda e: "IncludeWithFeature" in e.attrib)
        page = _page_uri(element)
        deep_link = element.findtext(".//DeepLink")
        target = _classic_target(deep_link, control_panel_items) if deep_link else page[1] if page else None
        if target is None:
            continue
        name = " ".join(" ".join(_resolve(element.findtext(".//Description"))).split())
        if not name:
            continue
        info = [text for tag in ("HighKeywords", "Keywords") for text in _resolve(element.findtext(f".//{tag}"))]
        keywords = tuple(dict.fromkeys(k for text in info for part in text.split(";") if (k := part.strip())))
        is_page = page is not None and filename.startswith(_PAGE_FILENAME_PREFIX)

        key = (name.casefold(), target.casefold())
        if (known := found.get(key)) is not None:
            keywords = tuple(dict.fromkeys(known.keywords + keywords))
            is_page = is_page or known.is_page
        if page is not None and not deep_link:
            page_of[key] = page[0]
            if filename == f"AAA_{page[0]}":
                pages[page[0]] = name
        found[key] = SettingsEntry(name, target, keywords, is_page=is_page)

    entries: list[SettingsEntry] = []
    for key, entry in found.items():
        page = page_of.get(key)
        description = pages.get(page, "Windows Settings") if page else "Control Panel"
        if description == entry.name:
            description = "Windows Settings"
        entries.append(SettingsEntry(entry.name, entry.target, entry.keywords, description, is_page=entry.is_page))
    return entries


def _load_entries() -> list[SettingsEntry]:
    # Windows ships several catalogs and does not say which one it uses. The largest has the most settings.
    files = sorted(CATALOG_DIR.glob("AllSystemSettings_*.xml"), key=lambda p: p.stat().st_size, reverse=True)
    for path in files:
        try:
            if entries := parse_catalog(path):
                return entries
        except Exception:
            logging.warning("Quick Launch could not read the settings catalog %s", path, exc_info=True)
    return []


_lock = Lock()
_entries: list[SettingsEntry] | None = None
_waiting: list[Callable[[], None]] | None = None


def entries() -> list[SettingsEntry]:
    """The loaded catalog. Empty while it loads and when it cannot be read."""
    return _entries or []


def load(on_loaded: Callable[[], None]) -> None:
    """Load the catalog on a background thread, once per process, and call on_loaded there when it is ready.

    Does nothing when the catalog is already loaded.
    """
    global _waiting
    with _lock:
        if _entries is not None:
            return
        if _waiting is not None:
            _waiting.append(on_loaded)
            return
        _waiting = [on_loaded]
    Thread(target=_run, name="settings-catalog", daemon=True).start()


def _run() -> None:
    global _entries, _waiting
    loaded: list[SettingsEntry] = []
    hr = CoInitialize()
    try:
        loaded = _load_entries()
    except Exception:
        logging.warning("Quick Launch could not load the settings catalog", exc_info=True)
    finally:
        if hr >= 0:
            CoUninitialize()
    with _lock:
        _entries = loaded
        callbacks, _waiting = _waiting or [], None
    for callback in callbacks:
        callback()
