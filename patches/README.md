# Patches

Each component's patches live in `patches/<component>/pool/`, and series files
say which apply where, in order: `series.common` on every platform, then the
platform's group (`series.apple` for iOS and macOS), then the platform's own
(`series.ios`, `series.macos`, `series.android`, `series.linux`,
`series.windows`). `scripts/patches.sh` applies them to a copy of the pinned
source; a patch that doesn't apply fails the build. FFmpeg's are in the SDK
(ffmpeg-builds' `sdk/patches/`).

Most come from [edde746/mpv-build](https://github.com/edde746/mpv-build) (at
`9de3e20`), which keeps the same layout: mpv's were written for mpv 0.41.0 and
rebased onto the pinned release, libass's and libplacebo's apply as they were. A
patch that needed more than its context moved says so at the end of its message
("Ported to mpv …"). The rest are ours, each saying where it came from:
`9001-apple-main-thread-waiting-in-libmpv-runs-vo-work` (iOS), and backports of
mpv's own fixes for 0.42 builds (macOS's view without Vulkan, Windows' D3D11
helpers).

Moving a pin: rebase rather than edit hunks. Apply the series on the old
release as one commit each, `git rebase --onto` the new one, resolve each
conflict by what the patch is for, and drop what upstream has taken.
mpv-build's `scripts/test_*.sh` harnesses take a patched tree; run the ones for
what moved.
