"""Acquisition registry: import channels write raw conversations to the mirror."""

from siftd.fetch import chatgpt_web

REGISTRY = {chatgpt_web.NAME: chatgpt_web}
