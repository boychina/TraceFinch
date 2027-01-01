#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
cargo build --release --locked
version=$(target/release/tracefinch --version | awk '{print $2}')
host=$(rustc -vV | awk '/^host:/ {print $2}')
name="tracefinch-$version-$host"
mkdir -p dist
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/$name/docs"
cp target/release/tracefinch README.md CHANGELOG.md ui/vendor/LICENSE-* "$stage/$name/"
mkdir -p "$stage/$name/scripts"
cp scripts/upload.py scripts/snapshot.py scripts/workbuddy.py "$stage/$name/scripts/"
cp docs/console.png docs/validation.md docs/workbuddy-v3.md "$stage/$name/docs/"
COPYFILE_DISABLE=1 tar -czf "dist/$name.tar.gz" -C "$stage" "$name"
cd dist
shasum -a 256 "$name.tar.gz" > "$name.sha256"
shasum -a 256 -c "$name.sha256"
