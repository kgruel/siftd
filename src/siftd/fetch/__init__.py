"""Acquisition registry: import channels write raw conversations to the mirror."""

from siftd.fetch import chatgpt_web, claude_web, gemini_web

REGISTRY = {
    chatgpt_web.NAME: chatgpt_web,
    claude_web.NAME: claude_web,
    gemini_web.NAME: gemini_web,
}
