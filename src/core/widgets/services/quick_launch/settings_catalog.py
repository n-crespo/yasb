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
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path

from core.utils.win32.app_loader import enumerate_control_panel_items
from core.utils.win32.bindings.shlwapi import SHLoadIndirectString
from core.utils.win32.registry_keys import WINDOWS_NT_CURRENT_VERSION_KEY
from core.widgets.services.quick_launch.settings_pages import SETTINGS_PAGE_URIS

CATALOG_DIR = Path(os.environ.get("SystemRoot", r"C:\Windows"), "ImmersiveControlPanel", "Settings")

_REGISTRY_ROOTS = {
    "HKEY_LOCAL_MACHINE": winreg.HKEY_LOCAL_MACHINE,
    "HKEY_CURRENT_USER": winreg.HKEY_CURRENT_USER,
}
# Still in the catalog, but retired by Microsoft: the troubleshooters, the Internet Explorer options, Steps Recorder and
# Windows To Go. The Internet Options window itself (Microsoft.InternetOptions) stays.
_RETIRED = re.compile(r"\\msdt\.exe|\binetcpl\.cpl|\\psr\.exe|\bpwlauncher\.dll|^ms-contact-support:", re.IGNORECASE)
# Rare enough to not be worth a check. Other conditions without one, such as a battery or BitLocker, count as met.
_ASSUMED_OFF = {
    "IsIrDASupported",
    "IsMachineOnDomain",
    "IsOfflineFilesEnabled",
    "IsPenAvailable",
    "IsProximityProviderAvailable",
    "IsTabletPC",
    "IsTouchAvailable",
}
_WORD = re.compile(r"\w+")
_PROGRAM = re.compile(r".*?\.exe\b", re.IGNORECASE)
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
    phrases: frozenset[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        phrases = frozenset(" ".join(_words(k)) for k in self.keywords)
        object.__setattr__(self, "_name_words", _words(self.name))
        object.__setattr__(self, "phrases", phrases)
        object.__setattr__(self, "_keyword_words", frozenset(w for p in phrases for w in p.split()))

    def score(self, words: tuple[str, ...]) -> int:
        """How well the query matches, as a match tier, or 0 for no match.

        Unlike fuzzy_score, initials and scattered letters do not count: names are sentences, so short queries would
        match most of them.
        """
        phrase = " ".join(words)
        name = " ".join(self._name_words)
        if name in (phrase, f"{phrase} settings"):
            return _NAME_EXACT
        if name.startswith(f"{phrase} "):
            return _NAME_PREFIX
        if all(w in self._name_words for w in words):
            return _NAME_WORDS
        if phrase in self.phrases or _all_prefixes(words, self._name_words):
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
    words = _words(query)
    phrase = " ".join(words)
    scored = [(score, e) for e in entries if words and (score := e.score(words))]
    scored.sort(key=lambda s: (-s[0], not s[1].is_page, phrase not in s[1].phrases, len(s[1].name)))
    return scored


def _read_registry(path: str, value: str | None = None) -> object | None:
    """A registry value, or True for an existing key when no value is named. None when missing."""
    root, _, key_path = path.partition("\\")
    try:
        with winreg.OpenKey(_REGISTRY_ROOTS[root], key_path) as key:
            return True if value is None else winreg.QueryValueEx(key, value)[0]
    except KeyError, OSError:
        return None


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
            return sys.getwindowsversion().product_type != 1  # VER_NT_WORKSTATION
        case _:
            return name not in _ASSUMED_OFF


def condition_met(condition: str) -> bool:
    """Evaluate a catalog condition such as shcond://v1#IsServer;1, where the 1 negates the test."""
    name, _, rest = condition.partition("#")[2].partition(";")
    negate, *pairs = rest.split(";")
    try:
        return _test(name, dict(zip(pairs[::2], pairs[1::2], strict=False))) != (negate == "1")
    except KeyError:
        logging.debug("Unexpected settings catalog condition: %s", condition)
        return True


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

    control_panel_items = {canonical.lower() for _, _, canonical, _ in enumerate_control_panel_items()}
    found: dict[tuple[str, str], SettingsEntry] = {}
    page_names: dict[str, str] = {}
    for filename, elements in variants.items():
        element = min(elements, key=lambda e: "IncludeWithFeature" in e.attrib)
        deep_link = element.findtext(".//DeepLink")
        target = _classic_target(deep_link, control_panel_items) if deep_link else _page_uri(element)
        name = " ".join(" ".join(_resolve(element.findtext(".//Description"))).split())
        if target is None or not name:
            continue
        key = (name.casefold(), target.casefold())
        known = found.get(key)
        info = [text for tag in ("HighKeywords", "Keywords") for text in _resolve(element.findtext(f".//{tag}"))]
        keywords = [k for text in info for part in text.split(";") if (k := part.strip())]
        is_page = filename.removeprefix("AAA_") in SETTINGS_PAGE_URIS
        if is_page:
            page_names[target] = name
        found[key] = SettingsEntry(
            name,
            target,
            tuple(dict.fromkeys([*(known.keywords if known else ()), *keywords])),
            "Control Panel" if deep_link else "Windows Settings",
            is_page=is_page or (known is not None and known.is_page),
        )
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
