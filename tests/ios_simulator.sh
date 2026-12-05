#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-2.1-or-later
#
# Links ios_smoke.c against the simulator slice of a packaged libmpv-ios.zip and
# runs it in an iPhone Simulator, with smoke.py's audio and video fixtures.
#
#   tests/ios_simulator.sh dist/libmpv-ios.zip

set -euo pipefail

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
zip=$(cd -- "$(dirname -- "$1")" && pwd -P)/$(basename -- "$1")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

unzip -q "$zip" 'Mpv.xcframework/*' -d "$work"
sim=$(find "$work/Mpv.xcframework" -maxdepth 1 -type d -name 'ios-*-simulator' | head -1)
[[ -n $sim ]] || { echo "no simulator slice in $zip" >&2; exit 1; }

device=$(xcrun simctl list devices available -j | python3 -c '
import json, sys
for runtime, devices in sorted(json.load(sys.stdin)["devices"].items(), reverse=True):
    if "iOS" in runtime:
        for device in devices:
            if device["name"].startswith("iPhone"):
                print(device["udid"])
                sys.exit()
')
[[ -n $device ]] || { echo "no iPhone simulator; install an iOS runtime (xcodebuild -downloadPlatform iOS)" >&2; exit 1; }
xcrun simctl bootstatus "$device" -b >/dev/null

xcrun --sdk iphonesimulator clang -target "$(uname -m)-apple-ios15.0-simulator" \
    -F "$sim" -framework Mpv -Wl,-rpath,"$sim" "$here/ios_smoke.c" -o "$work/ios_smoke"
mkdir "$work/fixtures"
# macOS's bash 3.2 has no mapfile.
fixtures=()
while IFS= read -r fixture; do fixtures+=("$fixture"); done < <(python3 -I -c '
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import smoke
print(*smoke.make_fixtures(Path(sys.argv[2])), sep="\n")
' "$here/../scripts" "$work/fixtures")
xcrun simctl spawn "$device" "$work/ios_smoke" "${fixtures[@]}"
