#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
"""Package a staged libmpv build or a group of mobile/Apple slices."""

from __future__ import annotations

import argparse
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ANDROID_ABIS = ("arm64-v8a", "armeabi-v7a", "x86", "x86_64")
GROUPS = {
    "android": tuple(f"android-{abi}" for abi in ANDROID_ABIS),
    "ios": ("ios-arm64", "ios-simulator-arm64", "ios-simulator-x86_64"),
    "macos": ("macos-arm64", "macos-x86_64"),
}
TARGETS = ("linux-x86_64", "linux-arm64", "windows-x86_64", "windows-arm64", *GROUPS)
SOURCE_NOTICE = (
    "Get libmpv-corresponding-source.tar.gz from the same release page:\n"
    "https://github.com/GodTamIt/libmpv-builds/releases\n"
)


def run(*args: str | Path, cwd: Path | None = None) -> str:
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout


def require_file(path: Path) -> Path:
    if not path.is_file() or not path.stat().st_size:
        raise ValueError(f"missing or empty file: {path}")
    return path


def only(paths: list[Path], description: str) -> Path:
    if len(paths) != 1:
        found = ", ".join(p.name for p in sorted(paths)) or "none"
        raise ValueError(f"expected one {description}; found {found}")
    return require_file(paths[0])


def distinct(paths: list[Path]) -> None:
    seen = set()
    for path in paths:
        info = path.stat()
        key = (info.st_dev, info.st_ino)
        if key in seen:
            raise ValueError(f"duplicate slice: {path}")
        seen.add(key)


def headers(stage: Path) -> dict[str, bytes]:
    include = stage / "include" / "mpv"
    for name in ("client.h", "render.h", "render_gl.h"):
        require_file(include / name)
    return {p.name: require_file(p).read_bytes() for p in sorted(include.glob("*.h"))}


def write_headers(files: dict[str, bytes], destination: Path) -> None:
    destination.mkdir(parents=True)
    for name, content in files.items():
        (destination / name).write_bytes(content)


def notices(stages: dict[str, Path], root: Path, extra: str) -> None:
    (root / "README.txt").write_text(SOURCE_NOTICE + extra, encoding="utf-8")
    for target, stage in stages.items():
        licenses = stage / "share" / "licenses"
        for name in ("COPYRIGHT", "LICENSE", "SOURCE.txt"):
            require_file(licenses / name)
        shutil.copytree(licenses, root / "notices" / target)


def linux(stage: Path, root: Path) -> None:
    lib = stage / "lib"
    binaries = sorted(p for p in lib.glob("libmpv.so.*") if re.fullmatch(r"libmpv\.so(?:\.\d+)+", p.name))
    payload = only([p for p in binaries if not p.is_symlink()], f"libmpv shared library in {lib}")
    soname = lib / ".".join(payload.name.split(".")[:3])
    require_file(soname)
    linker_name = lib / "libmpv.so"
    if linker_name.exists() or linker_name.is_symlink():
        binaries.append(linker_name)
    destination = root / "lib"
    destination.mkdir()
    names = {p.name for p in binaries}
    for path in binaries:
        require_file(path)
        if path.is_symlink():
            link = Path(os.readlink(path))
            if link.name != str(link) or link.name not in names:
                raise ValueError(f"non-relocatable library symlink: {path} -> {link}")
        if path.resolve() != payload.resolve():
            raise ValueError(f"unexpected library payload: {path}")
        shutil.copy2(path, destination / path.name, follow_symlinks=False)

    pc = lib / "pkgconfig" / "mpv.pc"
    if pc.is_file() and linker_name.is_file():
        text = pc.read_text(encoding="utf-8")
        variables = dict(re.findall(r"^(\w+)=(.*)$", text, re.M))
        relocatable = {
            "prefix": "${pcfiledir}/../..",
            "libdir": "${prefix}/lib",
            "includedir": "${prefix}/include",
        }
        if variables == relocatable and not re.search(r"(?:^|[\s=]|-I|-L)/", text):
            # libmpv.so holds its libraries, which the package doesn't ship, and
            # pkg-config insists on Requires.private even for a dynamic link.
            text = re.sub(r"^(?:Requires|Libs)\.private:.*\n", "", text, flags=re.M)
            (destination / "pkgconfig").mkdir()
            (destination / "pkgconfig" / pc.name).write_text(text, encoding="utf-8")


def windows(target: str, stage: Path, root: Path, work: Path) -> str:
    dll = only([p for p in (stage / "bin").glob("*.dll") if re.fullmatch(r"(?:lib)?mpv(?:-\d+)?\.dll", p.name)], f"libmpv DLL in {stage / 'bin'}")
    lib = stage / "lib"
    import_lib = only([*lib.glob("*mpv*.dll.a"), *lib.glob("libmpv.a")], f"GNU import library in {lib}")
    machine = "arm64" if target == "windows-arm64" else "x64"
    probe = work / "probe.dll"
    # Force a real COFF import; linking an empty DLL need not read the archive.
    run("lld-link", "/dll", "/noentry", "/nodefaultlib", f"/machine:{machine}",
        "/include:__imp_mpv_create", f"/out:{probe}", import_lib)
    imports = re.findall(r"^\s*Name:\s*(\S+)\s*$", run("llvm-readobj", "--coff-imports", probe), re.M)
    if imports != [dll.name]:
        names = ", ".join(imports) or "no DLL"
        raise ValueError(f"{import_lib} imports {names}, not {dll.name}")
    shutil.copy2(dll, root / dll.name)
    shutil.copy2(import_lib, root / "libmpv.dll.a")
    if dll.name != "libmpv-2.dll":
        return f"The staged DLL is {dll.name}; update any consumer path hard-coded to libmpv-2.dll.\n"
    return ""


def android(stages: dict[str, Path], root: Path) -> str:
    libs = [require_file(stage / "lib" / "libmpv.so") for stage in stages.values()]
    for lib in libs:
        if lib.is_symlink() or list(lib.parent.glob("libmpv.so.*")):
            raise ValueError(f"expected unversioned Android library: {lib}")
    distinct(libs)
    for abi, lib in zip(ANDROID_ABIS, libs, strict=True):
        destination = root / "jni" / abi
        destination.mkdir(parents=True)
        shutil.copy2(lib, destination / lib.name)
    (root / "AndroidManifest.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="org.mpv.libmpv">\n'
        '    <uses-sdk android:minSdkVersion="23" />\n'
        '</manifest>\n',
        encoding="utf-8",
    )
    return "This AAR contains libmpv only; retain the host plugin's libmediakitandroidhelper.so.\n"


def framework(parent: Path, libs: list[Path], files: dict[str, bytes], platform: str) -> Path:
    bundle = parent / "Mpv.framework"
    contents = bundle
    install_id = "@rpath/Mpv.framework/Mpv"
    minimum_key, minimum = "MinimumOSVersion", "15.0"
    if platform == "MacOSX":
        contents = bundle / "Versions" / "A"
        install_id = "@rpath/Mpv.framework/Versions/A/Mpv"
        minimum_key, minimum = "LSMinimumSystemVersion", "11.0"
    include = contents / "Headers"
    write_headers(files, include)
    (include / "Mpv.h").write_text("".join(f"#include <Mpv/{name}>\n" for name in files), encoding="utf-8")
    modules = contents / "Modules"
    modules.mkdir()
    (modules / "module.modulemap").write_text(
        'framework module Mpv {\n  umbrella header "Mpv.h"\n  export *\n  module * { export * }\n}\n',
        encoding="utf-8",
    )
    binary = contents / "Mpv"
    if len(libs) == 1:
        shutil.copy2(libs[0], binary)
    else:
        run("lipo", "-create", *libs, "-output", binary)
    run("install_name_tool", "-id", install_id, binary)

    metadata = contents
    if platform == "MacOSX":
        metadata = contents / "Resources"
        metadata.mkdir()
        (bundle / "Versions" / "Current").symlink_to("A")
        for name in ("Mpv", "Headers", "Modules", "Resources"):
            (bundle / name).symlink_to(f"Versions/Current/{name}")
    with (metadata / "Info.plist").open("wb") as file:
        plistlib.dump({
            "CFBundleDevelopmentRegion": "en",
            "CFBundleExecutable": "Mpv",
            "CFBundleIdentifier": "org.mpv.Mpv",
            "CFBundleInfoDictionaryVersion": "6.0",
            "CFBundleName": "Mpv",
            "CFBundlePackageType": "FMWK",
            "CFBundleShortVersionString": "1.0",
            "CFBundleSupportedPlatforms": [platform],
            "CFBundleVersion": "1",
            minimum_key: minimum,
        }, file)
    run("codesign", "--force", "--sign", "-", bundle)
    return bundle


def apple(target: str, stages: dict[str, Path], root: Path, work: Path, files: dict[str, bytes]) -> None:
    libs = []
    for name, stage in stages.items():
        lib = stage / "lib"
        binary = only([p for p in lib.glob("libmpv.*.dylib") if not p.is_symlink()], f"libmpv dylib in {lib}")
        expected = "arm64" if name.endswith("-arm64") else "x86_64"
        arches = run("lipo", "-archs", binary).split()
        if arches != [expected]:
            raise ValueError(f"expected only {expected} in {binary}; found {' '.join(arches)}")
        libs.append(binary)
    distinct(libs)
    if target == "ios":
        bundles = [
            framework(work / "device", libs[:1], files, "iPhoneOS"),
            framework(work / "simulator", libs[1:], files, "iPhoneSimulator"),
        ]
    else:
        bundles = [framework(work / "macos", libs, files, "MacOSX")]
    args = [arg for bundle in bundles for arg in ("-framework", bundle)]
    run("xcodebuild", "-create-xcframework", *args, "-output", root / "Mpv.xcframework")
    require_file(root / "Mpv.xcframework" / "Info.plist")


def package(target: str, out: Path, dist: Path) -> Path:
    stages = {name: (out / name / "stage").resolve() for name in GROUPS.get(target, (target,))}
    for stage in stages.values():
        if not stage.is_dir():
            raise ValueError(f"missing stage: {stage}")
    distinct(list(stages.values()))
    stage, *rest = stages.values()
    files = headers(stage)
    for other in rest:
        if headers(other) != files:
            raise ValueError(f"public headers differ between {stage} and {other}")

    dist.mkdir(parents=True, exist_ok=True)
    extension = "tar.gz" if target.startswith("linux-") else "aar" if target == "android" else "zip"
    name = f"libmpv-{target}.{extension}"
    with tempfile.TemporaryDirectory(prefix=".package-", dir=dist) as tmp:
        work = Path(tmp)
        root = work / "package"
        root.mkdir()
        extra = ""
        if target in ("ios", "macos"):
            apple(target, stages, root, work, files)
        else:
            write_headers(files, root / "include" / "mpv")
            if target == "android":
                extra = android(stages, root)
            elif target.startswith("linux-"):
                linux(stage, root)
            else:
                extra = windows(target, stage, root, work)
        notices(stages, root, extra)

        archive = work / name
        if extension == "tar.gz":
            with tarfile.open(archive, "w:gz") as tar:
                for path in sorted(root.iterdir()):
                    tar.add(path, arcname=path.name)
        elif target in ("ios", "macos"):
            run("zip", "-qry", archive, *(p.name for p in sorted(root.iterdir())), cwd=root)
        else:
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zip_file:
                for path in sorted(root.rglob("*")):
                    if path.is_file():
                        zip_file.write(path, path.relative_to(root))
        return require_file(archive).replace(dist / name)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=TARGETS)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--dist", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(package(args.target, args.out.resolve(), args.dist.resolve()))
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"error: {error}", file=sys.stderr)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            print(error.stderr.strip(), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
