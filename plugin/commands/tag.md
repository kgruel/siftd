---
name: "siftd:tag"
description: "Tag the current session or a conversation for later retrieval"
argument-hint: "<tag> [tag...] or <conversation-id> <tag> [tag...]"
---

# /siftd:tag

!`if command -v siftd >/dev/null 2>&1; then siftd tag --current $ARGUMENTS 2>&1; else echo "✗ siftd not found in PATH — install with: uv tool install siftd"; fi`
