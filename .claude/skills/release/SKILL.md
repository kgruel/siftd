---
name: release
description: Cut and publish a siftd release or release candidate (prices, changelog, version, tag, CI and PyPI, local reinstall, the homelab). Use when the user says to release, ship or tag siftd, cut a version, or asks "let's release 0.x.0".
---

# siftd release

`CHANGELOG.md` has a filled `[Unreleased]` section, written as the work landed, and `./dev check --all` is green on
`main`. Where the section is empty, ask what belongs in the release; do not invent it.

A **tag is public and permanent.** Pushing `v*` publishes to PyPI, and on GitLab builds the image. Ask the user before
each push of a tag, unless they said so for that very version.

## A release candidate: `X.Y.Zrc1`

For a release that changes what is on people's disks. Only whoever asks for it gets it: pip, uv and `siftd upgrade`
pass a candidate over, the Homebrew formula stays as it is, and the image is `:vX.Y.Zrc1` alone, without `:latest` and
without a deploy to `dev`. Steps 1, 3, 4 and 6 to 9 as below, with the changelog left at `[Unreleased]`.

## Steps

1. **Prices:** run `./dev pricing-sync` and show the user its summary: added, changed (old -> new), and where a pin
   disagrees. A changed price changes what past conversations cost, in the next index of everybody. Pin what was checked
   by hand (`pinned = true`). Commit the file by itself, with its changelog line. This is no CI step: a tag publishes
   what a person has looked at.
2. **Changelog:** `## [Unreleased]` becomes `## [X.Y.Z] - DATE`. At the foot, `[Unreleased]:` compares
   `vX.Y.Z...HEAD`, and a line for `[X.Y.Z]:` goes above that of the version before.
3. **Version:** `version` under `[project]` in `pyproject.toml` and `__version__` in `src/siftd/__init__.py`, which a test
   holds equal, then `uv lock`.
4. **Check:** `./dev check --all`, `./dev perf` and `./dev review`, on the commit that is to be tagged. Green on another
   commit, or before a merge, does not count.
5. **An upgrade:** where `FOLD_VERSION`, `INDEX_SCHEMA_VERSION` or anything in the vault's form changed, install the
   release before this one into a folder of its own, let it make its files from made-up logs, and upgrade that.
6. **Commit and push `main`:** `chore(release): X.Y.Z`, with a sentence on what it is. CI and the publishing are on
   GitHub (the remote with `github.com/kgruel/siftd`); the GitLab remote does not mirror it, so push to both, GitHub
   first. A push of any other branch runs no CI: open a pull request to `main` for that.
7. **Wait for CI on the pushed commit:** `gh run watch ID --exit-status`. It has other Pythons, macOS, the package with
   its page, and the formula. A tag on a red commit is burned.
8. **Tag:** `git tag -a vX.Y.Z -m "vX.Y.Z - TAGLINE"`, and push it to GitHub, then to GitLab.
9. **Watch `publish.yml`:** its own CI, `publish`, `update-homebrew` (passed over for a candidate). Then see that
   `https://pypi.org/pypi/siftd/X.Y.Z/json` answers.

## After it

- `uv tool install --force 'siftd[embed-local]==X.Y.Z'` on this machine, `siftd --version`, `siftd doctor`.
- **The homelab:** the GitLab tag of a release builds `:latest` and has `dev` run it at once. Where the release needs
  something new in `config.toml`, that has to be there before the tag; the config, the compose file and the backup hook
  are in the `gruel.network` repository (`hosts/dev/siftd`, `hosts/dev/docker-compose.yml`).

## When something goes wrong

- A failed job: find out why. Run a job again only when the network or the runner was at fault.
- Never force a push, nor move a tag whose version PyPI has. A broken release is mended by the next patch version.
- Where `publish` never ran and PyPI lacks the version: with the user's yes, mend `main`, delete the tag on both
  remotes, and tag the mended commit.
