#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-2.1-or-later

build_error() {
    printf 'build: %s\n' "$*" >&2
    exit 1
}

require_tool() {
    command -v "$1" >/dev/null || build_error "required tool not found: $1"
}

meson_array() {
    local item sep=
    printf '['
    for item in "$@"; do
        item=${item//\\/\\\\}
        item=${item//\'/\\\'}
        printf "%s'%s'" "$sep" "$item"
        sep=', '
    done
    printf ']'
}

write_cross_file() {
    local system=$1 cpu=$2 native=$BUILD_ROOT/native.ini
    CROSS_FILE=$BUILD_ROOT/cross.ini
    # Some dependencies (FriBidi) build generators to run here, which the target's
    # SDKROOT mustn't reach: on Apple hosts, ask for the Mac's SDK by name.
    {
        printf '[binaries]\n'
        if [[ $(uname -s) == Darwin ]]; then
            printf "c = ['xcrun', '--sdk', 'macosx', 'clang']\n"
            printf "cpp = ['xcrun', '--sdk', 'macosx', 'clang++']\n"
        else
            printf "c = 'cc'\ncpp = 'c++'\n"
        fi
    } > "$native"
    meson_machine=(--cross-file "$CROSS_FILE" --native-file "$native")
    {
        printf '[binaries]\n'
        printf 'c = %s\n' "$(meson_array "$CC")"
        printf 'cpp = %s\n' "$(meson_array "$CXX")"
        printf 'ar = %s\n' "$(meson_array "$AR")"
        printf 'strip = %s\n' "$(meson_array "$STRIP")"
        printf "pkg-config = 'pkg-config'\n"
        if [[ $system == darwin ]]; then
            printf 'objc = %s\n' "$(meson_array "$CC")"
            printf 'objcpp = %s\n' "$(meson_array "$CXX")"
        fi
        printf '\n[host_machine]\n'
        printf "system = '%s'\ncpu_family = '%s'\ncpu = '%s'\nendian = 'little'\n" "$system" "$ARCH" "$cpu"
        printf '\n[properties]\nneeds_exe_wrapper = true\n'
        printf 'pkg_config_libdir = %s\n' "$(meson_array "$PREFIX/lib/pkgconfig" "$PREFIX/share/pkgconfig" "$FFMPEG_SDK/lib/pkgconfig")"
        printf '\n[built-in options]\npkg_config_path = []\n'
        local lang
        for lang in c cpp; do
            printf '%s_args = %s\n' "$lang" "$(meson_array "${cflags[@]}")"
            printf '%s_link_args = %s\n' "$lang" "$(meson_array "${ldflags[@]}")"
        done
        if [[ $system == darwin ]]; then
            for lang in objc objcpp; do
                printf '%s_args = %s\n' "$lang" "$(meson_array "${cflags[@]}")"
                printf '%s_link_args = %s\n' "$lang" "$(meson_array "${ldflags[@]}")"
            done
        fi
    } > "$CROSS_FILE"
}

setup_android() {
    local sdk=${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}} line revision='' cpu=$ARCH
    ANDROID_NDK_ROOT=${ANDROID_NDK_ROOT:-${ANDROID_NDK_HOME:-${ANDROID_NDK:-${sdk:+$sdk/ndk/28.2.13676358}}}}
    [[ -n $ANDROID_NDK_ROOT && -f $ANDROID_NDK_ROOT/source.properties ]] ||
        build_error 'set ANDROID_NDK_ROOT to an Android NDK r28 or later (CI: 28.2.13676358)'
    ANDROID_NDK_ROOT=$(cd -- "$ANDROID_NDK_ROOT" && pwd -P)
    while IFS= read -r line; do
        if [[ $line =~ ^Pkg\.Revision[[:space:]]*=[[:space:]]*(([0-9]+)[0-9.]*) ]]; then
            ANDROID_NDK_REVISION=${BASH_REMATCH[1]}
            revision=${BASH_REMATCH[2]}
            break
        fi
    done < "$ANDROID_NDK_ROOT/source.properties"
    [[ -n $revision && $revision -ge 28 ]] || build_error 'Android NDK r28 or later is required'

    ANDROID_ABI=${TARGET#android-}
    ANDROID_API=23
    case $ANDROID_ABI in
        arm64-v8a) ANDROID_TARGET=aarch64-linux-android ;;
        armeabi-v7a) ANDROID_TARGET=armv7a-linux-androideabi; cpu=armv7a ;;
        x86) ANDROID_TARGET=i686-linux-android; cpu=i686 ;;
        x86_64) ANDROID_TARGET=x86_64-linux-android ;;
    esac
    ANDROID_TOOLCHAIN=$ANDROID_NDK_ROOT/toolchains/llvm/prebuilt/linux-x86_64
    ANDROID_SYSROOT=$ANDROID_TOOLCHAIN/sysroot
    local bin=$ANDROID_TOOLCHAIN/bin
    CC=$bin/$ANDROID_TARGET$ANDROID_API-clang
    CXX=$bin/$ANDROID_TARGET$ANDROID_API-clang++
    AR=$bin/llvm-ar
    RANLIB=$bin/llvm-ranlib
    STRIP=$bin/llvm-strip
    ldflags=('-Wl,-z,max-page-size=16384')
    export ANDROID_NDK_ROOT ANDROID_NDK_REVISION ANDROID_ABI ANDROID_API ANDROID_TARGET ANDROID_TOOLCHAIN ANDROID_SYSROOT
    export ANDROID_NDK_HOME=$ANDROID_NDK_ROOT
    write_cross_file android "$cpu"
}

setup_apple() {
    require_tool xcrun
    APPLE_ARCH=$ARCH
    [[ $ARCH != aarch64 ]] || APPLE_ARCH=arm64
    case $TARGET in
        macos-*)
            APPLE_SDK=macosx
            APPLE_DEPLOYMENT_TARGET=11.0
            APPLE_TARGET=$APPLE_ARCH-apple-macos$APPLE_DEPLOYMENT_TARGET
            ;;
        ios-arm64)
            APPLE_SDK=iphoneos
            APPLE_DEPLOYMENT_TARGET=15.0
            APPLE_TARGET=$APPLE_ARCH-apple-ios$APPLE_DEPLOYMENT_TARGET
            ;;
        ios-simulator-*)
            APPLE_SDK=iphonesimulator
            APPLE_DEPLOYMENT_TARGET=15.0
            APPLE_TARGET=$APPLE_ARCH-apple-ios$APPLE_DEPLOYMENT_TARGET-simulator
            ;;
    esac
    APPLE_SYSROOT=$(xcrun --sdk "$APPLE_SDK" --show-sdk-path)
    CC=$(xcrun --sdk "$APPLE_SDK" --find clang)
    CXX=$(xcrun --sdk "$APPLE_SDK" --find clang++)
    AR=$(xcrun --sdk "$APPLE_SDK" --find ar)
    RANLIB=$(xcrun --sdk "$APPLE_SDK" --find ranlib)
    STRIP=$(xcrun --sdk "$APPLE_SDK" --find strip)
    cflags=(-target "$APPLE_TARGET" -isysroot "$APPLE_SYSROOT")
    ldflags=("${cflags[@]}")
    export APPLE_ARCH APPLE_SDK APPLE_SYSROOT APPLE_TARGET APPLE_DEPLOYMENT_TARGET
    export SDKROOT=$APPLE_SYSROOT
    if [[ $PLATFORM == ios ]]; then
        write_cross_file darwin "$ARCH"
    fi
}

setup_windows() {
    local triple
    if [[ $ARCH == aarch64 ]]; then
        CC=${CC:-clang}
        CXX=${CXX:-clang++}
        AR=${AR:-llvm-ar}
        RANLIB=${RANLIB:-llvm-ranlib}
        STRIP=${STRIP:-llvm-strip}
        export RC=${RC:-llvm-windres}
        require_tool "$RC"
    else
        CC=${CC:-gcc}
        CXX=${CXX:-g++}
        AR=${AR:-ar}
        RANLIB=${RANLIB:-ranlib}
        STRIP=${STRIP:-strip}
        # MSYS2's GCC threads with winpthreads, which its runtime and libstdc++
        # would otherwise load as a DLL beside libmpv. Windows' own libraries
        # are import archives, so -static leaves only those dynamic.
        ldflags=(-static-libgcc -static)
    fi
    require_tool "$CC"
    triple=$("$CC" -dumpmachine)
    case $triple in
        "$ARCH"-*-mingw32*|"$ARCH"-*-windows-gnu*) ;;
        *) build_error "$CC targets $triple, not $TARGET" ;;
    esac
    if ! printf '#include <_mingw.h>\n#ifndef _UCRT\n#error UCRT required\n#endif\n' |
        "$CC" -E -x c - >/dev/null; then
        build_error 'use an MSYS2 UCRT64 or CLANGARM64 toolchain'
    fi
}

setup_platform() {
    case $TARGET in
        linux-x86_64|windows-x86_64|macos-x86_64|ios-simulator-x86_64|android-x86_64) ARCH=x86_64 ;;
        linux-arm64|windows-arm64|macos-arm64|ios-arm64|ios-simulator-arm64|android-arm64-v8a) ARCH=aarch64 ;;
        android-armeabi-v7a) ARCH=arm ;;
        android-x86) ARCH=x86 ;;
        *) build_error "unsupported target: $TARGET" ;;
    esac
    PLATFORM=${TARGET%%-*}

    local host_system host_arch
    host_system=$(uname -s)
    host_arch=$(uname -m)
    [[ $host_arch != arm64 ]] || host_arch=aarch64
    case $PLATFORM:$host_system in
        android:Linux)
            [[ $host_arch == x86_64 ]] || build_error "$TARGET requires Linux x86_64"
            ;;
        linux:Linux|macos:Darwin)
            [[ $host_arch == "$ARCH" ]] || build_error "$TARGET requires a native $ARCH runner"
            ;;
        ios:Darwin|windows:MINGW*|windows:MSYS*|windows:UCRT*|windows:CLANG*) ;;
        *) build_error "$TARGET is not supported on $host_system" ;;
    esac

    BUILD_ROOT=${BUILD_ROOT:-$REPO/out/$TARGET}
    mkdir -p -- "$BUILD_ROOT"
    BUILD_ROOT=$(cd -- "$BUILD_ROOT" && pwd -P)
    if [[ $PLATFORM == windows ]]; then
        # Paths embedded in .pc files must also be readable by native pkg-config.
        BUILD_ROOT=$(cygpath -m "$BUILD_ROOT")
    fi
    PREFIX=$BUILD_ROOT/prefix
    STAGE=$BUILD_ROOT/stage
    SRC=$BUILD_ROOT/src
    # FFmpeg's static SDK: the pinned release's slice, or an unpacked one given here.
    if [[ -n ${FFMPEG_SDK:-} ]]; then
        FFMPEG_SDK_GIVEN=1
        FFMPEG_SDK=$(cd -- "$FFMPEG_SDK" && pwd -P)
        if [[ $PLATFORM == windows ]]; then
            FFMPEG_SDK=$(cygpath -m "$FFMPEG_SDK")
        fi
    else
        FFMPEG_SDK_GIVEN=
        FFMPEG_SDK=$BUILD_ROOT/ffmpeg-sdk
    fi
    mkdir -p -- "$PREFIX" "$STAGE" "$SRC"
    JOBS=${JOBS:-$(getconf _NPROCESSORS_ONLN 2>/dev/null || sysctl -n hw.logicalcpu 2>/dev/null || printf '1\n')}
    [[ $JOBS =~ ^[1-9][0-9]*$ ]] || build_error 'JOBS must be a positive integer'

    CROSS_FILE=
    # Consumed by the dependency and mpv build scripts.
    # shellcheck disable=SC2034
    meson_machine=()
    cflags=()
    ldflags=()
    case $PLATFORM in
        android) setup_android ;;
        macos|ios) setup_apple ;;
        windows) setup_windows ;;
        linux)
            CC=${CC:-cc}
            CXX=${CXX:-c++}
            AR=${AR:-ar}
            RANLIB=${RANLIB:-ranlib}
            STRIP=${STRIP:-strip}
            ;;
    esac

    local tool
    for tool in "$CC" "$CXX" "$AR" "$RANLIB" "$STRIP"; do
        require_tool "$tool"
    done
    export REPO TARGET PLATFORM ARCH BUILD_ROOT PREFIX STAGE SRC JOBS CROSS_FILE FFMPEG_SDK
    export CC CXX AR RANLIB STRIP
}

# The SDK's static libraries carry their compiler's expectations, so they're linked
# with the toolchain and deployment target they were built for.
sdk_info() {
    sed -n "s/^$1 = \"\{0,1\}\([^\"]*\)\"\{0,1\}\$/\1/p" "$FFMPEG_SDK/share/ffmpeg-sdk/buildinfo.toml"
}

fetch_ffmpeg_sdk() {
    if [[ -z $FFMPEG_SDK_GIVEN ]]; then
        require_tool zstd
        python3 "$REPO/scripts/versions.py" sdk-fetch "$TARGET" "$FFMPEG_SDK"
    fi
    [[ -f $FFMPEG_SDK/share/ffmpeg-sdk/buildinfo.toml ]] || build_error "$FFMPEG_SDK isn't an FFmpeg SDK"
    [[ $(sdk_info target) == "$TARGET" ]] || build_error "$FFMPEG_SDK is for $(sdk_info target), not $TARGET"
    case $PLATFORM in
        android)
            [[ $(sdk_info android_ndk) == "$ANDROID_NDK_REVISION" && $(sdk_info android_api) == "$ANDROID_API" ]] ||
                build_error "the FFmpeg SDK wants NDK $(sdk_info android_ndk) at API $(sdk_info android_api)"
            ;;
        macos|ios)
            local xcode
            xcode=$(xcodebuild -version | sed -n 's/^Xcode //p')
            [[ $(sdk_info xcode) == "$xcode" && $(sdk_info min_os) == "$APPLE_DEPLOYMENT_TARGET" ]] ||
                build_error "the FFmpeg SDK wants Xcode $(sdk_info xcode) and $PLATFORM $(sdk_info min_os)"
            ;;
    esac
    printf 'FFmpeg SDK: %s, %s\n' "$FFMPEG_SDK" "$(sdk_info license)"
}
