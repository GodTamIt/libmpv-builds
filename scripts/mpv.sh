#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-2.1-or-later

copy_mpv_source() {
    local dest=$1
    rm -rf -- "$dest"
    if [[ -e $SRC/mpv/.git ]]; then
        mkdir -p -- "$dest"
        git -C "$SRC/mpv" archive HEAD | tar -xf - -C "$dest"
    else
        cp -R -- "$SRC/mpv" "$dest"
    fi
}

# The pinned mpv with this platform's patches (patches/mpv/<platform>).
prepare_mpv() {
    local dest=$1 patch
    copy_mpv_source "$dest"
    # A repository of its own: inside another one (this checkout, where out/ is),
    # git apply silently skips files outside the current directory, and on
    # Windows GIT_CEILING_DIRECTORIES doesn't keep it from finding this one.
    git -C "$dest" init -q
    for patch in "$REPO/patches/mpv/$PLATFORM"/*.patch; do
        [[ -e $patch ]] || continue
        git -C "$dest" apply --whitespace=error "$patch"
    done
    # mpv names its version from git when it can; it's the pinned tag's.
    rm -rf -- "$dest/.git"
}

prepare_android_mpv() {
    local dest=$1
    chmod u+w "$dest" "$dest/meson.build"
    cp -- "$REPO/scripts/android-jvm.c" "$dest/android-jvm.c"

    # Keep the pinned tree pristine and fail if a future pin moves either hook.
    python3 - "$dest/meson.build" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
for old, new in [
    ("if features['android']\n    dependencies += cc.find_library('android')",
     "if features['android']\n    sources += files('android-jvm.c')\n"
     "    dependencies += cc.find_library('android')"),
    ("version: client_api_version, install: get_option('libmpv'),",
     "install: get_option('libmpv'),"),
]:
    if text.count(old) != 1:
        sys.exit(f"Android Meson hook does not match the pinned mpv source: {old}")
    text = text.replace(old, new)
path.write_text(text, encoding="utf-8")
PY
}

ffmpeg_has() {
    grep -Fxq "#define CONFIG_$1 1" "$FFMPEG_SDK/share/ffmpeg-sdk/config.h"
}

# The toolchain arrays are initialized by setup_platform.
# shellcheck disable=SC2154
build_mpv() (
    local mpv_src=$BUILD_ROOT/mpv-src build_dir=$BUILD_ROOT/mpv-build prefer_static=true
    local export_list=$BUILD_ROOT/mpv-exports.txt
    local -a options=()
    local -a mpv_ldflags=("${ldflags[@]}")

    prepare_mpv "$mpv_src"
    case $PLATFORM in
        linux)
            # The prefix has only archives. Use shared lookup for host libraries.
            prefer_static=false
            options+=("-Dpkg_config_path=$PREFIX/lib/pkgconfig,$FFMPEG_SDK/lib/pkgconfig" -Dalsa=enabled -Dpulse=enabled)
            if ffmpeg_has VAAPI &&
                pkg-config --exists 'libva >= 1.1.0' 'libva-drm >= 1.1.0' \
                    'libdrm >= 2.4.114' 'libdisplay-info >= 0.1.1'; then
                options+=(-Dvaapi=enabled -Dvaapi-drm=enabled -Ddrm=enabled)
            fi
            ;;
        windows)
            unset PKG_CONFIG_LIBDIR
            options+=(-Dwasapi=enabled -Dwin32-threads=enabled -Dd3d-hwaccel=enabled)
            if pkg-config --exists shaderc spirv-cross-c-shared; then
                options+=(-Dshaderc=enabled -Dspirv-cross=enabled -Dd3d11=enabled)
            else
                printf 'build: shaderc or SPIRV-Cross not found; building without D3D11 rendering\n' >&2
            fi
            ;;
        macos)
            # The CGL VideoToolbox mapper requires Cocoa, which since mpv 0.42 is
            # built with its Swift half (the clipboard and app bridge include the
            # header Swift generates), against the system's Swift runtime.
            options+=(-Dcoreaudio=enabled -Dcocoa=enabled -Dswift-build=enabled -Dgl-cocoa=enabled
                      -Dvideotoolbox-gl=enabled)
            mpv_ldflags+=(-framework CoreVideo -framework IOSurface)
            ;;
        ios)
            # mpv's Darwin ObjC setup consults these before adding its SDK link flags.
            export MACOS_SDK=$APPLE_SYSROOT
            MACOS_SDK_VERSION=$(xcrun --sdk "$APPLE_SDK" --show-sdk-version)
            export MACOS_SDK_VERSION
            options+=(-Daudiounit=enabled -Davfoundation=enabled -Dvo-avfoundation=enabled -Dios-gl=enabled)
            mpv_ldflags+=(-framework AVFoundation -framework CoreVideo -framework OpenGLES)
            ;;
        android)
            prepare_android_mpv "$mpv_src"
            options+=(-Degl-android=enabled -Daudiotrack=enabled -Daaudio=enabled -Dandroid-media-ndk=enabled)
            ;;
    esac

    # Nvidia's decoder, where the SDK has it: mpv loads the driver at run time.
    if ffmpeg_has NVDEC; then
        options+=(-Dcuda-hwaccel=enabled -Dcuda-interop=enabled)
    fi

    case $PLATFORM in
        linux|android) mpv_ldflags+=('-Wl,--exclude-libs,ALL') ;;
        macos|ios)
            printf '%s\n' '_mpv_*' > "$export_list"
            mpv_ldflags+=(-Xlinker -exported_symbols_list -Xlinker "$export_list"
                          '-Wl,-headerpad_max_install_names')
            ;;
    esac

    if [[ -z $CROSS_FILE ]]; then
        options+=("-Dc_args=$(meson_array "${cflags[@]}")"
                  "-Dcpp_args=$(meson_array "${cflags[@]}")"
                  "-Dc_link_args=$(meson_array "${mpv_ldflags[@]}")"
                  "-Dcpp_link_args=$(meson_array "${mpv_ldflags[@]}")")
        if [[ $PLATFORM == macos ]]; then
            options+=("-Dobjc_args=$(meson_array "${cflags[@]}")"
                      "-Dobjc_link_args=$(meson_array "${mpv_ldflags[@]}")")
        fi
    elif [[ $PLATFORM == ios || $PLATFORM == android ]]; then
        options+=("-Dc_link_args=$(meson_array "${mpv_ldflags[@]}")")
        if [[ $PLATFORM == ios ]]; then
            options+=("-Dobjc_link_args=$(meson_array "${mpv_ldflags[@]}")")
        fi
    fi

    rm -rf -- "$build_dir"
    meson setup "$build_dir" "$mpv_src" "${meson_machine[@]}" \
        --prefix="$STAGE" --libdir=lib --bindir=bin --includedir=include \
        --buildtype=release --wrap-mode=nofallback \
        -Ddefault_library=shared -Dprefer_static="$prefer_static" -Db_lundef=true -Dpkgconfig.relocatable=true \
        -Dlibmpv=true -Dcplayer=false -Dgpl=false -Dbuild-date=false \
        -Dauto_features=disabled -Dlua=disabled -Dgl=enabled -Dplain-gl=enabled \
        "${options[@]}"
    meson compile -C "$build_dir" -j "$JOBS"
    # Static dependencies bring their debug info along: unstripped, an
    # Android libmpv.so is nearly four times its size. Apple keeps debug info out of the
    # linked dylib already, and strip would take its exports' local symbols.
    local -a install_args=()
    [[ $PLATFORM == macos || $PLATFORM == ios ]] || install_args+=(--strip)
    meson install -C "$build_dir" --no-rebuild "${install_args[@]}"
)
