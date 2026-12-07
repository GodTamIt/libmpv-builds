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
import time
import tomllib
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "versions.toml"
# FFmpeg comes prebuilt, as the static LGPL SDK of GodTamIt/ffmpeg-builds: this is a
# copy of the manifest.toml of the release it's pinned to.
SDK_LOCK = ROOT / "ffmpeg-sdk.toml"
SDK_REPO = "https://github.com/GodTamIt/ffmpeg-builds.git"
SDK_RELEASES = "https://github.com/GodTamIt/ffmpeg-builds/releases/download"
SDK_TAG = re.compile(r"sdk-(0|[1-9]\d*)\.(0|[1-9]\d*)(?:\.(0|[1-9]\d*))?-r([1-9]\d*)", re.ASCII)
SHA = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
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
    "libplacebo": (
        "LICENSE", "3rdparty/glad/LICENSE", "3rdparty/fast_float/LICENSE-APACHE",
        "3rdparty/fast_float/LICENSE-BOOST", "3rdparty/fast_float/LICENSE-MIT",
    ),
    "libass": ("COPYING",),
    "freetype": ("LICENSE.TXT", "docs/FTL.TXT"),
    "harfbuzz": ("COPYING",),
    "fribidi": ("COPYING",),
    "spatialaudiobridge": ("LICENSE", "THIRD-PARTY-NOTICES.md", "Sources/SpatialAudioBridge/Resources/ThirdPartyNotices.txt"),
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
    # A fetch can leave maintenance running in the background, still writing into a
    # checkout after it has been renamed out of its temporary directory.
    return subprocess.check_output(["git", "-c", "maintenance.auto=false", "-C", str(cwd), *args],
                                   text=True).strip()


def remote_tags(repo, *patterns):
    tags, peeled = {}, {}
    for line in git("ls-remote", "--tags", repo, *patterns).splitlines():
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
    for tag, commit in remote_tags(pin.repo, f"refs/tags/{pin.tag_prefix}*").items():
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


def updates(pins, sdk=None):
    with ThreadPoolExecutor(max_workers=4) as pool:
        found = [row for rows in pool.map(candidates, pins) for row in rows]
    if sdk is not None:
        found += sdk_candidates(sdk)
    return sorted(found, key=lambda row: row["mode"] != "auto")


def sdk_release(tag):
    match = SDK_TAG.fullmatch(tag)
    return tuple(int(part or "0") for part in match.groups()) if match else None


def sdk_name(release):
    return f"{format_release(release[:3])}-r{release[3]}"


def load_sdk(path=SDK_LOCK):
    sdk = tomllib.loads(path.read_text(encoding="utf-8"))
    tag = sdk.get("tag", "")
    release = sdk_release(tag)
    if not release or format_release(release[:3]) != sdk.get("version") or release[3] != sdk.get("revision"):
        raise ValueError(f"{path.name}: tag {tag!r} doesn't match its version and revision")
    if not SHA.fullmatch(sdk.get("commit", "")):
        raise ValueError(f"{path.name}: invalid FFmpeg commit")
    prefix = f"{SDK_RELEASES}/{tag}/"
    if not sdk.get("targets"):
        raise ValueError(f"{path.name}: no targets")
    for target, entry in sdk["targets"].items():
        if not entry.get("url", "").startswith(prefix) or not SHA256.fullmatch(entry.get("sha256", "")):
            raise ValueError(f"{path.name}: {target} needs a url in {prefix} and a sha256")
    for name, component in sdk.get("components", {}).items():
        for key in ("repo", "repo2"):
            if key in component and not re.fullmatch(r"https://[\w.-]+/[\w./-]+", component[key], re.ASCII):
                raise ValueError(f"{path.name}: {name} needs an HTTPS {key}")
        if not component.get("commit") or ("repo2" in component) != ("commit2" in component):
            raise ValueError(f"{path.name}: {name} needs a commit for each repo")
    return sdk


def sdk_candidates(sdk):
    current = sdk_release(sdk["tag"])
    best = {}
    for tag, commit in remote_tags(SDK_REPO, "refs/tags/sdk-*").items():
        release = sdk_release(tag)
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
            found.append({"name": "ffmpeg-sdk", "mode": "auto" if same_line else "review",
                          "from": sdk_name(current), "to": sdk_name(release), "tag": tag, "commit": commit})
    return found


def download(url):
    with urllib.request.urlopen(url, timeout=120) as response:
        return response.read()


def apply_sdk(sdk, tag, commit):
    release = sdk_release(tag)
    if not release or release <= sdk_release(sdk["tag"]) or not SHA.fullmatch(commit):
        raise ValueError("ffmpeg-sdk: not a newer SDK release and commit")
    ref = f"refs/tags/{tag}"
    if remote_tags(SDK_REPO, ref, f"{ref}^{{}}").get(tag) != commit:
        raise ValueError(f"ffmpeg-sdk: {tag} does not resolve to {commit}")
    manifest = download(f"{SDK_RELEASES}/{tag}/manifest.toml")
    sums = download(f"{SDK_RELEASES}/{tag}/SHA256SUMS").decode()
    if f"{hashlib.sha256(manifest).hexdigest()}  manifest.toml" not in sums.splitlines():
        raise ValueError(f"ffmpeg-sdk: {tag}'s manifest.toml doesn't match its SHA256SUMS")
    with tempfile.TemporaryDirectory() as tmp:
        candidate = Path(tmp) / SDK_LOCK.name
        candidate.write_bytes(manifest)
        if load_sdk(candidate)["tag"] != tag:
            raise ValueError(f"ffmpeg-sdk: {tag}'s manifest names another release")
        missing = set(sdk["targets"]) - set(load_sdk(candidate)["targets"])
        if missing:
            raise ValueError(f"ffmpeg-sdk: {tag} lacks {', '.join(sorted(missing))}")
    SDK_LOCK.write_bytes(manifest)


def sdk_fetch(sdk, target, destination):
    """Unpacks the pinned SDK slice for target into destination, checking its sha256."""
    entry = sdk["targets"].get(target)
    if not entry:
        raise ValueError(f"{sdk['tag']} has no {target} slice")
    stamp = destination / ".sha256"
    if stamp.is_file() and stamp.read_text().strip() == entry["sha256"]:
        return
    data = download(entry["url"])
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError(f"{entry['url']} doesn't match its pinned sha256")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".ffmpeg-sdk-", dir=destination.parent) as tmp:
        packed = Path(tmp) / "slice.tar.zst"
        packed.write_bytes(data)
        with subprocess.Popen(["zstd", "-dcq", packed.name], cwd=tmp, stdout=subprocess.PIPE) as proc:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
                archive.extractall(tmp, filter="data")
            if proc.wait():
                raise ValueError(f"{entry['url']}: zstd failed")
        unpacked = Path(tmp) / "ffmpeg-sdk"
        info = tomllib.loads((unpacked / "share" / "ffmpeg-sdk" / "buildinfo.toml").read_text(encoding="utf-8"))
        if info.get("target") != target:
            raise ValueError(f"{entry['url']} holds {info.get('target')}, not {target}")
        (unpacked / ".sha256").write_text(entry["sha256"] + "\n")
        if destination.exists():
            shutil.rmtree(destination)
        rename(unpacked, destination)


def apply(pin, tag, commit):
    release = pin.release(tag)
    if not release or release <= pin.release(pin.tag) or not SHA.fullmatch(commit):
        raise ValueError(f"{pin.name}: not a newer stable version and commit")
    ref = f"refs/tags/{tag}"
    if remote_tags(pin.repo, ref, f"{ref}^{{}}").get(tag) != commit:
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


def rename(source, destination):
    """Windows refuses to move a directory while it scans the files just written
    into it, so a fresh checkout gets a few tries."""
    for attempt in range(6):
        try:
            source.rename(destination)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(2 * (attempt + 1))


# Where else a source is, as ffmpeg-builds' scripts name them: Savannah, which alone
# serves libiconv and gnulib, has outages of hours.
MIRRORS = {
    "https://git.savannah.gnu.org/git/libiconv.git": ["git://git.git.savannah.gnu.org/libiconv.git"],
    "https://git.savannah.gnu.org/git/gnulib.git": ["https://github.com/coreutils/gnulib.git"],
}


def fetch_ref(repo, ref, destination, submodules=False):
    """fetch_ref_once from the repository or its mirrors, a few times over."""
    for attempt in range(4):
        for source in [repo, *MIRRORS.get(repo, [])]:
            try:
                return fetch_ref_once(source, ref, destination, submodules)
            except subprocess.CalledProcessError:
                pass
        if attempt == 3:
            raise ValueError(f"couldn't fetch {ref} from {repo} or its mirrors")
        time.sleep(60 * (attempt + 1))


def fetch_ref_once(repo, ref, destination, submodules=False):
    """A shallow checkout of repo at ref (a commit or a tag), falling back to a full
    fetch for servers that won't serve an unadvertised commit."""
    with tempfile.TemporaryDirectory(prefix=".fetch-", dir=destination.parent) as tmp:
        checkout = Path(tmp) / "tree"
        git("init", "--quiet", str(checkout))
        git("remote", "add", "origin", repo, cwd=checkout)
        git("config", "core.autocrlf", "false", cwd=checkout)
        try:
            git("fetch", "--quiet", "--no-tags", "--depth=1", "origin", ref, cwd=checkout)
            git("checkout", "--quiet", "--detach", "FETCH_HEAD", cwd=checkout)
        except subprocess.CalledProcessError:
            git("fetch", "--quiet", "--filter=blob:none", "--tags", "origin", cwd=checkout)
            git("checkout", "--quiet", "--detach", ref, cwd=checkout)
        if SHA.fullmatch(ref) and git("rev-parse", "HEAD", cwd=checkout) != ref:
            raise ValueError(f"{repo}: could not check out {ref}")
        if submodules:
            git("submodule", "update", "--init", "--recursive", "--depth", "1", cwd=checkout)
        rename(checkout, destination)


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
            rename(checkout, destination)
    if pin.submodules and any(line[0] in "-+U" for line in git("submodule", "status", "--recursive", cwd=destination).splitlines() if line):
        raise ValueError(f"{destination}: submodule does not match its source pin")


def fetch(pins, destination):
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda pin: fetch_one(pin, destination / pin.name), pins.values()))


def notices(pins, sdk, src, sdk_dir, destination):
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
    # FFmpeg and what it links come from the SDK, with their notices and sources.
    shared = sdk_dir / "share" / "ffmpeg-sdk"
    shutil.copytree(shared / "licenses", destination / "ffmpeg-sdk", dirs_exist_ok=True)
    shutil.copyfile(sdk_dir / "SOURCE.txt", destination / "ffmpeg-sdk" / "SOURCE.txt")
    lines.append(f"ffmpeg-sdk {sdk['tag']} {SDK_REPO}")
    # The libraries this slice links, as the build scripts named them (25-openssl.sh).
    # sdk/deps/libdovi.sh is libdovi.
    linked = {"ffmpeg", *(re.sub(r"^\d\d-", "", Path(script).name.removesuffix(".sh"))
                          for script in (shared / "components.txt").read_text().split())}
    for name, component in sdk.get("components", {}).items():
        if name in linked:
            lines.append(f"  {name} {component['commit']} {component['repo']}")
    (destination / "SOURCE.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def input_digest(root=ROOT):
    paths = [root / name for name in ("versions.toml", "ffmpeg-sdk.toml", "build.sh", "COPYRIGHT", "LICENSE", ".github/workflows/build.yml")]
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


def fetch_sdk_sources(sdk, destination):
    """The scripts that built the SDK, and every component it links, at the revisions built."""
    destination.mkdir(parents=True)
    trees = [("ffmpeg-builds", SDK_REPO, sdk["tag"])]
    for name, component in sdk.get("components", {}).items():
        trees.append((name, component["repo"], component["commit"]))
        if "repo2" in component:
            trees.append((f"{name}-{Path(component['repo2']).stem}", component["repo2"], component["commit2"]))
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda tree: fetch_ref(tree[1], tree[2], destination / tree[0]), trees))
    return [(name, destination / name) for name, _, _ in trees]


def source(pins, sdk, output):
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
                for name, tree in fetch_sdk_sources(sdk, work / "ffmpeg-sdk"):
                    add_git_tree(archive, tree, f"libmpv-corresponding-source/ffmpeg-sdk/{name}")
        packed.replace(output)


def manifest(pins, sdk, dist, tag, commit):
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
    lines += ["", "[components.ffmpeg-sdk]", f'version = "{sdk["version"]}"', f'tag = "{sdk["tag"]}"',
              f'commit = "{sdk["commit"]}"', f'repo = "{SDK_REPO}"']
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
    sub.add_parser("version").add_argument("name", nargs="?", default="mpv")
    sub.add_parser("inputs")
    sub.add_parser("fetch").add_argument("destination", type=Path)
    sub.add_parser("source").add_argument("output", type=Path)
    notices_args = sub.add_parser("notices")
    notices_args.add_argument("src", type=Path)
    notices_args.add_argument("sdk", type=Path)
    notices_args.add_argument("destination", type=Path)
    sdk_args = sub.add_parser("sdk-fetch")
    sdk_args.add_argument("target")
    sdk_args.add_argument("destination", type=Path)
    sub.add_parser("sdk-field").add_argument("key")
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
        pins, sdk = load_pins(), load_sdk()
        if args.command == "version":
            print(pins[args.name].version)
        elif args.command == "inputs":
            print(input_digest())
        elif args.command == "fetch":
            fetch(pins, args.destination)
        elif args.command == "source":
            source(pins, sdk, args.output)
        elif args.command == "notices":
            notices(pins, sdk, args.src, args.sdk, args.destination)
        elif args.command == "sdk-fetch":
            sdk_fetch(sdk, args.target, args.destination.resolve())
        elif args.command == "sdk-field":
            value = sdk
            for part in args.key.split("."):
                value = value[part]
            print(value)
        elif args.command == "updates":
            if args.name == "ffmpeg-sdk":
                print(json.dumps(updates([], sdk)))
            else:
                print(json.dumps(updates([pins[args.name]] if args.name else pins.values(), None if args.name else sdk)))
        elif args.command == "apply":
            if args.name == "ffmpeg-sdk":
                apply_sdk(sdk, args.tag, args.commit)
            else:
                apply(pins[args.name], args.tag, args.commit)
        elif args.command == "manifest":
            manifest(pins, sdk, args.dist, args.tag, args.commit)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, tarfile.TarError,
            tomllib.TOMLDecodeError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
