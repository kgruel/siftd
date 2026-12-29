"""HTTP server for siftd (JSON API + Sieve ``ui/`` + OIDC/static-token auth)."""

from __future__ import annotations

from siftd.serve.app import create_app

__all__ = ["create_app"]
