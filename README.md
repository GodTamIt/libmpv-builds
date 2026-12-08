# libmpv SDK builds

Shared libmpv for Android, iOS, and Flutter desktop. FFmpeg is linked into libmpv from the static LGPL SDK that [ffmpeg-builds](https://github.com/GodTamIt/ffmpeg-builds) releases as `sdk-<version>-r<n>`, built for playback rather than the server's encoders. You don't need to ship a second set of FFmpeg libraries. The SDK's libjxl makes JPEG XL one of the stills it decodes, beside HEIF, AVIF and TIFF; the software render API (`MPV_RENDER_API_TYPE_SW`) turns one into RGBA without a GPU.

## Use a release

Pin a tag such as `0.42.0-r1` rather than downloading `latest`. Check the asset SHA-256 against the release's `SHA256SUMS` or `manifest.toml`, which also records exactly which inputs were built.

| Asset | What to use |
|---|---|
| `libmpv-android.aar` | Android API 23+, with `libmpv.so` for arm64-v8a, armeabi-v7a, x86, and x86_64. All four ELF slices use 16 KiB load alignment. |
| `libmpv-ios.zip` | `Mpv.xcframework` for iOS 15+, with arm64 device and arm64/x86_64 simulator slices. |
| `libmpv-macos.zip` | Universal `Mpv.xcframework` for Apple Silicon and Intel, macOS 11+. |
| `libmpv-windows-{x86_64,arm64}.zip` | DLL and headers, plus the import library. Put the DLL beside the Flutter executable. |
| `libmpv-linux-{x86_64,arm64}.tar.gz` | `lib/` and `include/`, built on Ubuntu 24.04. Keep the `libmpv.so.2` symlink. The host supplies glibc, libstdc++, Fontconfig, ALSA, PulseAudio, and the VA-API/DRM runtime. |

- **Android:** Add the local AAR as a Gradle dependency, or take `jni/<ABI>/libmpv.so` from it for your app's `jniLibs/<ABI>/`. With media_kit, replace its bundled `libmpv.so`, not its Android plugin or `libmediakitandroidhelper.so`. The AAR exports the JNI entry point media_kit uses to give FFmpeg the Java VM. Supply a subtitle font directory on Android if your app needs libass to load fonts outside of media attachments. For a 16 KiB APK, use Android Gradle Plugin 8.5.1 or later and check the other bundled native libraries too.
- **iOS and macOS:** Unzip and embed and sign `Mpv.xcframework`, or point your package's `Mpv` binary target at it. The app loads `Mpv.framework/Mpv`. Remove the original native frameworks when using this one; don't link two implementations of libmpv. The iOS build includes the AVFoundation video output for a host `AVSampleBufferDisplayLayer` (with Dolby Vision and HDR10+ metadata and picture-in-picture), `ao=avfoundation`, and `ao=spatial`, which renders TrueHD Atmos and DTS:X as spatial audio through SpatialAudioBridge; the app links the system's Swift runtime.
- **Linux:** Point `PKG_CONFIG_PATH` at the extracted `lib/pkgconfig` if the plugin builds against this SDK, and arrange for the app loader to find `libmpv.so.2`. A system libmpv is still an option. **Windows:** Keep media_kit's separate ANGLE dependencies if using its OpenGL renderer; this SDK doesn't include them.

## Build locally

Install Python 3.11+, Git, Meson, Ninja, CMake, Make, NASM for x86 targets, pkg-config, and zstd. See [the build workflow](.github/workflows/build.yml) for platform packages. Use the toolchains in `ffmpeg-sdk.toml`'s `[toolchain]`; the build stops if the SDK slice was built for another NDK, API level, Xcode, or deployment target. iOS also needs rustup, for SpatialAudioBridge's core at the SDK's Rust version. Android uses an x86_64 Linux host with `ANDROID_NDK_HOME` set to that NDK. Windows uses MSYS2 UCRT64 (x86_64) or CLANGARM64 (arm64). Linux also needs the VA-API and DRM development packages (`libva-dev`, `libdrm-dev`), since the SDK links them from the system.

```sh
./build.sh linux-x86_64
python3 scripts/smoke.py linux-x86_64
python3 scripts/package.py linux-x86_64 --out out --dist dist
```

The build downloads its slice of the pinned FFmpeg SDK and checks its SHA-256. To try an unreleased SDK, set `FFMPEG_SDK` to an unpacked `ffmpeg-sdk/` directory for the same target (from ffmpeg-builds' `sdk/build.sh`, or a `build-sdk` CI artifact).

Build and smoke-check each slice listed in the table before invoking the `android`, `ios`, or `macos` package group. The two macOS builds run on native machines; copy `out/macos-*/stage` to the packaging machine, preserving symlinks. `JOBS` caps parallel compilation, and `BUILD_ROOT` overrides the per-slice `out/<target>` directory.

To rebuild from a release's corresponding-source archive instead of fetching Git dependencies, extract it and run the same commands from `libmpv-corresponding-source/build`, with `SOURCE_ROOT="$PWD/../upstream"` in the build environment. The archive's `ffmpeg-sdk/` holds the source of the FFmpeg SDK: the ffmpeg-builds scripts at the pinned SDK tag (`sdk/build.sh` rebuilds a slice), and FFmpeg and each library it links at the revision built. Use the workflow's toolchains. Release hashes identify the files tested in CI, not the output of a byte-for-byte reproducible build.

## Patches

mpv, libass and libplacebo are patched per platform: [edde746/mpv-build](https://github.com/edde746/mpv-build)'s series (iOS's AVFoundation and spatial audio outputs, Android's MediaCodec and AudioTrack work, libass's threaded rendering, and more), the main-thread fix iOS hosts need, and backports for mpv 0.42's own builds. The FFmpeg SDK carries mpv-build's FFmpeg patches. [`patches/README.md`](patches/README.md) says how they apply and how to move them with a pin.

## Update and publish

`versions.toml` locks each source to a stable tag and its peeled Git commit. `ffmpeg-sdk.toml` is a copy of the pinned SDK release's `manifest.toml`: each slice's URL and SHA-256, the toolchains it was built with, and its components' sources. The update workflow also offers newer SDK releases: a new revision or FFmpeg patch release is `auto`, another FFmpeg release line `review`. The scheduled update workflow tests one candidate at a time on all targets. Compatible patch bumps marked `auto` can fast-forward `main` from the exact tested base; other release lines and components marked `review` open a PR after testing. Dependabot handles GitHub Actions. Review PR creation needs the repository setting that allows Actions to create pull requests; direct updates need permission to fast-forward `main`.

Each release uses the mpv version and a new `-rN` revision, even when only a dependency changes. Publishing uses artifacts from the same CI run and never replaces a release or moves a tag. If a candidate build fails, its update branch is kept; delete the branch after fixing the problem to retry it.

## License

The original build code is [LGPL-2.1-or-later](LICENSE). The binaries contain third-party code under its own terms: mpv is built with GPL features off, and the FFmpeg SDK is LGPLv3-or-later on Android and Linux because those slices link OpenSSL. Other targets use LGPLv2.1-or-later FFmpeg with the system's TLS backend. The release includes third-party notices and `libmpv-corresponding-source.tar.gz`. If you redistribute the libraries, keep the applicable notices, make the corresponding source available, and allow replacement of the LGPL library as required by its license.
