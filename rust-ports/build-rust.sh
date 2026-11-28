#!/usr/bin/env bash
# Build native low-RAM Rust crates (`egress-proxy-rs` and `qwenpaw-native-rs`).
# Zero external crates required — builds offline in seconds.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

TOOLCHAIN_FLAG=()
if [[ "$(uname -s)" =~ MINGW|MSYS|CYGWIN ]]; then
  if rustup toolchain list 2>/dev/null | grep -q 'windows-gnu'; then
    TOOLCHAIN_FLAG=(+stable-x86_64-pc-windows-gnu)
  fi
fi

echo "Building egress-proxy-rs (release)..."
cargo "${TOOLCHAIN_FLAG[@]}" build --release --manifest-path "$ROOT/egress-proxy-rs/Cargo.toml"

echo "Building qwenpaw-native (release cdylib)..."
cargo "${TOOLCHAIN_FLAG[@]}" build --release --manifest-path "$ROOT/qwenpaw-native-rs/Cargo.toml"

echo "Done. Release artifacts:"
ls -lh "$ROOT/egress-proxy-rs/target/release/"*egress-proxy-rs* "$ROOT/qwenpaw-native-rs/target/release/"*qwenpaw_native* 2>/dev/null || true
