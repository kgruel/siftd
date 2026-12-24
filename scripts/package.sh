#!/usr/bin/env bash
# DESC: Build the sdist and the wheel of a release, and refuse them without the web page
source "$(dirname "$0")/lib/dev.sh"

usage() {
    cli_usage <<EOF
Usage: ./dev package [DIR]

Build the sdist and, from it, the wheel into DIR (dist/ by default), as a
release has them. Both have the web page in them, exactly as ./dev ui last put
it into src/siftd/serve/page, or this fails. \`uv build\` alone makes them
without a page as well: such a siftd answers its API and says what it lacks.
EOF
}

main() {
    case "${1:-}" in
        --help|-h) usage; exit 0 ;;
        -*) cli_unknown_flag "$1"; exit 1 ;;
    esac
    require_command uv
    cd "$DEV_ROOT"
    local out="${1:-dist}"
    if [ ! -f src/siftd/serve/page/shell.html ]; then
        log_error "There is no page to put in: run ./dev ui first"
        exit 1
    fi
    uv build --quiet --clear --out-dir "$out"
    python3 - "$out" <<'PY'
import sys, tarfile, zipfile
from pathlib import Path

out, page = Path(sys.argv[1]), Path("src/siftd/serve/page")
built = {f"siftd/serve/page/{path.relative_to(page)}": path.read_bytes() for path in page.rglob("*") if path.is_file()}
(sdist,), (wheel,) = out.glob("*.tar.gz"), out.glob("*.whl")
with tarfile.open(sdist) as tar, zipfile.ZipFile(wheel) as archive:
    top = f"{sdist.name.removesuffix('.tar.gz')}/src/"
    packed = {
        sdist: {m.name.removeprefix(top): tar.extractfile(m).read() for m in tar if m.isfile() and m.name.startswith(top)},
        wheel: {name: archive.read(name) for name in archive.namelist()},
    }
for path, files in packed.items():
    page_in = {name: content for name, content in files.items() if name.startswith("siftd/serve/page/")}
    if page_in != built:
        sys.exit(f"{path} does not have the page as it was built")
    print(f"{path}  {path.stat().st_size / 1e6:.2f} MB, {len(files)} files, {len(page_in)} of them the page")
PY
    log_success "Both have the page"
}

main "$@"
