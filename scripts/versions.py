#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "versions.toml"
SHA = re.compile(r"[0-9a-f]{40}")
ASSETS = (
    "libmpv-android.aar",
    "libmpv-corresponding-source.tar.gz",
    "libmpv-ios.zip",
    "libmpv-linux-arm64.tar.gz",
    "libmpv-linux-x86_64.tar.gz",
    "libmpv-macos.zip",
    "libmpv-windows-arm64.zip",
    "libmpv-windows-x86_64.zip",
)

NOTICES = {
    "mpv": ("Copyright", "LICENSE.LGPL", "LICENSE.GPL"),
    "ffmpeg": ("COPYING.LGPLv2.1", "COPYING.LGPLv3", "COPYING.GPLv3", "LICENSE.md"),
    "dav1d": ("COPYING",),
    "libplacebo": (
        "LICENSE", "3rdparty/glad/LICENSE", "3rdparty/fast_float/LICENSE-APACHE",
        "3rdparty/fast_float/LICENSE-BOOST", "3rdparty/fast_float/LICENSE-MIT",
    ),
    "libass": ("COPYING",),
    "freetype": ("LICENSE.TXT", "docs/FTL.TXT"),
    "harfbuzz": ("COPYING",),
    "fribidi": ("COPYING",),
    "openssl": ("LICENSE.txt",),
}


@dataclass(frozen=True)
class Pin:
    name: str
    repo: str
    tag_prefix: str
    tag: str
    version: str
    commit: str
    mode: str
    tag_separator: str = "."
    submodules: bool = False

    def release(self, tag):
        sep = re.escape(self.tag_separator)
        pattern = re.escape(self.tag_prefix) + rf"(0|[1-9]\d*){sep}(0|[1-9]\d*)(?:{sep}(0|[1-9]\d*))?"
        match = re.fullmatch(pattern, tag, re.ASCII)
        if match:
            return tuple(int(part or "0") for part in match.groups())
        return None


def load_pins(path=LOCK):
    with path.open("rb") as f:
        pins = {name: Pin(name, **fields) for name, fields in tomllib.load(f).items()}
    if "mpv" not in pins:
        raise ValueError("missing mpv pin")
    for pin in pins.values():
        if not re.fullmatch(r"[a-z][a-z0-9-]*", pin.name):
            raise ValueError(f"invalid component name: {pin.name}")
        if not re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+\.git", pin.repo, re.ASCII):
            raise ValueError(f"{pin.name}: expected an HTTPS GitHub git URL")
        if pin.tag_separator not in (".", "-") or pin.mode not in ("auto", "review"):
            raise ValueError(f"{pin.name}: invalid tag separator or update mode")
        release = pin.release(pin.tag)
        if not release or format_release(release) != pin.version or not SHA.fullmatch(pin.commit):
            raise ValueError(f"{pin.name}: invalid tag, version, or commit")
    return pins


def format_release(release):
    return ".".join(map(str, release))


def git(*args, cwd=ROOT):
    return subprocess.check_output(["git", "-C", str(cwd), *args], text=True).strip()


def remote_tags(pin, *patterns):
    tags, peeled = {}, {}
    for line in git("ls-remote", "--tags", pin.repo, *patterns).splitlines():
        commit, ref = line.split("\t", 1)
        tag = ref.removeprefix("refs/tags/")
        if tag.endswith("^{}"):
            peeled[tag[:-3]] = commit
        else:
            tags[tag] = commit
    return {tag: peeled.get(tag, commit) for tag, commit in tags.items()}


def candidates(pin):
    current = pin.release(pin.tag)
    best = {}
    for tag, commit in remote_tags(pin, f"refs/tags/{pin.tag_prefix}*").items():
        release = pin.release(tag)
        if not release or release <= current:
            continue
        same_line = release[:2] == current[:2]
        row = (release, tag, commit)
        if same_line not in best or row > best[same_line]:
            best[same_line] = row
    found = []
    for same_line in (True, False):
        if same_line in best:
            release, tag, commit = best[same_line]
            found.append({"name": pin.name, "mode": pin.mode if same_line else "review",
                          "from": pin.version, "to": format_release(release), "tag": tag, "commit": commit})
    return found


def updates(pins):
    with ThreadPoolExecutor(max_workers=4) as pool:
        found = [row for rows in pool.map(candidates, pins) for row in rows]
    return sorted(found, key=lambda row: row["mode"] != "auto")


def apply(pin, tag, commit):
    release = pin.release(tag)
    if not release or release <= pin.release(pin.tag) or not SHA.fullmatch(commit):
        raise ValueError(f"{pin.name}: not a newer stable version and commit")
    ref = f"refs/tags/{tag}"
    if remote_tags(pin, ref, f"{ref}^{{}}").get(tag) != commit:
        raise ValueError(f"{pin.name}: upstream tag {tag} does not resolve to {commit}")
    text = LOCK.read_text(encoding="utf-8")
    header = f"[{pin.name}]\n"
    before, rest = text.split(header, 1)
    section, separator, after = rest.partition("\n[")
    for key, value in (("version", format_release(release)), ("tag", tag), ("commit", commit)):
        section, count = re.subn(rf'^{key} = "[^"\n]*"$', f'{key} = "{value}"', section, flags=re.MULTILINE)
        if count != 1:
            raise ValueError(f"{pin.name}: expected one {key} in {LOCK.name}")
    LOCK.write_text(before + header + section + separator + after, encoding="utf-8")


def fetch_one(pin, destination):
    if destination.exists():
        if not (destination / ".git").is_dir():
            raise ValueError(f"{destination} isn't a source checkout; use a clean build directory")
        if git("rev-parse", "HEAD", cwd=destination) != pin.commit or git("status", "--porcelain", cwd=destination):
            raise ValueError(f"{destination} doesn't match the clean {pin.name} pin; use a clean build directory")
    else:
        with tempfile.TemporaryDirectory(prefix=f".{pin.name}-", dir=destination.parent) as tmp:
            checkout = Path(tmp) / pin.name
            git("init", "--quiet", str(checkout))
            git("remote", "add", "origin", pin.repo, cwd=checkout)
            git("config", "core.autocrlf", "false", cwd=checkout)
            git("fetch", "--quiet", "--no-tags", "--depth=1", "origin", pin.commit, cwd=checkout)
            git("checkout", "--quiet", "--detach", pin.commit, cwd=checkout)
            if git("rev-parse", "HEAD", cwd=checkout) != pin.commit:
                raise ValueError(f"{pin.name}: could not check out {pin.commit}")
            if pin.submodules:
                git("submodule", "update", "--init", "--recursive", "--depth", "1", cwd=checkout)
            checkout.rename(destination)
    if pin.submodules and any(line[0] in "-+U" for line in git("submodule", "status", "--recursive", cwd=destination).splitlines() if line):
        raise ValueError(f"{destination}: submodule does not match its source pin")


def fetch(pins, destination):
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda pin: fetch_one(pin, destination / pin.name), pins.values()))


def notices(pins, src, destination):
    destination.mkdir(parents=True, exist_ok=True)
    for name in ("COPYRIGHT", "LICENSE"):
        shutil.copyfile(ROOT / name, destination / name)
    lines = ["Exact corresponding source: libmpv-corresponding-source.tar.gz in the same release.", ""]
    for pin in pins.values():
        lines.append(f"{pin.name} {pin.tag} {pin.commit} {pin.repo}")
        for relative in NOTICES[pin.name]:
            path = destination / pin.name / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src / pin.name / relative, path)
    (destination / "SOURCE.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def input_digest(root=ROOT):
    paths = [root / name for name in ("versions.toml", "build.sh", "COPYRIGHT", "LICENSE", ".github/workflows/build.yml")]
    paths.extend(path for path in (root / "scripts").rglob("*") if path.suffix in (".sh", ".py", ".c"))
    paths.extend(path for path in (root / "patches").rglob("*") if path.is_file())
    digest = hashlib.sha256()
    for path in sorted(paths):
        name, content = path.relative_to(root).as_posix().encode(), path.read_bytes()
        for value in (name, content):
            digest.update(len(value).to_bytes(8, "big"))
            digest.update(value)
    return digest.hexdigest()


def add_git_tree(archive, repo, prefix, include_submodules=False):
    with subprocess.Popen(
        ["git", "-C", str(repo), "archive", f"--prefix={prefix}/", "HEAD"], stdout=subprocess.PIPE
    ) as proc:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tree:
            for entry in tree:
                archive.addfile(entry, tree.extractfile(entry) if entry.isfile() else None)
        if proc.wait():
            raise ValueError(f"{repo}: git archive failed")
    if include_submodules:
        tree = subprocess.check_output(["git", "-C", str(repo), "ls-tree", "-rz", "HEAD"])
        for entry in tree.split(b"\0"):
            if entry.startswith(b"160000 commit "):
                path = entry.split(b"\t", 1)[1].decode()
                add_git_tree(archive, repo / path, f"{prefix}/{path}", include_submodules=True)


def source(pins, output):
    if git("status", "--porcelain", "--untracked-files=no"):
        raise ValueError("source bundles must be built from a clean commit")
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".libmpv-source-", dir=output.parent) as tmp:
        work = Path(tmp)
        fetch(pins, work / "upstream")
        packed = work / output.name
        with packed.open("wb") as raw, gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as zipped:
            with tarfile.open(fileobj=zipped, mode="w|") as archive:
                add_git_tree(archive, ROOT, "libmpv-corresponding-source/build")
                for pin in pins.values():
                    add_git_tree(archive, work / "upstream" / pin.name,
                                 f"libmpv-corresponding-source/upstream/{pin.name}", pin.submodules)
        packed.replace(output)


def manifest(pins, dist, tag, commit):
    if not re.fullmatch(re.escape(pins["mpv"].version) + r"-r[1-9][0-9]*", tag):
        raise ValueError("release tag does not match the mpv version")
    if not SHA.fullmatch(commit) or git("rev-parse", "HEAD") != commit:
        raise ValueError("release commit does not match the checked-out commit")
    files = {path.name for path in dist.iterdir() if path.is_file()}
    missing, extra = set(ASSETS) - files, files - set(ASSETS) - {"manifest.toml", "SHA256SUMS"}
    if missing or extra:
        raise ValueError(f"unexpected release files: missing {sorted(missing)}, extra {sorted(extra)}")
    lines = ["schema = 1", f'tag = "{tag}"', f'commit = "{commit}"', f'inputs = "{input_digest()}"']
    for pin in pins.values():
        lines += ["", f"[components.{pin.name}]", f'version = "{pin.version}"',
                  f'tag = "{pin.tag}"', f'commit = "{pin.commit}"', f'repo = "{pin.repo}"']
    sums = []
    for name in ASSETS:
        path = dist / name
        if path.stat().st_size == 0:
            raise ValueError(f"empty release file: {name}")
        with path.open("rb") as f:
            checksum = hashlib.file_digest(f, "sha256").hexdigest()
        lines += ["", f'[assets."{name}"]', f'sha256 = "{checksum}"', f"size = {path.stat().st_size}"]
        sums.append(f"{checksum}  {name}")
    manifest_path = dist / "manifest.toml"
    manifest_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sums.append(f"{hashlib.sha256(manifest_path.read_bytes()).hexdigest()}  manifest.toml")
    (dist / "SHA256SUMS").write_text("\n".join(sums) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("version")
    sub.add_parser("inputs")
    sub.add_parser("fetch").add_argument("destination", type=Path)
    sub.add_parser("source").add_argument("output", type=Path)
    notices_args = sub.add_parser("notices")
    notices_args.add_argument("src", type=Path)
    notices_args.add_argument("destination", type=Path)
    sub.add_parser("updates").add_argument("--name")
    apply_args = sub.add_parser("apply")
    apply_args.add_argument("name")
    apply_args.add_argument("tag")
    apply_args.add_argument("commit")
    manifest_args = sub.add_parser("manifest")
    manifest_args.add_argument("dist", type=Path)
    manifest_args.add_argument("--tag", required=True)
    manifest_args.add_argument("--commit", required=True)
    args = parser.parse_args()
    try:
        pins = load_pins()
        if args.command == "version":
            print(pins["mpv"].version)
        elif args.command == "inputs":
            print(input_digest())
        elif args.command == "fetch":
            fetch(pins, args.destination)
        elif args.command == "source":
            source(pins, args.output)
        elif args.command == "notices":
            notices(pins, args.src, args.destination)
        elif args.command == "updates":
            print(json.dumps(updates([pins[args.name]] if args.name else pins.values())))
        elif args.command == "apply":
            apply(pins[args.name], args.tag, args.commit)
        elif args.command == "manifest":
            manifest(pins, args.dist, args.tag, args.commit)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, tarfile.TarError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
