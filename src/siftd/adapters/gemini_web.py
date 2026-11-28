"""Decoder for Gemini Apps Takeout logs stored in siftd's acquisition mirror."""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import cast

from siftd.adapters import web_mirror
from siftd.adapters.records import Ignored, PromptRec, Record, ResponseRec, Session, Unknown
from siftd.adapters.web_mirror import object_or_empty as _object
from siftd.adapters.web_mirror import timestamp as _timestamp
from siftd.domain import ContentBlock, Source

ADAPTER_INTERFACE_VERSION = 2
SUPPORT_TIER = "contrib"
SUPPORTS_PEEK = False
NAME = "gemini_web"
DEFAULT_LOCATIONS: list[str] = []
DEDUP_STRATEGY = "file"
HARNESS_SOURCE = "google"
HARNESS_DISPLAY_NAME = "Gemini Web"
API_ORIGIN_DECODER_REASON = "origin:api:decoder:deferred"


def default_locations() -> list[str]:
    """Return the mirror root for the current XDG data directory."""
    DEFAULT_LOCATIONS[:] = web_mirror.default_locations(NAME)
    return DEFAULT_LOCATIONS


def discover(locations=None) -> Iterable[Source]:
    return web_mirror.discover(locations or default_locations())


def can_handle(source: Source) -> bool:
    return web_mirror.can_handle(source, NAME)


def _record_order(record: dict) -> tuple[bool, str]:
    timestamp = _timestamp(record.get("time"))
    return timestamp is None, timestamp or ""


def _records(value: object) -> list[dict]:
    if not isinstance(value, list):
        return []
    records = [cast(dict, record) for record in value if isinstance(record, dict)]
    # Older mirrors and append-unioned Takeout windows need not already be sorted.
    records.sort(key=_record_order)
    return records


def read(source: Source):
    """Yield one Takeout log session followed by each row for ledger accounting."""
    envelope = _object(json.loads(source.as_path.read_text(encoding="utf-8")))
    if envelope.get("origin") != "takeout":
        # API positional decoding is not implemented. Do not mistake its
        # object payload for an empty Takeout log.
        yield {"kind": "unsupported-origin", "origin": envelope.get("origin")}
        return

    records = _records(envelope.get("conversation"))
    times = [stamp for record in records if (stamp := _timestamp(record.get("time")))]
    yield {"kind": "session", "envelope": envelope, "records": records, "times": times}
    for record in records:
        yield {"kind": "activity", "record": record}


class GeminiWebDecoder:
    def __init__(self, source: Source):
        self.source = source

    def decode(self, unit: dict) -> list[Record]:
        kind = unit.get("kind")
        if kind == "unsupported-origin":
            # Keep the unimplemented API decoder visible in the ledger instead
            # of accepting an empty log.
            origin = unit.get("origin")
            if origin == "api":
                reason = API_ORIGIN_DECODER_REASON
            else:
                label = origin if isinstance(origin, str) and origin else "missing"
                reason = f"origin:{label}:unsupported"
            return [Ignored(reason=reason)]
        if kind == "session":
            envelope = _object(unit.get("envelope"))
            identity = envelope.get("id")
            if not isinstance(identity, str) or not identity:
                identity = self.source.as_path.stem
            times = unit.get("times")
            times = times if isinstance(times, list) else []
            stamps = [stamp for stamp in times if isinstance(stamp, str)]
            return [
                Session(
                    external_id=f"{NAME}::{identity}",
                    started_at=min(stamps) if stamps else None,
                    ended_at=max(stamps) if stamps else None,
                )
            ]
        if kind != "activity":
            return [Unknown(reason="unit:kind:unknown")]

        record = _object(unit.get("record"))
        if record.get("thread_id") is None:
            # All unlinked activity rows are stored in one stable synthetic log
            # bucket, so they remain ledger-visible without inventing a chat id.
            return [Ignored(reason="activity:no-thread")]

        at = _timestamp(record.get("time"))
        prompt = record.get("prompt")
        if at is None or not isinstance(prompt, str):
            return [Unknown(reason="activity:record:invalid")]

        decoded: list[Record] = [PromptRec(at=at, content=[ContentBlock("text", {"text": prompt})])]
        response_html = record.get("safeHtmlItem")
        response_text = record.get("response_text")
        response_content: list[ContentBlock] = []
        omissions: list[Ignored] = []
        html_blocks = _response_html_blocks(response_html)
        for html in html_blocks:
            # Keep provider HTML verbatim, while parser-derived text is a
            # separate block so the existing FTS index can find it.
            response_content.append(ContentBlock("html", {"html": html}))
        if response_html is None:
            omissions.append(Ignored(reason="activity:response:html:missing"))
        elif isinstance(response_html, list) and len(html_blocks) != len(response_html):
            omissions.append(Ignored(reason="activity:response:html:block:unsupported"))
        elif not isinstance(response_html, (str, list)):
            omissions.append(Ignored(reason="activity:response:html:unsupported"))
        elif isinstance(response_html, list) and not response_html:
            omissions.append(Ignored(reason="activity:response:html:empty"))

        if isinstance(response_text, str) and response_text:
            response_content.append(ContentBlock("text", {"text": response_text}))
        elif not isinstance(response_text, str):
            omissions.append(Ignored(reason="activity:response:text:missing"))
        if response_content:
            decoded.append(ResponseRec(at=at, content=response_content))
        decoded.extend(omissions)
        return decoded


def _response_html_blocks(value: object) -> list[str]:
    """Read HTML from Takeout's string or array-of-blocks response shape."""
    if isinstance(value, str):
        return [value]
    if not isinstance(value, list):
        return []
    blocks = []
    for item in value:
        if isinstance(item, dict):
            html = cast(dict[str, object], item).get("html")
            if isinstance(html, str):
                blocks.append(html)
    return blocks


def decoder(source: Source) -> GeminiWebDecoder:
    return GeminiWebDecoder(source)
