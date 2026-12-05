#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-2.1-or-later
# shellcheck disable=SC2154

build_meson_dependency() {
    local name=$1
    shift
    local build_dir="$BUILD_ROOT/$name"
    local -a setup=() flags=()

    if [[ -f $build_dir/meson-private/coredata.dat ]]; then
        setup+=(--wipe)
    fi
    if [[ -z $CROSS_FILE ]]; then
        flags+=("-Dc_args=$(meson_array "${cflags[@]}")"
                "-Dcpp_args=$(meson_array "${cflags[@]}")"
                "-Dc_link_args=$(meson_array "${ldflags[@]}")"
                "-Dcpp_link_args=$(meson_array "${ldflags[@]}")")
    fi

    meson setup "${setup[@]}" "$build_dir" "$SRC/$name" "${meson_machine[@]}" \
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
        -DFT_DISABLE_PNG=ON -DFT_DISABLE_BROTLI=ON "${freetype_toolchain[@]}"
    if ! grep -Fxq "prefix=$PREFIX" "$build_dir/freetype2.pc" ||
        ! grep -Fxq "libdir=\${prefix}/lib" "$build_dir/freetype2.pc"; then
        build_error 'FreeType pkg-config paths do not match the install prefix and libdir'
    fi
    cmake --build "$build_dir" --parallel "$JOBS"
    cmake --install "$build_dir" --prefix "$PREFIX"
}

build_libplacebo() {
    build_meson_dependency libplacebo -Dauto_features=disabled -Dopengl=enabled \
        -Dd3d11=disabled -Dvulkan=disabled -Dshaderc=disabled -Dlibdovi=disabled -Ddemos=false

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

build_openssl() (
    local openssl_target ssl_dir=/etc/ssl

    case $PLATFORM/$ARCH in
        linux/x86_64|linux/aarch64) openssl_target=linux-$ARCH ;;
        linux/x86) openssl_target=linux-x86 ;;
        linux/arm) openssl_target=linux-armv4 ;;
        android/aarch64) openssl_target=android-arm64 ;;
        android/arm|android/x86|android/x86_64) openssl_target=android-$ARCH ;;
        *) printf 'No OpenSSL target for %s/%s\n' "$PLATFORM" "$ARCH" >&2; exit 1 ;;
    esac

    if [[ $PLATFORM == android ]]; then
        export PATH="$ANDROID_TOOLCHAIN/bin:$PATH"
        export CPPFLAGS="-D__ANDROID_API__=$ANDROID_API"
        ssl_dir=/system/etc/security
    fi

    mkdir -p "$BUILD_ROOT/openssl"
    cd "$BUILD_ROOT/openssl" || exit
    CFLAGS="${cflags[*]}" LDFLAGS="${ldflags[*]}" \
        perl "$SRC/openssl/Configure" "$openssl_target" \
        --prefix="$PREFIX" --libdir=lib --openssldir="$ssl_dir" \
        no-shared no-module no-tests no-apps
    make -j "$JOBS" build_libs
    make install_dev
)

build_ffmpeg() (
    local target_os pkgconfig_libdir=$PKG_CONFIG_PATH
    local -a ffmpeg_args=()
    local -a required=(CONFIG_HTTPS_PROTOCOL CONFIG_LIBDAV1D_DECODER)

    case $PLATFORM in
        linux)
            target_os=linux
            ffmpeg_args+=(--enable-openssl --enable-version3)
            required+=(CONFIG_OPENSSL)
            if pkg-config --exists 'libva >= 1.1.0' libva-drm; then
                pkgconfig_libdir=${PKG_CONFIG_LIBDIR-$(pkg-config --variable=pc_path pkg-config)}
                ffmpeg_args+=(--enable-vaapi)
                required+=(CONFIG_VAAPI)
            fi
            ;;
        windows)
            target_os=mingw32
            ffmpeg_args+=(--enable-schannel --enable-d3d11va --enable-dxva2)
            required+=(CONFIG_SCHANNEL CONFIG_D3D11VA)
            if [[ $ARCH == aarch64 ]]; then
                ffmpeg_args+=(--toolchain=llvm)
            fi
            ;;
        macos|ios)
            target_os=darwin
            ffmpeg_args+=("--sysroot=$SDKROOT" --enable-securetransport --enable-videotoolbox)
            required+=(CONFIG_SECURETRANSPORT CONFIG_VIDEOTOOLBOX)
            ;;
        android)
            target_os=android
            ffmpeg_args+=(--enable-openssl --enable-version3 --enable-mediacodec --enable-jni)
            ffmpeg_args+=("--nm=$ANDROID_TOOLCHAIN/bin/llvm-nm -g")
            if [[ $ARCH == x86 ]]; then
                # i386 external and inline assembly can leave text relocations in libmpv.so.
                ffmpeg_args+=(--disable-asm)
            fi
            required+=(CONFIG_OPENSSL CONFIG_MEDIACODEC CONFIG_JNI)
            ;;
    esac

    if [[ $PLATFORM == ios || $PLATFORM == android || ${#meson_machine[@]} -gt 0 ]]; then
        ffmpeg_args+=(--enable-cross-compile)
    fi

    mkdir -p "$BUILD_ROOT/ffmpeg"
    cd "$BUILD_ROOT/ffmpeg" || exit
    # Linux VA-API is an intentional system dependency; all other FFmpeg packages are pinned.
    PKG_CONFIG_LIBDIR=$pkgconfig_libdir \
        "$SRC/ffmpeg/configure" --prefix="$PREFIX" --libdir="$PREFIX/lib" \
        --target-os="$target_os" --arch="$ARCH" \
        --cc="$CC" --cxx="$CXX" --ar="$AR" --ranlib="$RANLIB" --strip="$STRIP" \
        "--extra-cflags=${cflags[*]}" "--extra-cxxflags=${cflags[*]}" \
        "--extra-objcflags=${cflags[*]}" \
        "--extra-ldflags=${ldflags[*]}" --pkg-config-flags=--static \
        --enable-static --disable-shared --enable-pic --enable-network --enable-libdav1d \
        --disable-autodetect --disable-programs --disable-avdevice --disable-doc --disable-debug \
        --disable-gpl --disable-nonfree "${ffmpeg_args[@]}"

    local feature
    for feature in "${required[@]}"; do
        if ! grep -Fxq "#define $feature 1" config.h config_components.h; then
            printf 'FFmpeg configure did not enable %s for %s\n' "$feature" "$TARGET" >&2
            exit 1
        fi
    done
    make -j "$JOBS"
    make install
)

build_dependencies() {
    local -a font_provider=(fontconfig directwrite coretext) ass_args=()
    local enabled_provider=none provider

    export PKG_CONFIG_PATH="$PREFIX/lib/pkgconfig"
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
    build_meson_dependency dav1d -Denable_asm=true -Denable_tools=false -Denable_tests=false

    if [[ $PLATFORM == linux || $PLATFORM == android ]]; then
        build_openssl
    fi
    build_ffmpeg
}
