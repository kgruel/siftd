"""``siftd auth``: sign in to a remote siftd, see how the sign-in stands, sign out."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
from typing import TextIO

from siftd.surface.credentials import Credential, Issuer, SignInError, current, forget, sign_in
from siftd.surface.render import render_json


def add_parser(subparsers: argparse._SubParsersAction, shared: argparse.ArgumentParser) -> None:
    parser = subparsers.add_parser("auth", help="Sign in to a remote siftd, or check the sign-in", parents=[shared])
    commands = parser.add_subparsers(dest="auth_command", metavar="COMMAND", required=True)
    commands.add_parser("login", help="Sign in through the browser, on this machine or another", parents=[shared])
    commands.add_parser(
        "status", help="Show the sign-in, renewing it if it is time; fails when it has ended", parents=[shared]
    )
    commands.add_parser("logout", help="Forget the sign-in on this machine", parents=[shared])


def _until(credential: Credential) -> str:
    if credential.expires_at is None:
        return "with no end the issuer named"
    return f"until {datetime.fromtimestamp(credential.expires_at).astimezone():%Y-%m-%d %H:%M %Z}"


def run(ns: argparse.Namespace, config_path: Path | None, *, stdout: TextIO, stderr: TextIO) -> int:
    def tell(visit: str, code: str, direct: str | None) -> None:
        stderr.write(f"To sign in, visit {visit}\nand enter the code {code}\n")
        if direct:
            stderr.write(f"or open {direct}\n")
        stderr.write("Waiting...\n")
        stderr.flush()

    as_json = bool(ns.out_json)
    try:
        issuer = Issuer.configured(config_path)
        if ns.auth_command == "logout":
            existed = forget(issuer.url)
            said = f"Signed out of {issuer.url}" if existed else f"Not signed in to {issuer.url}"
            stdout.write((render_json({"issuer": issuer.url, "signed_out": existed}) if as_json else said) + "\n")
            return 0
        credential, problem = (sign_in(issuer, tell), None) if ns.auth_command == "login" else current(issuer)
    except SignInError as exc:
        stderr.write(f"error: {exc}\n")
        return 1
    if problem:
        stderr.write(f"warning: could not renew the sign-in: {problem}\n")
    if as_json:
        out = {"issuer": issuer.url, "expires_at": credential.expires_at, "renewable": bool(credential.refresh_token)}
        stdout.write(render_json({**out, "problem": problem}) + "\n")
    else:
        stdout.write(f"Signed in to {issuer.url} {_until(credential)}\n")
    return 0
