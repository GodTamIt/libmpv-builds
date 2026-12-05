#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-2.1-or-later
#
# Patch series (patches/README.md): patches/<component>/pool/ holds the patches,
# and series.<name> lists which apply, in order: series.common, then the
# platform's group (apple for iOS and macOS), then the platform's own.

# The series files that apply to this platform, in order.
patch_lists() {
    local dir=$REPO/patches/$1 group=$PLATFORM list
    [[ $PLATFORM != macos && $PLATFORM != ios ]] || group=apple
    local -a lists=(common "$group")
    [[ $group == "$PLATFORM" ]] || lists+=("$PLATFORM")
    for list in "${lists[@]}"; do
        [[ ! -e $dir/series.$list ]] || printf '%s\n' "$dir/series.$list"
    done
}

# Whether this platform patches the component at all.
has_patches() {
    local list
    while read -r list; do
        grep -qv '^[[:space:]]*\(#.*\)\?$' "$list" && return 0
    done < <(patch_lists "$1")
    return 1
}

# A copy of the pinned source at DEST with this platform's series applied, so the
# checkout stays pristine.
patched_source() {
    local component=$1 dest=$2 list patch
    rm -rf -- "$dest"
    mkdir -p -- "$dest"
    # Submodules (libplacebo's) come along; the checkout's own history doesn't.
    (cd -- "$SRC/$component" && tar --exclude=./.git -cf - .) | tar -xf - -C "$dest"
    # A repository of its own: inside another one (this checkout, where out/ is),
    # git apply silently skips files outside the current directory, and on
    # Windows GIT_CEILING_DIRECTORIES doesn't keep it from finding this one.
    git -C "$dest" init -q
    while read -r list; do
        while read -r patch; do
            [[ -z $patch || $patch == \#* ]] && continue
            git -C "$dest" apply --whitespace=nowarn "$REPO/patches/$component/pool/$patch" ||
                build_error "patches/$component/pool/$patch doesn't apply (${list##*/})"
        done <"$list"
    done < <(patch_lists "$component")
    # mpv names its version from git when it can; it's the pinned tag's.
    rm -rf -- "$dest/.git"
}
