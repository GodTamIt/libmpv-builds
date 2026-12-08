# SPDX-License-Identifier: LGPL-2.1-or-later
"""Smoke-check a staged libmpv build without installing it."""

import argparse
import base64
import ctypes as C
import faulthandler
import locale
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

TARGETS = {
    *(f"{system}-{arch}" for system in ("linux", "windows", "macos")
      for arch in ("x86_64", "arm64")),
    "android-arm64-v8a", "android-armeabi-v7a", "android-x86", "android-x86_64",
    "ios-arm64", "ios-simulator-arm64", "ios-simulator-x86_64",
}
API_MAJOR = 2
EXPORTS = {"mpv_create", "mpv_render_context_create"}
ELF_ARCH = {
    "x86_64": ("ELF64", "Advanced Micro Devices X86-64"),
    "x86": ("ELF32", "Intel 80386"),
    "arm64": ("ELF64", "AArch64"),
    "arm64-v8a": ("ELF64", "AArch64"),
    "armeabi-v7a": ("ELF32", "ARM"),
}
ANDROID_SYSTEM_LIBS = {
    "libaaudio.so", "libandroid.so", "libc.so", "libdl.so", "libEGL.so",
    "libGLESv1_CM.so", "libGLESv2.so", "libGLESv3.so", "libjnigraphics.so",
    "liblog.so", "libm.so", "libmediandk.so", "libnativewindow.so",
    "libOpenSLES.so", "libvulkan.so", "libz.so",
}
BUNDLED_LIBRARY = re.compile(
    r"(?:lib)?(?:avcodec|avfilter|avformat|avutil|swresample|swscale|dav1d|placebo|"
    r"ass|freetype|harfbuzz|fribidi|ssl|crypto)(?=[.-])",
    re.IGNORECASE,
)
PE_MACHINE = {"x86_64": 0x8664, "arm64": 0xAA64}
# Deployment targets are set by setup_apple in scripts/platform.sh.
APPLE_PLATFORM = {
    "macos": ("MACOS", "11.0"),
    "ios": ("IOS", "15.0"),
    "ios-simulator": ("IOSSIMULATOR", "15.0"),
}

MPV_FORMAT_INT64 = 4
MPV_EVENT_SHUTDOWN = 1
MPV_EVENT_END_FILE = 7
MPV_EVENT_FILE_LOADED = 8
MPV_EVENT_PLAYBACK_RESTART = 21
MPV_EVENT_QUEUE_OVERFLOW = 24
MPV_END_FILE_REASON_EOF = 0
MPV_RENDER_PARAM_API_TYPE = 1


class SmokeError(Exception):
    pass


class MpvEvent(C.Structure):
    _fields_ = [("event_id", C.c_int), ("error", C.c_int),
                ("reply_userdata", C.c_uint64), ("data", C.c_void_p)]


class MpvEndFile(C.Structure):
    _fields_ = [("reason", C.c_int), ("error", C.c_int)]


class MpvRenderParam(C.Structure):
    _fields_ = [("type", C.c_int), ("data", C.c_void_p)]


def staged_library(stage, system):
    for header in ("client.h", "render.h"):
        path = stage / "include" / "mpv" / header
        if not path.is_file():
            raise SmokeError(f"missing staged header: {path}")

    if system == "windows":
        patterns = tuple(f"{directory}{name}.dll" for directory in ("bin/", "lib/", "")
                         for name in (f"libmpv-{API_MAJOR}", f"mpv-{API_MAJOR}", "libmpv", "mpv"))
    elif system in ("macos", "ios", "ios-simulator"):
        patterns = ("lib/libmpv.*.dylib", "lib/libmpv.dylib")
    elif system == "android":
        patterns = ("lib/libmpv.so",)
    else:
        patterns = ("lib/libmpv.so.*", "lib/libmpv.so")

    libraries = {}
    for pattern in patterns:
        for path in sorted(stage.glob(pattern)):
            if not path.is_file():
                raise SmokeError(f"missing library or broken symlink: {path}")
            resolved = path.resolve()
            if not resolved.is_relative_to(stage):
                raise SmokeError(f"staged library points outside stage: {path}")
            libraries.setdefault(resolved, path)
    if len(libraries) != 1:
        found = ", ".join(str(path) for path in libraries.values()) or "none"
        raise SmokeError(f"expected one libmpv in {stage} ({', '.join(patterns)}); found {found}")
    path = next(iter(libraries.values()))
    if system == "android" and (path.is_symlink() or any(path.parent.glob("libmpv.so.*"))):
        raise SmokeError(f"expected an unversioned Android library: {path}")
    return path


def run_tool(tool, *args):
    command = [tool, *map(str, args)]
    try:
        result = subprocess.run(command, check=False, capture_output=True, encoding="utf-8",
                                errors="replace", env={**os.environ, "LC_ALL": "C"}, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SmokeError(f"{Path(tool).name}: {exc}") from exc
    if result.returncode:
        output = result.stderr.strip() or result.stdout.strip()
        raise SmokeError(f"{Path(tool).name} exited {result.returncode}: {output}")
    return result.stdout


def require_exports(exported, required=EXPORTS):
    missing = required - exported
    if missing:
        raise SmokeError(f"missing exports: {', '.join(sorted(missing))}")


def check_dependencies(dependencies, unexpected):
    if unexpected:
        raise SmokeError(f"unexpected dynamic dependencies: {', '.join(sorted(unexpected))}")
    print(f"  Dynamic dependencies: {', '.join(sorted(dependencies)) or 'none'}")


def check_elf(path, system, arch):
    tool = shutil.which("readelf") or shutil.which("llvm-readelf")
    if not tool:
        raise SmokeError("ELF inspection requires readelf or llvm-readelf on PATH")
    output = run_tool(tool, "-hW", "-lW", "-dW", "--dyn-syms", "-A", path)
    elf_class, machine = ELF_ARCH[arch]
    if (not re.search(rf"^\s*Class:\s*{elf_class}\s*$", output, re.MULTILINE)
            or not re.search(rf"^\s*Machine:\s*{re.escape(machine)}\s*$", output, re.MULTILINE)
            or not re.search(r"^\s*Data:.*little endian", output, re.MULTILINE)
            or not re.search(r"^\s*Type:\s*DYN\b", output, re.MULTILINE)
            or re.search(r"^\s*INTERP\s", output, re.MULTILINE)):
        raise SmokeError(f"expected a little-endian {elf_class} {machine} shared object")
    if arch == "armeabi-v7a" and (
        not re.search(r"(?:Tag_CPU_arch:\s*v7|Description:\s*ARM v7)\s*$", output, re.MULTILINE)
        or re.search(r"^\s*Flags:.*hard-float ABI", output, re.MULTILINE)
    ):
        raise SmokeError("expected ARMv7 ELF attributes and soft-float calling convention for armeabi-v7a")
    if not re.search(r"^\s*DYNAMIC\s", output, re.MULTILINE):
        raise SmokeError("ELF shared object has no dynamic segment")

    exported = set(re.findall(
        r"^\s*\d+:\s+[0-9a-fA-F]+\s+\d+\s+\S+\s+(?:GLOBAL|WEAK)\s+"
        r"(?:DEFAULT|PROTECTED)\s+(?!UND\s)\S+\s+(\w+)(?:@@[^\s]+)?\s*$",
        output, re.MULTILINE,
    ))
    if re.search(r"\((?:RPATH|RUNPATH)\)", output):
        raise SmokeError("ELF shared library has a build-time search path")
    needed = set(re.findall(r"\(NEEDED\).*\[([^\]]+)\]", output))
    if system == "android":
        require_exports(exported, EXPORTS | {"mpv_lavc_set_java_vm"})
        if re.findall(r"\(SONAME\).*\[([^\]]+)\]", output) != ["libmpv.so"]:
            raise SmokeError("Android SONAME must be libmpv.so")
        loads = [line.split() for line in output.splitlines() if line.lstrip().startswith("LOAD ")]
        if not loads:
            raise SmokeError("Android ELF has no LOAD segments")
        for segment in loads:
            offset, address, alignment = (int(segment[i], 16) for i in (1, 2, -1))
            if alignment < 0x4000 or (address - offset) % 0x4000:
                raise SmokeError(f"Android LOAD segment is not 16 KiB aligned: {' '.join(segment)}")
        unexpected = needed - ANDROID_SYSTEM_LIBS
    else:
        require_exports(exported)
        unexpected = {name for name in needed if "/" in name or BUNDLED_LIBRARY.match(name)}
    check_dependencies(needed, unexpected)


def check_apple(path, system, arch):
    tools = {name: shutil.which(name) for name in ("lipo", "nm", "otool", "vtool")}
    missing = [name for name, tool in tools.items() if tool is None]
    if missing:
        raise SmokeError(f"Apple inspection requires Xcode tools on PATH: {', '.join(missing)} missing")
    slices = run_tool(tools["lipo"], "-archs", path).split()
    if slices != [arch]:
        raise SmokeError(f"expected only {arch} Mach-O slice; found {' '.join(slices)}")

    def inspect(name, *args):
        return run_tool(tools[name], "-arch", arch, *args, path)

    build = inspect("vtool", "-show-build")
    expected, deployment = APPLE_PLATFORM[system]
    found = re.findall(r"^\s*platform\s+(\S+)", build, re.MULTILINE)
    minimum = re.findall(r"^\s*minos\s+(\d+(?:\.\d+)*)(?=\s|$)", build, re.MULTILINE)
    if not found and system != "ios-simulator":
        legacy = {"macos": "MACOSX", "ios": "IPHONEOS"}[system]
        if re.search(rf"^\s*cmd LC_VERSION_MIN_{legacy}\s*$", build, re.MULTILINE):
            found = [expected]
            minimum = re.findall(r"^\s*version\s+(\d+(?:\.\d+)*)(?=\s|$)", build, re.MULTILINE)
    if found != [expected] or len(minimum) != 1 or minimum[0] not in (deployment, deployment + ".0"):
        raise SmokeError(f"expected {expected} minimum OS {deployment}; found "
                         f"platform={found}, minimum={minimum}")

    symbols = inspect("nm", "-gUj").splitlines()
    require_exports({name.strip().removeprefix("_") for name in symbols})
    if system.startswith("ios") and "_video_out_avfoundation" not in inspect("nm", "-Uj").splitlines():
        raise SmokeError("missing the iOS AVFoundation video output")
    load_commands = inspect("otool", "-l")
    if not re.search(r"^\s*cmd LC_ID_DYLIB\s*$", load_commands, re.MULTILINE):
        raise SmokeError("Mach-O artifact has no dylib ID")
    needed = set(re.findall(
        r"^\s*cmd LC_(?:LOAD(?:_WEAK|_UPWARD)?|REEXPORT|LAZY_LOAD)_DYLIB\s*\n"
        r"\s*cmdsize\s+\d+\s*\n\s*name\s+(.+?)\s+\(offset \d+\)",
        load_commands, re.MULTILINE,
    ))
    unexpected = {name for name in needed if not name.startswith(("/usr/lib/", "/System/Library/"))}
    print(f"  {arch} {expected}, minimum OS {minimum[0]}")
    check_dependencies(needed, unexpected)


def pe_header(path):
    with path.open("rb") as binary:
        dos = binary.read(64)
        if len(dos) == 64 and dos[:2] == b"MZ":
            binary.seek(struct.unpack_from("<I", dos, 60)[0])
            pe = binary.read(26)
            if len(pe) == 26 and pe[:4] == b"PE\0\0":
                machine = struct.unpack_from("<H", pe, 4)[0]
                flags, magic = struct.unpack_from("<HH", pe, 22)
                return machine, flags, magic
    raise SmokeError(f"invalid PE header: {path}")


def check_windows(path, arch, native):
    machine, flags, magic = pe_header(path)
    if machine != PE_MACHINE[arch] or not flags & 0x2000 or magic != 0x20B:
        raise SmokeError(f"expected a {arch} PE32+ DLL (machine 0x{machine:04x})")

    failures = []
    for name in ("llvm-objdump", "objdump"):
        if tool := shutil.which(name):
            try:
                output = run_tool(tool, "-p", path)
            except SmokeError as exc:
                failures.append(str(exc))
                continue
            break
    else:
        detail = "; ".join(failures) or "no llvm-objdump or objdump on PATH"
        if native:
            print(f"  Skipping import inspection ({detail}); checking ABI with ctypes")
            return
        raise SmokeError(f"cross-checking PE exports and imports requires llvm-objdump or objdump: {detail}")

    tables = re.split(r"^\s*(?:\[Ordinal/Name Pointer\] Table[^\n]*|Export Table:)\s*$",
                      output, flags=re.MULTILINE)
    symbols = set(re.findall(r"^\s*(?:\[\s*\d+\]|\d+)\s+[^\n]*?(\bmpv_\w+)\s*$",
                             tables[-1], re.MULTILINE)) if len(tables) > 1 else set()
    require_exports(symbols)
    needed = set(re.findall(r"^\s*DLL Name:\s*(\S+)", output, re.MULTILINE))
    mingw_runtime = re.compile(r"(?:lib(?:gcc_s|stdc\+\+|c\+\+|unwind|winpthread)|msys-)", re.IGNORECASE)
    check_dependencies(needed, {name for name in needed if BUNDLED_LIBRARY.match(name) or mingw_runtime.match(name)})


def check_mpv(lib, result, action):
    if result < 0:
        detail = lib.mpv_error_string(result).decode("utf-8", errors="replace")
        raise SmokeError(f"{action}: {detail} ({result})")


def make_fixtures(directory):
    audio = directory / "tone.wav"
    with wave.open(str(audio), "wb") as wav:
        wav.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        cycle = struct.pack("<100h", *([4000] * 50 + [-4000] * 50))
        wav.writeframes(cycle * 960)
    video = directory / "picture.ivf"
    # A 32x24 blue AV1 clip, so a missing software decoder fails the test.
    video.write_bytes(base64.b64decode(
        "REtJRgAAIABBVjAxIAAYAAgAAAABAAAA/////wAAAAAkAAAAAAAAAAAAAAASAAoKAAAAAi"
        "fubXzAIDIUEADAAAACgAAAAuXW1igfAovxFoA+AAAAAQAAAAAAAAASADISIAbgQAAAA2AA"
        "AAFAAABAAIxwMhIoA+CAACADYAAAAUAAAOAAj8AyEjADwgAAgQbAAAACgAABwACPwBUAAA"
        "ACAAAAAAAAABIAMhEwBAQMAIEGwAAAAoAAAcAAjAUAAAADAAAAAAAAABIAGgGoFQAAAAQA"
        "AAAAAAAAEgAyETAISAowAQbAAAACgAABwACIFQAAAAUAAAAAAAAAEgAyETAKEBVAwQbAAA"
        "ACgAABwACIFgAAAAYAAAAAAAAAEgAyEjAMABqhGQbAAAACgAAAgACdcBYAAAAHAAAAAAAA"
        "ABIAMhIwD6AaoxgGwAAAAoAAAIAAk5A="
    ))
    # An 8x8 grey JPEG XL still, which only the SDK's libjxl decodes.
    still = directory / "still.jxl"
    still.write_bytes(base64.b64decode("/wpBQEBxIQgAAQA8AEsYixWAXdb/AChSnpoAAA=="))
    return audio, video, still


def play_fixture(lib, handle, path, property_name, expected, url=None):
    args = (C.c_char_p * 4)(b"loadfile", (url or str(path)).encode("utf-8"), b"replace", None)
    check_mpv(lib, lib.mpv_command(handle, args), f"load {path.name}")
    deadline = time.monotonic() + 15
    loaded = decoded = False
    while (remaining := deadline - time.monotonic()) > 0:
        event = lib.mpv_wait_event(handle, remaining).contents
        check_mpv(lib, event.error, f"{path.name}: event {event.event_id}")
        if event.event_id == MPV_EVENT_FILE_LOADED:
            loaded = True
        elif event.event_id == MPV_EVENT_PLAYBACK_RESTART and loaded:
            value = C.c_int64()
            check_mpv(lib, lib.mpv_get_property(handle, property_name, MPV_FORMAT_INT64, C.byref(value)),
                      f"{path.name}: read {property_name.decode()}")
            if value.value != expected:
                raise SmokeError(f"{path.name}: expected {property_name.decode()}={expected}, got {value.value}")
            decoded = True
        elif event.event_id == MPV_EVENT_END_FILE:
            if not event.data:
                raise SmokeError(f"{path.name}: END_FILE had no data")
            end = C.cast(event.data, C.POINTER(MpvEndFile)).contents
            check_mpv(lib, end.error, f"{path.name}: playback")
            if end.reason != MPV_END_FILE_REASON_EOF or not (loaded and decoded):
                raise SmokeError(f"{path.name}: END_FILE reason={end.reason}, loaded={loaded}, decoded={decoded}")
            print(f"  {path.name}: decoded to EOF")
            return
        elif event.event_id in (MPV_EVENT_SHUTDOWN, MPV_EVENT_QUEUE_OVERFLOW):
            raise SmokeError(f"{path.name}: unexpected mpv event {event.event_id}")
    raise SmokeError(f"{path.name}: timed out waiting for EOF (loaded={loaded}, decoded={decoded})")


def check_native(path):
    locale.setlocale(locale.LC_NUMERIC, "C")
    lib = C.CDLL(str(path))
    lib.mpv_client_api_version.argtypes = []
    lib.mpv_client_api_version.restype = C.c_ulong
    version = lib.mpv_client_api_version()
    if version >> 16 != API_MAJOR:
        raise SmokeError(f"expected client API major {API_MAJOR}, got {version >> 16}")
    print(f"  Client API {version >> 16}.{version & 0xffff}")

    for name, result, args in (
        ("mpv_create", C.c_void_p, []),
        ("mpv_initialize", C.c_int, [C.c_void_p]),
        ("mpv_terminate_destroy", None, [C.c_void_p]),
        ("mpv_error_string", C.c_char_p, [C.c_int]),
        ("mpv_set_option_string", C.c_int, [C.c_void_p, C.c_char_p, C.c_char_p]),
        ("mpv_command", C.c_int, [C.c_void_p, C.POINTER(C.c_char_p)]),
        ("mpv_get_property", C.c_int, [C.c_void_p, C.c_char_p, C.c_int, C.c_void_p]),
        ("mpv_wait_event", C.POINTER(MpvEvent), [C.c_void_p, C.c_double]),
        ("mpv_render_context_create", C.c_int,
         [C.POINTER(C.c_void_p), C.c_void_p, C.POINTER(MpvRenderParam)]),
        ("mpv_render_context_free", None, [C.c_void_p]),
    ):
        function = getattr(lib, name)
        function.restype = result
        function.argtypes = args

    with tempfile.TemporaryDirectory(prefix="libmpv-smoke.") as directory:
        audio, video, still = make_fixtures(Path(directory).resolve())
        handle = lib.mpv_create()
        if not handle:
            raise SmokeError("mpv_create returned NULL")
        try:
            for name, value in ((b"config", b"no"),
                                (b"vo", b"null"), (b"ao", b"null"), (b"hwdec", b"no")):
                check_mpv(lib, lib.mpv_set_option_string(handle, name, value), f"set {name.decode()}")
            check_mpv(lib, lib.mpv_initialize(handle), "mpv_initialize")
            # Probe context creation separately; playback still uses the null VO.
            api = C.create_string_buffer(b"sw")
            params = (MpvRenderParam * 2)(MpvRenderParam(MPV_RENDER_PARAM_API_TYPE, C.addressof(api)),
                                          MpvRenderParam(0, None))
            context = C.c_void_p()
            check_mpv(lib, lib.mpv_render_context_create(C.byref(context), handle, params),
                      "create software render context")
            if not context:
                raise SmokeError("mpv_render_context_create returned a NULL context")
            lib.mpv_render_context_free(context)
            print("  Software render context created")
            play_fixture(lib, handle, audio, b"audio-params/samplerate", 48000)
            play_fixture(lib, handle, video, b"video-params/w", 32)
            # Through FFmpeg's I/O, as every network stream goes, where mpv's own
            # file stream doesn't: a libmpv linked wrong can fail only there.
            play_fixture(lib, handle, video, b"video-params/w", 32, url=f"lavf://file:{video}")
            print("  (through FFmpeg's I/O)")
            # A still shows for image-display-duration (a second), then ends.
            play_fixture(lib, handle, still, b"video-params/w", 8)
        finally:
            lib.mpv_terminate_destroy(handle)


def is_native(system, arch):
    if system == "windows" and sys.platform == "win32":
        # The Python process may be emulated on a host of a different architecture.
        return pe_header(Path(sys.executable))[0] == PE_MACHINE[arch]
    host_system = {"darwin": "macos", "linux": "linux"}.get(sys.platform)
    machine = platform.machine().lower()
    host_arch = {"aarch64": "arm64", "amd64": "x86_64"}.get(machine, machine)
    return system == host_system and arch == host_arch and struct.calcsize("P") == 8


def main():
    # A crash inside libmpv says which check it was in.
    faulthandler.enable()
    sys.stdout.reconfigure(line_buffering=True)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=sorted(TARGETS))
    parser.add_argument("--out", type=Path, default=Path("out"), help="output root (default: out)")
    args = parser.parse_args()
    system, arch = args.target.split("-", 1)
    if args.target.startswith("ios-simulator-"):
        system, arch = "ios-simulator", arch.removeprefix("simulator-")

    try:
        path = staged_library((args.out / args.target / "stage").resolve(), system)
        native = is_native(system, arch)
        print(f"{args.target}: {path} ({'native' if native else 'static only'})", flush=True)
        if system in ("android", "linux"):
            check_elf(path, system, arch)
        elif system == "windows":
            check_windows(path, arch, native)
        elif system in ("macos", "ios", "ios-simulator"):
            check_apple(path, system, arch)
        if native:
            check_native(path)
    except (SmokeError, OSError, AttributeError) as exc:
        print(f"{args.target}: smoke check failed: {exc}", file=sys.stderr)
        return 1
    print(f"{args.target}: smoke check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
