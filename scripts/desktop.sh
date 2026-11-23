#!/usr/bin/env bash
# make desktop:          build the desktop app for this computer's kind, sign its update,
#                        and publish both where the server offers them
#                        (DATA_DIR/apps/<kind>/, DATA_DIR as the server reads it; never
#                        in the repository). Installed apps take it by themselves.
# make desktop-windows:  the same for Windows, cross-built here (macOS or Linux) with the
#                        GNU target: rustup target add x86_64-pc-windows-gnu, and
#                        mingw-w64 (brew install mingw-w64). The installer is
#                        desktop/setup (one program that carries the app).
# make desktop-linux:    on a Linux machine: an AppImage and a .deb.
#
# Each build gets the next version (0.2.<n>, the count kept in DATA_DIR/apps/build-number),
# so every installed app sees it as newer. Updates are signed with a key made here once
# and kept in DATA_DIR/keys/ (owner-only file permissions; never in the repository, never
# served, never printed). Its public half is built into every app; an app takes only
# updates signed with it. Lose the key and the next build makes a new one: every
# installed app then needs one more install by hand.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
root="$PWD"
want="${1:-here}"
if [ "$want" = "here" ]; then
  case "$(uname -s)" in
    Darwin) want=mac ;;
    Linux) want=linux ;;
    *) echo "On Windows: cd desktop && npx tauri build --bundles nsis" >&2; exit 2 ;;
  esac
fi

# A build needs a few GB while it runs; afterwards only the installer and the signed
# update are kept (the intermediates go), so the tree stays small.
need_gb=4
free_kb=$(df -Pk . | awk 'NR==2 {print $4}')
if [ "$free_kb" -lt $((need_gb * 1024 * 1024)) ]; then
  echo "Not enough free disk space to build the app: $((free_kb / 1024 / 1024)) GB free, $need_gb GB needed." >&2
  exit 1
fi

data_dir="$(uv run python -c 'from backend.config import settings; print(settings.data_dir)')"
apps="$data_dir/apps"
keys="$data_dir/keys"
mkdir -p "$apps/$want"
(umask 077 && mkdir -p "$keys")
chmod 700 "$keys"

cd desktop
[ -d node_modules ] || npm install --no-audit --no-fund

# the signing key: made once on this machine, never shown
if [ ! -s "$keys/updater.key" ]; then
  (umask 077 && npx tauri signer generate --ci -p "" -w "$keys/updater.key" >/dev/null)
fi
chmod 600 "$keys/updater.key" "$keys/updater.key.pub"
export SECOND_SELF_UPDATE_PUBKEY="$(cat "$keys/updater.key.pub")"
TAURI_SIGNING_PRIVATE_KEY="$(cat "$keys/updater.key")"
export TAURI_SIGNING_PRIVATE_KEY
export TAURI_SIGNING_PRIVATE_KEY_PASSWORD=""

# the next version
n=$(( $(cat "$apps/build-number" 2>/dev/null || echo 0) + 1 ))
version="0.2.$n"
updater="\"plugins\":{\"updater\":{\"pubkey\":\"$SECOND_SELF_UPDATE_PUBKEY\"}}"
config="{\"version\":\"$version\",$updater,\"bundle\":{\"createUpdaterArtifacts\":true}}"

sign() {  # a file the bundler did not sign itself
  npx tauri signer sign -p "" "$1" >/dev/null  # the key from TAURI_SIGNING_PRIVATE_KEY
}

case "$want" in
  mac)
    # CI=true: the disk image is made without scripting Finder (no prompt, no window)
    CI=true npx tauri build --bundles app,dmg --config "$config"
    out="src-tauri/target/release/bundle"
    installer="$(ls -t "$out"/dmg/*.dmg | head -1)"
    update="$out/macos/second-self.app.tar.gz" ;;
  windows)
    # The app itself, then the installer that carries it (desktop/setup: one program,
    # no administrator; the bundler's own installer compiler crashes on some Macs). The
    # installer is also the update: the app's updater runs it quietly.
    npx tauri build --target x86_64-pc-windows-gnu --no-bundle --config "{\"version\":\"$version\",$updater}"
    app_dir="$PWD/src-tauri/target/x86_64-pc-windows-gnu/release"
    (cd setup && SECOND_SELF_APP_DIR="$app_dir" SECOND_SELF_VERSION="$version" \
      cargo build --release --target x86_64-pc-windows-gnu)
    installer="setup/target/x86_64-pc-windows-gnu/release/second-self-setup.exe"
    sign "$installer"
    update="$installer" ;;
  linux)
    npx tauri build --bundles appimage,deb --config "$config"
    installer="$(ls -t src-tauri/target/release/bundle/appimage/*.AppImage | head -1)"
    update="$installer" ;;
  *) echo "usage: scripts/desktop.sh [mac|windows|linux]" >&2; exit 2 ;;
esac

# publish: the old files go, the new ones and their version come in (the version last,
# so the server never offers a version whose files are not there yet)
dest="$apps/$want"
find "$dest" -maxdepth 1 -type f ! -name version -delete
cp "$installer" "$dest/"
[ "$update" = "$installer" ] || cp "$update" "$dest/"
cp "$update.sig" "$dest/$(basename "$update").sig"
echo "$n" > "$apps/build-number"
echo "$version" > "$dest/version"
echo "published $version: $dest/$(basename "$installer") ($(du -h "$installer" | cut -f1)), update signed"

# the intermediates go: only what was published, and the Mac bundle itself, stay
case "$want" in
  mac|linux)
    for d in deps build incremental .fingerprint examples; do rm -rf "src-tauri/target/release/$d"; done ;;
  windows)
    rm -rf src-tauri/target/x86_64-pc-windows-gnu setup/target
    for d in deps build incremental .fingerprint examples; do rm -rf "src-tauri/target/release/$d"; done ;;
esac
echo "build folder now $(du -sh src-tauri/target 2>/dev/null | cut -f1)"
