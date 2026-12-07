#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-2.1-or-later
# shellcheck disable=SC2154

build_meson_dependency() {
    local name=$1
    shift
    local build_dir="$BUILD_ROOT/$name" source
    local -a setup=() flags=()

    source=$SRC/$name
    if has_patches "$name"; then
        source=$BUILD_ROOT/$name-src
        patched_source "$name" "$source"
    fi

    if [[ -f $build_dir/meson-private/coredata.dat ]]; then
        setup+=(--wipe)
    fi
    if [[ -z $CROSS_FILE ]]; then
        flags+=("-Dc_args=$(meson_array "${cflags[@]}")"
                "-Dcpp_args=$(meson_array "${cflags[@]}")"
                "-Dc_link_args=$(meson_array "${ldflags[@]}")"
                "-Dcpp_link_args=$(meson_array "${ldflags[@]}")")
    fi

    meson setup "${setup[@]}" "$build_dir" "$source" "${meson_machine[@]}" \
        --prefix="$PREFIX" --libdir=lib --buildtype=release --wrap-mode=nodownload \
        -Ddefault_library=static -Db_staticpic=true "${flags[@]}" "$@"
    meson compile -C "$build_dir" -j "$JOBS"
    meson install -C "$build_dir" --no-rebuild
}

build_freetype() {
    local build_dir="$BUILD_ROOT/freetype"
    local -a setup=() freetype_toolchain=()

    case $PLATFORM in
        macos|ios)
            freetype_toolchain+=("-DCMAKE_OSX_SYSROOT=$SDKROOT" "-DCMAKE_OSX_ARCHITECTURES=$APPLE_ARCH"
                                 "-DCMAKE_OSX_DEPLOYMENT_TARGET=$APPLE_DEPLOYMENT_TARGET")
            if [[ $PLATFORM == ios ]]; then
                freetype_toolchain+=(-DCMAKE_SYSTEM_NAME=iOS)
            fi
            ;;
        android)
            # CMake will not switch to the NDK toolchain in a cache initialized without it.
            setup+=(--fresh)
            freetype_toolchain+=(
                "-DCMAKE_TOOLCHAIN_FILE=$ANDROID_NDK_ROOT/build/cmake/android.toolchain.cmake"
                "-DANDROID_ABI=$ANDROID_ABI" "-DANDROID_PLATFORM=android-$ANDROID_API" -DANDROID_STL=none
            )
            ;;
    esac

    cmake "${setup[@]}" -S "$SRC/freetype" -B "$build_dir" -G Ninja \
        "-DCMAKE_INSTALL_PREFIX:PATH=$PREFIX" -DCMAKE_INSTALL_LIBDIR:PATH=lib \
        -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
        -DCMAKE_POSITION_INDEPENDENT_CODE=ON \
        "-DCMAKE_C_COMPILER=$CC" "-DCMAKE_AR=$AR" "-DCMAKE_RANLIB=$RANLIB" \
        "-DCMAKE_C_FLAGS=${cflags[*]}" "-DCMAKE_EXE_LINKER_FLAGS=${ldflags[*]}" \
        -DFT_DISABLE_HARFBUZZ=ON -DFT_DISABLE_ZLIB=ON -DFT_DISABLE_BZIP2=ON \
        -DFT_DISABLE_PNG=ON -DFT_DISABLE_BROTLI=ON -DFT_DISABLE_HVF=ON "${freetype_toolchain[@]}"
    if ! grep -Fxq "prefix=$PREFIX" "$build_dir/freetype2.pc" ||
        ! grep -Fxq "libdir=\${prefix}/lib" "$build_dir/freetype2.pc"; then
        build_error 'FreeType pkg-config paths do not match the install prefix and libdir'
    fi
    cmake --build "$build_dir" --parallel "$JOBS"
    cmake --install "$build_dir" --prefix "$PREFIX"
}

build_libplacebo() {
    # Dolby Vision metadata everywhere, and its reshaping with the SDK's libdovi
    # where it has one.
    local libdovi=disabled
    [[ ! -e $FFMPEG_SDK/lib/pkgconfig/dovi.pc ]] || libdovi=enabled
    build_meson_dependency libplacebo -Dauto_features=disabled -Dopengl=enabled \
        -Dd3d11=disabled -Dvulkan=disabled -Dshaderc=disabled -Ddovi=enabled -Dlibdovi=$libdovi -Ddemos=false

    # libplacebo's static metadata omits the C++ runtime needed by a C linker.
    local runtime
    case $PLATFORM/$ARCH in
        linux/*) runtime=-lstdc++ ;;
        macos/*|ios/*) runtime=-lc++ ;;
        android/*) runtime='-lc++_static -lc++abi' ;;
        windows/x86_64) runtime=-l:libstdc++.a ;;
        windows/aarch64) runtime='-l:libc++.a -l:libc++abi.a -l:libunwind.a' ;;
        *) build_error "no libplacebo C++ runtime for $PLATFORM/$ARCH" ;;
    esac
    python3 - "$PREFIX/lib/pkgconfig/libplacebo.pc" "$runtime" <<'PY'
from pathlib import Path
import re
import sys

path = Path(sys.argv[1])
text, count = re.subn(r'^Libs:.*$', lambda m: f'{m[0]} {sys.argv[2]}',
                      path.read_text(encoding='utf-8'), flags=re.M)
if count != 1:
    sys.exit(f'Expected one Libs field in {path}')
path.write_text(text, encoding='utf-8')
PY
}

build_dependencies() {
    local -a font_provider=(fontconfig directwrite coretext) ass_args=()
    local enabled_provider=none provider

    # Native pkg-config on Windows separates paths with semicolons.
    local sep=:
    [[ $PLATFORM != windows ]] || sep=';'
    export PKG_CONFIG_PATH="$PREFIX/lib/pkgconfig$sep$FFMPEG_SDK/lib/pkgconfig"
    if [[ $PLATFORM != linux ]]; then
        export PKG_CONFIG_LIBDIR=$PKG_CONFIG_PATH
    fi

    case $PLATFORM in
        linux) enabled_provider=fontconfig ;;
        windows) enabled_provider=directwrite ;;
        macos|ios) enabled_provider=coretext ;;
        # Android apps must supply fonts, e.g. via mpv's --sub-fonts-dir.
        android) ass_args+=(-Drequire-system-font-provider=false) ;;
    esac
    for provider in "${font_provider[@]}"; do
        if [[ $provider == "$enabled_provider" ]]; then
            ass_args+=("-D$provider=enabled")
        else
            ass_args+=("-D$provider=disabled")
        fi
    done

    build_freetype
    build_meson_dependency harfbuzz -Dauto_features=disabled -Dfreetype=disabled \
        -Dwith_libstdcxx=false -Dtests=disabled -Dutilities=disabled \
        -Dsubset=disabled -Draster=disabled -Dvector=disabled -Dgpu=disabled
    build_meson_dependency fribidi -Ddocs=false -Dbin=false -Dtests=false
    build_meson_dependency libass -Dlibunibreak=disabled -Dtest=disabled \
        -Dcompare=disabled -Dprofile=disabled -Dfuzz=disabled -Dcheckasm=disabled \
        "${ass_args[@]}"
    build_libplacebo
}
