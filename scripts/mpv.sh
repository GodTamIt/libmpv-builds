#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-2.1-or-later

# The pinned mpv with this platform's patches (patches/README.md).
prepare_mpv() {
    patched_source mpv "$1"
}

# ao_spatial's renderer (SpatialAudioBridge), as archives and an mpv-spatial.pc in
# the prefix that mpv's build links into libmpv.
build_spatial() {
    local mpv_src=$1 out=$BUILD_ROOT/spatial rust rust_target swift_target
    case $TARGET in
        ios-arm64) rust_target=aarch64-apple-ios ;;
        ios-simulator-arm64) rust_target=aarch64-apple-ios-sim ;;
        ios-simulator-x86_64) rust_target=x86_64-apple-ios ;;
        *) build_error "no spatial audio for $TARGET" ;;
    esac
    swift_target=$APPLE_ARCH-apple-ios$APPLE_DEPLOYMENT_TARGET
    [[ $APPLE_SDK != iphonesimulator ]] || swift_target+=-simulator
    rust=$(python3 "$REPO/scripts/versions.py" sdk-field toolchain.rust)
    require_tool rustup
    rustup toolchain install "$rust" --profile minimal --no-self-update --target "$rust_target" >/dev/null
    python3 "$REPO/scripts/spatial.py" --source "$SRC/spatialaudiobridge" --output "$out" --mpv "$mpv_src" \
        --target "$swift_target" --sdk "$APPLE_SYSROOT" --rust-target "$rust_target" --rust "$rust" \
        --version "$(python3 "$REPO/scripts/versions.py" version spatialaudiobridge)" \
        --minimum "$APPLE_DEPLOYMENT_TARGET"
    # The cross file names pkg-config's directories, whatever the environment says.
    cp -- "$out/pkgconfig/mpv-spatial.pc" "$PREFIX/lib/pkgconfig/"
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
            # TrueHD Atmos and DTS:X as spatial audio (ao_spatial), in Swift, against
            # the system's Swift runtime.
            build_spatial "$mpv_src"
            options+=(-Daudiounit=enabled -Davfoundation=enabled -Dvo-avfoundation=enabled -Dios-gl=enabled
                      -Dspatial-audio=enabled)
            mpv_ldflags+=(-framework AVFoundation -framework CoreVideo -framework OpenGLES
                          "-L$(dirname -- "$(dirname -- "$(xcrun --sdk "$APPLE_SDK" --find swiftc)")")/lib/swift/$APPLE_SDK"
                          -L/usr/lib/swift)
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
