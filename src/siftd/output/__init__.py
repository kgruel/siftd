"""Output formatting: common utilities and format registry."""

from siftd.output.common import (
    fmt_ago,
    fmt_bytes,
    fmt_count,
    fmt_duration,
    fmt_model,
    fmt_path,
    fmt_timestamp,
    fmt_tokens,
    fmt_workspace,
    format_refs_annotation,
    pluralize,
    print_refs_content,
    truncate_text,
)
from siftd.output.table import (
    Col,
    print_table,
    render_string_table,
    render_table,
)
from siftd.output.terminal import term_width

__all__ = [
    "fmt_count",
    "fmt_tokens",
    "fmt_workspace",
    "fmt_ago",
    "fmt_bytes",
    "fmt_duration",
    "fmt_timestamp",
    "fmt_model",
    "fmt_path",
    "truncate_text",
    "term_width",
    "print_table",
    "render_table",
    "render_string_table",
    "Col",
    "format_refs_annotation",
    "pluralize",
    "print_refs_content",
]
