"""Import Gemini Apps My Activity JSON as append-only conversation logs; pull is out of scope."""

from __future__ import annotations

import json
import re
import zipfile
import zlib
from collections.abc import Iterable, Mapping
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import cast
from urllib.parse import urlsplit

from siftd.dateparse import to_utc
from siftd.errors import UserInputError
from siftd.fetch.mirror import MirrorEntry, validate_component

NAME = "gemini_web"
KIND = "log"
_NO_THREAD_ID = "activity-no-thread"
_THREAD_PATH = re.compile(r"^/app/([^/]+)/?$", re.IGNORECASE)


def _is_activity_name(name: str, suffix: str) -> bool:
    return PurePosixPath(name).name.casefold() == f"myactivity.{suffix}"


def _rows(payload: object) -> list[object]:
    if isinstance(payload, list):
        return cast(list[object], payload)
    if isinstance(payload, dict):
        return [cast(dict[str, object], payload)]
    return []


def _is_gemini_activity(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    record = cast(dict[str, object], value)
    products = record.get("products")
    controls = record.get("activityControls")
    is_gemini = (
        record.get("header") == "Gemini Apps"
        or isinstance(products, list) and "Gemini Apps" in products
        or isinstance(controls, list) and "Gemini Apps" in controls
    )
    return is_gemini and isinstance(record.get("title"), str) and isinstance(record.get("time"), str)


def _valid_payload(payload: object) -> bool:
    return any(_is_gemini_activity(row) for row in _rows(payload))


def _read_json(raw: bytes | str) -> object | None:
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
        return None
    return payload if _valid_payload(payload) else None


def _directory_files(path: Path, suffix: str) -> list[Path]:
    expected = f"myactivity.{suffix}"
    return sorted(candidate for candidate in path.rglob("*") if candidate.is_file() and candidate.name.casefold() == expected)


def _zip_names(path: Path, suffix: str) -> list[str]:
    expected = f"myactivity.{suffix}"
    with zipfile.ZipFile(path) as archive:
        return [name for name in archive.namelist() if not name.endswith("/") and PurePosixPath(name).name.casefold() == expected]


def _json_candidates(path: Path) -> list[Path | str]:
    if path.is_dir():
        return cast(list[Path | str], _directory_files(path, "json"))
    if path.suffix.casefold() == ".zip":
        if not zipfile.is_zipfile(path):
            return []
        return cast(list[Path | str], _zip_names(path, "json"))
    return [path] if _is_activity_name(path.name, "json") else []


def _has_valid_json(path: Path) -> bool:
    try:
        candidates = _json_candidates(path)
    except (OSError, RuntimeError, zipfile.BadZipFile):
        return False
    for candidate in candidates:
        try:
            if isinstance(candidate, Path):
                if _read_json(candidate.read_bytes()) is not None:
                    return True
            else:
                with zipfile.ZipFile(path) as archive:
                    if _read_json(archive.read(candidate)) is not None:
                        return True
        except (OSError, RuntimeError, zipfile.BadZipFile, KeyError, zlib.error):
            continue
    return False


def _is_gemini_html(name: str, content: bytes) -> bool:
    parts = (part.casefold() for part in PurePosixPath(name).parts)
    return "gemini apps" in parts or b"gemini apps" in content.lower()


def _has_html(path: Path) -> bool:
    if path.is_dir():
        for candidate in _directory_files(path, "html"):
            try:
                if _is_gemini_html(str(candidate), candidate.read_bytes()):
                    return True
            except OSError:
                continue
        return False
    if path.suffix.casefold() == ".zip":
        if not zipfile.is_zipfile(path):
            return False
        try:
            with zipfile.ZipFile(path) as archive:
                return any(
                    _is_gemini_html(name, archive.read(name))
                    for name in _zip_names(path, "html")
                )
        except (OSError, RuntimeError, zipfile.BadZipFile, KeyError, zlib.error):
            return False
    if not _is_activity_name(path.name, "html"):
        return False
    try:
        return _is_gemini_html(str(path), path.read_bytes())
    except OSError:
        return False


def sniff(path: Path) -> bool:
    """Claim Gemini Apps MyActivity JSON, or its HTML form so it gets actionable rejection."""
    if _has_html(path):
        return True
    if path.suffix.casefold() == ".zip" and not zipfile.is_zipfile(path):
        return False
    return _has_valid_json(path)


def _thread_id(record: Mapping[str, object]) -> str | None:
    details = record.get("details")
    if not isinstance(details, list):
        return None
    for detail in details:
        if not isinstance(detail, dict):
            continue
        detail_object = cast(dict[str, object], detail)
        url = detail_object.get("url")
        if not isinstance(url, str):
            continue
        parsed = urlsplit(url)
        if parsed.hostname != "gemini.google.com":
            continue
        match = _THREAD_PATH.fullmatch(parsed.path)
        if match:
            identifier = match.group(1)
            try:
                return validate_component(identifier, label="conversation id")
            except ValueError:
                continue
    return None


def _prompt(title: str) -> str:
    """Strip the localized Gemini activity verb before its colon, when present."""
    separator = min((position for delimiter in (":", "：") if (position := title.find(delimiter)) >= 0), default=-1)
    if separator < 0:
        return title.strip()
    prefix = title[:separator]
    # Gemini remains the product name in localized My Activity labels. Requiring
    # it in the prefix avoids treating a user's own colon as the activity verb.
    if "gemini" not in prefix.casefold():
        return title.strip()
    return title[separator + 1 :].strip()


class _HtmlText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        text = data.strip()
        if text:
            self.parts.append(text)


def _activity_record(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or not _is_gemini_activity(value):
        raise ValueError("activity record is not a Gemini Apps entry with title and time")
    raw = cast(dict[str, object], value)
    when = raw.get("time")
    title = raw.get("title")
    assert isinstance(when, str) and isinstance(title, str)
    normalized_time = to_utc(when).isoformat()
    response_html = raw.get("safeHtmlItem")
    response_text = ""
    if isinstance(response_html, str):
        parser = _HtmlText()
        parser.feed(response_html)
        parser.close()
        response_text = "\n".join(parser.parts)
    record = dict(raw)
    # The log writer's identity is exactly (time, prompt digest). Keep these
    # normalized fields beside the original Takeout values for downstream decode.
    record["time"] = normalized_time
    record["prompt"] = _prompt(title)
    record["thread_id"] = _thread_id(raw)
    record["response_text"] = response_text
    return record


def _decode(payload: object, *, source: str) -> tuple[list[MirrorEntry], list[str]]:
    rows = _rows(payload)
    groups: dict[str, list[dict[str, object]]] = {}
    failures: list[str] = []
    for index, row in enumerate(rows):
        if not _is_gemini_activity(row):
            continue
        try:
            record = _activity_record(row)
            conversation_id = record["thread_id"]
            if not isinstance(conversation_id, str):
                conversation_id = _NO_THREAD_ID
            groups.setdefault(conversation_id, []).append(record)
        except (OverflowError, TypeError, ValueError) as exc:
            failures.append(f"{source}: activity {index}: {exc}")

    entries: list[MirrorEntry] = []
    for conversation_id, records in groups.items():
        validate_component(conversation_id, label="conversation id")
        latest = max(to_utc(cast(str, record["time"])) for record in records)
        entries.append(
            MirrorEntry(
                NAME,
                conversation_id,
                latest.isoformat(),
                "takeout",
                records,
            )
        )
    return entries, failures


def _html_error() -> UserInputError:
    return UserInputError(
        "Gemini Takeout HTML exports are not supported because their timestamps can be shifted; "
        "re-export My Activity → Gemini Apps as JSON."
    )


def explode(path: Path) -> Iterable[MirrorEntry]:
    """Group Takeout activity by Gemini thread URL; retain unlinked rows in one ignored bucket."""
    if _has_html(path) and not _has_valid_json(path):
        raise _html_error()

    entries: list[MirrorEntry] = []
    failures: list[str] = []
    if path.is_dir():
        for candidate in _directory_files(path, "json"):
            try:
                payload = _read_json(candidate.read_bytes())
                if payload is None:
                    failures.append(f"{candidate.name}: invalid Gemini Apps MyActivity JSON")
                    continue
                decoded, row_failures = _decode(payload, source=candidate.name)
                entries.extend(decoded)
                failures.extend(row_failures)
            except (OSError, RuntimeError, TypeError, ValueError) as exc:
                failures.append(f"{candidate.name}: {exc}")
    elif path.suffix.casefold() == ".zip":
        with zipfile.ZipFile(path) as archive:
            for name in _zip_names(path, "json"):
                try:
                    payload = _read_json(archive.read(name))
                    if payload is None:
                        failures.append(f"{name}: invalid Gemini Apps MyActivity JSON")
                        continue
                    decoded, row_failures = _decode(payload, source=name)
                    entries.extend(decoded)
                    failures.extend(row_failures)
                except (OSError, RuntimeError, TypeError, ValueError, KeyError, zipfile.BadZipFile, zlib.error) as exc:
                    failures.append(f"{name}: {exc}")
    else:
        try:
            payload = _read_json(path.read_bytes())
        except (OSError, RuntimeError) as exc:
            raise ValueError(f"Could not read Gemini Takeout JSON {path.name}: {exc}") from exc
        if payload is None:
            raise ValueError("Gemini Takeout must contain Gemini Apps MyActivity JSON records")
        entries, failures = _decode(payload, source=path.name)

    yield from entries
    if failures:
        raise ValueError("Malformed Gemini Takeout activity record(s): " + "; ".join(failures))
