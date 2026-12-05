#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-2.1-or-later
set -eo pipefail

REPO=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)

# shellcheck source=scripts/platform.sh
source "$REPO/scripts/platform.sh"

if [[ $# != 1 ]]; then
    printf 'Usage: %s TARGET\n' "${0##*/}" >&2
    exit 2
fi
TARGET=$1
setup_platform

for tool in python3 git meson ninja pkg-config; do
    require_tool "$tool"
done

if [[ -n ${SOURCE_ROOT:-} ]]; then
    SRC=$(cd -- "$SOURCE_ROOT" && pwd -P)
    if [[ $PLATFORM == windows ]]; then
        SRC=$(cygpath -m "$SRC")
    fi
    [[ $BUILD_ROOT/ != "$SRC/"* ]] || build_error 'BUILD_ROOT must be outside SOURCE_ROOT'
    for tree in mpv libplacebo libass freetype harfbuzz fribidi spatialaudiobridge; do
        [[ -d $SRC/$tree ]] || build_error "missing source tree: $SRC/$tree"
    done
else
    python3 "$REPO/scripts/versions.py" fetch "$SRC"
fi

cd -- "$REPO"
fetch_ffmpeg_sdk

# shellcheck source=scripts/patches.sh
source "$REPO/scripts/patches.sh"

# shellcheck source=scripts/dependencies.sh
source "$REPO/scripts/dependencies.sh"
build_dependencies

# shellcheck source=scripts/mpv.sh
source "$REPO/scripts/mpv.sh"
build_mpv
python3 "$REPO/scripts/versions.py" notices "$SRC" "$FFMPEG_SDK" "$STAGE/share/licenses"
printf 'Staged %s in %s\n' "$TARGET" "$STAGE"
