#!/usr/bin/env bash
# DESC: Fetch Exact, at the revision ui/ is built with, and what it needs to build the web page
source "$(dirname "$0")/lib/dev.sh"

usage() {
    cli_usage <<EOF
Usage: ./dev exact DIR

Put Exact (https://github.com/expo/exact) into DIR, at the revision in
ui/exact.rev, with what it builds a web page with: Bun, Rust and Binaryen, each
at the version that revision names. Then:

    EXACT=DIR ./dev ui

For a machine that has none of it, as CI's are. It needs git, curl, tar, unzip
and a C compiler, and some 4 GB. Rust goes where rustup puts it, Bun into
~/.bun-VERSION, Binaryen into ~/.cache/exact. What is there already stays.
EOF
}

fetch() { curl -fsSL --retry 3 --proto '=https' -o "$2" "$1"; }

main() {
    case "${1:-}" in
        ""|--help|-h) usage; exit $([ -n "${1:-}" ] && echo 0 || echo 1) ;;
        -*) cli_unknown_flag "$1"; exit 1 ;;
    esac
    local ui="$DEV_ROOT/ui" dir rev bun_version bun
    mkdir -p "$1"
    dir="$(cd "$1" && pwd)"
    rev="$(cat "$ui/exact.rev")"
    for tool in git curl tar unzip cc; do require_command "$tool"; done

    log_info "Exact $rev"
    if [ "$(git -C "$dir" rev-parse HEAD 2>/dev/null || true)" != "$rev" ]; then
        git init -q "$dir"
        git -C "$dir" fetch -q --depth 1 https://github.com/expo/exact.git "$rev"
        git -C "$dir" checkout -q --detach FETCH_HEAD
    fi

    bun_version="$(sed -n 's/^ensureBun("\([0-9.]*\)");$/\1/p' "$ui/exact.mjs")"
    bun="$HOME/.bun-$bun_version/bin/bun"
    if [ ! -x "$bun" ]; then
        log_info "Bun $bun_version"
        local system arch scratch
        system="$(uname -s | tr '[:upper:]' '[:lower:]')"
        case "$(uname -m)" in x86_64|amd64) arch=x64 ;; *) arch=aarch64 ;; esac
        scratch="$(mktemp -d)"
        fetch "https://github.com/oven-sh/bun/releases/download/bun-v$bun_version/bun-$system-$arch.zip" "$scratch/bun.zip"
        mkdir -p "$(dirname "$bun")"
        unzip -q -o -j "$scratch/bun.zip" "bun-$system-$arch/bun" -d "$(dirname "$bun")"
        chmod +x "$bun"
        rm -rf "$scratch"
    fi

    export PATH="$(dirname "$bun"):${CARGO_HOME:-$HOME/.cargo}/bin:$PATH"
    if ! command -v rustup >/dev/null; then
        log_info "rustup"
        local installer
        installer="$(mktemp)"
        fetch https://sh.rustup.rs "$installer"
        sh "$installer" -y -q --no-modify-path --profile minimal --default-toolchain none
        rm "$installer"
    fi

    # The versions are Exact's own to say: no list of them here goes out of date.
    local stable nightly binaryen
    stable="$(sed -n 's/^channel = "\(.*\)"$/\1/p' "$dir/rust-toolchain.toml")"
    nightly="$(sed -n "s/^export const WEB_TOOLCHAIN = '\(.*\)';\$/\1/p" "$dir/scripts/app.mjs")"
    binaryen="$(sed -n "s/^export const BINARYEN = '\(version\) \([0-9]*\)';\$/\1_\2/p" "$dir/host/web/stages.mjs")"
    [ -n "$stable" ] && [ -n "$nightly" ] && [ -n "$binaryen" ] || {
        log_error "Exact $rev does not say its versions where this looks for them: Rust '$stable', '$nightly', Binaryen '$binaryen'"
        exit 1
    }
    log_info "Rust $stable and $nightly"
    rustup -q toolchain install "$stable" --profile minimal --target wasm32-unknown-unknown
    rustup -q toolchain install "$nightly" --profile minimal --component rust-src --target wasm32-unknown-unknown

    local optimizer="$HOME/.cache/exact/binaryen/$binaryen"
    if [ ! -x "$optimizer/bin/wasm-opt" ]; then
        log_info "Binaryen $binaryen"
        local name scratch sums
        case "$(uname -s)-$(uname -m)" in
            Linux-x86_64) name=x86_64-linux ;; Linux-*) name=aarch64-linux ;;
            Darwin-x86_64) name=x86_64-macos ;; *) name=arm64-macos ;;
        esac
        name="binaryen-$binaryen-$name.tar.gz"
        scratch="$(mktemp -d)"
        fetch "https://github.com/WebAssembly/binaryen/releases/download/$binaryen/$name" "$scratch/$name"
        fetch "https://github.com/WebAssembly/binaryen/releases/download/$binaryen/$name.sha256" "$scratch/$name.sha256"
        sums="sha256sum"
        command -v sha256sum >/dev/null || sums="shasum -a 256"
        (cd "$scratch" && $sums -c "$name.sha256" >/dev/null)
        mkdir -p "$optimizer"
        tar -xzf "$scratch/$name" --strip-components=1 -C "$optimizer"
        rm -rf "$scratch"
    fi

    log_info "What Exact builds a page with"
    cd "$dir"
    "$bun" install --frozen-lockfile
    EXACT_FEEDBACK=0 "$bun" host/web-js/module.mjs --prebuild
    log_success "Exact is in $dir: EXACT=$dir ./dev ui builds the page"
}

main "$@"
