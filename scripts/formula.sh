#!/usr/bin/env bash
# DESC: Write the Homebrew formula of an sdist, with all it needs at the versions of today
source "$(dirname "$0")/lib/dev.sh"

usage() {
    cli_usage <<EOF
Usage: ./dev formula SDIST URL

Print the Homebrew formula of SDIST, which Homebrew fetches from URL. What siftd
needs is in it by version and hash, resolved now: each installs as wheels, for
numpy alone takes many minutes to compile.
EOF
}

main() {
    case "${1:-}" in
        --help|-h) usage; exit 0 ;;
        -*) cli_unknown_flag "$1"; exit 1 ;;
    esac
    [ $# -eq 2 ] || { usage >&2; exit 1; }
    require_command uv
    local sdist sha locked
    sdist="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
    sha="$(python3 -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$sdist")"
    locked="$(echo "siftd @ file://$sdist" | uv pip compile --quiet --no-header --no-annotate --no-emit-package siftd \
        --universal --python-version 3.12 --only-binary :all: --no-binary siftd --generate-hashes -)"
    cat <<EOF
class Siftd < Formula
  include Language::Python::Virtualenv

  desc "Personal LLM usage analytics for CLI coding tools"
  homepage "https://github.com/kgruel/siftd"
  url "$2"
  sha256 "$sha"
  license "MIT"

  # Homebrew writes the ids of a keg's libraries anew, and the compiled ones in the wheels are to keep theirs.
  preserve_rpath

  depends_on "python@3.12"

  def locked
    <<~'LOCKED'
$(sed 's/^/      /' <<<"$locked")
    LOCKED
  end

  def install
    venv = virtualenv_create(libexec, "python3.12")
    (buildpath/"locked.txt").write locked
    system "python3.12", "-m", "pip", "--python=#{libexec}/bin/python", "install",
           "--no-deps", "--require-hashes", "--only-binary=:all:", "-r", "locked.txt"
    venv.pip_install_and_link buildpath
  end

  # brew services start siftd: the web page, from login on.
  service do
    run [opt_bin/"siftd", "serve"]
    keep_alive true
    environment_variables PATH: std_service_path_env
    log_path var/"log/siftd.log"
    error_log_path var/"log/siftd.log"
  end

  test do
    assert_match "usage", shell_output("#{bin}/siftd --help")
    # Each has a compiled library in it.
    system libexec/"bin/python", "-c", "import cryptography.hazmat.bindings._rust, numpy, pydantic_core, siftd.serve.app"
  end
end
EOF
}

main "$@"
