# SPDX-License-Identifier: LGPL-2.1-or-later
import hashlib
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from scripts import versions


class TagTests(unittest.TestCase):
    def setUp(self):
        self.pin = versions.Pin(
            name="ffmpeg", repo="https://github.com/FFmpeg/FFmpeg.git",
            tag_prefix="n", tag="n9.0.8", version="9.0.8", commit="a" * 40,
            mode="auto",
        )

    def test_annotated_tag_resolves_to_peeled_commit(self):
        with patch.object(versions, "git", return_value="\n".join((
            f"{'b' * 40}\trefs/tags/n9.0.9",
            f"{'c' * 40}\trefs/tags/n9.0.9^{{}}",
            f"{'d' * 40}\trefs/tags/n9.0.10",
        ))):
            self.assertEqual(versions.remote_tags(self.pin.repo), {
                "n9.0.9": "c" * 40,
                "n9.0.10": "d" * 40,
            })

    def test_candidates_keep_patch_updates_automatic_and_other_lines_in_review(self):
        for release in ("9.1.0", "10.0.0"):
            with self.subTest(release=release):
                tags = {
                    "n9.0.10": "b" * 40,
                    "n9.0.9": "c" * 40,
                    "n9.0.11-rc1": "d" * 40,
                    f"n{release}": "e" * 40,
                    "n11.0.0-rc1": "f" * 40,
                }
                with patch.object(versions, "remote_tags", return_value=tags):
                    self.assertCountEqual(versions.candidates(self.pin), [
                        {"name": "ffmpeg", "mode": "auto", "from": "9.0.8",
                         "to": "9.0.10", "tag": "n9.0.10", "commit": "b" * 40},
                        {"name": "ffmpeg", "mode": "review", "from": "9.0.8",
                         "to": release, "tag": f"n{release}", "commit": "e" * 40},
                    ])

    def test_candidates_do_not_offer_downgrades_or_the_current_release(self):
        tags = {"n9.0.8": self.pin.commit, "n9.0.7": "b" * 40, "n8.1.10": "c" * 40}
        with patch.object(versions, "remote_tags", return_value=tags):
            self.assertEqual(versions.candidates(self.pin), [])


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.dist = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.commit = "a" * 40
        self.tag = "0.42.0-r1"
        self.pins = {"mpv": versions.Pin(
            name="mpv", repo="https://github.com/mpv-player/mpv.git",
            tag_prefix="v", tag="v0.42.0", version="0.42.0", commit="b" * 40,
            mode="review",
        )}
        self.sdk = versions.load_sdk()
        self.contents = {name: name.encode() + b"\x00\xff" for name in versions.ASSETS}
        for name, content in self.contents.items():
            (self.dist / name).write_bytes(content)
        self.enterContext(patch.object(versions, "git", return_value=self.commit))

    def test_manifest_rejects_missing_asset(self):
        name = "libmpv-corresponding-source.tar.gz"
        (self.dist / name).unlink()
        with self.assertRaisesRegex(ValueError, "missing.*libmpv-corresponding-source"):
            versions.manifest(self.pins, self.sdk, self.dist, self.tag, self.commit)

    def test_manifest_rejects_extra_file(self):
        (self.dist / "unexpected.zip").write_bytes(b"unexpected")
        with self.assertRaisesRegex(ValueError, "extra.*unexpected"):
            versions.manifest(self.pins, self.sdk, self.dist, self.tag, self.commit)

    def test_manifest_rejects_invalid_or_mismatched_commit(self):
        for commit in ("not-a-sha", "c" * 40):
            with self.subTest(commit=commit):
                with self.assertRaisesRegex(ValueError, "release commit"):
                    versions.manifest(self.pins, self.sdk, self.dist, self.tag, commit)

    def test_manifest_rejects_wrong_version_in_release_tag(self):
        with self.assertRaisesRegex(ValueError, "release tag"):
            versions.manifest(self.pins, self.sdk, self.dist, "0.43.0-r1", self.commit)

    def test_manifest_and_checksums_hash_file_contents(self):
        versions.manifest(self.pins, self.sdk, self.dist, self.tag, self.commit)

        manifest = (self.dist / "manifest.toml").read_bytes()
        metadata = tomllib.loads(manifest.decode("utf-8"))
        self.assertEqual(metadata["tag"], self.tag)
        self.assertEqual(metadata["commit"], self.commit)
        self.assertEqual(metadata["components"]["ffmpeg-sdk"]["tag"], self.sdk["tag"])
        assets = {
            name: {"sha256": hashlib.sha256(content).hexdigest(), "size": len(content)}
            for name, content in self.contents.items()
        }
        self.assertEqual(metadata["assets"], assets)
        checksums = [f"{asset['sha256']}  {name}" for name, asset in assets.items()]
        checksums.append(f"{hashlib.sha256(manifest).hexdigest()}  manifest.toml")
        self.assertCountEqual((self.dist / "SHA256SUMS").read_text().splitlines(), checksums)


def sdk_manifest(tag="sdk-9.0.3-r2", **targets):
    version, revision = tag.removeprefix("sdk-").split("-r")
    lines = [f'version = "{version}"', f"revision = {revision}", f'tag = "{tag}"', f'commit = "{"a" * 40}"']
    for target, sha256 in (targets or {"linux-x86_64": "b" * 64}).items():
        lines += [f"[targets.{target}]", f'url = "{versions.SDK_RELEASES}/{tag}/ffmpeg-{tag}-{target}.tar.zst"',
                  f'sha256 = "{sha256}"']
    lines += ["[components.libiconv]", 'repo = "https://git.savannah.gnu.org/git/libiconv.git"',
              f'commit = "{"c" * 40}"', 'repo2 = "https://git.savannah.gnu.org/git/gnulib.git"', f'commit2 = "{"d" * 40}"']
    return "\n".join(lines) + "\n"


class SdkTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def load(self, text):
        path = self.dir / "ffmpeg-sdk.toml"
        path.write_text(text)
        return versions.load_sdk(path)

    def test_the_pinned_sdk_loads(self):
        sdk = versions.load_sdk()
        self.assertIn("android-arm64-v8a", sdk["targets"])

    def test_loads_a_release_without_a_patch_number(self):
        self.assertEqual(self.load(sdk_manifest("sdk-9.1-r1"))["version"], "9.1")

    def test_rejects_a_tag_that_isnt_its_version_or_an_archive_elsewhere(self):
        for text in (sdk_manifest().replace("revision = 2", "revision = 3"),
                     sdk_manifest().replace(versions.SDK_RELEASES, "https://example.com"),
                     sdk_manifest().replace("b" * 64, "b" * 63),
                     sdk_manifest().replace('repo2 = ', 'mirror2 = ')):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.load(text)

    def test_candidates_keep_revisions_and_patches_automatic_and_other_lines_in_review(self):
        sdk = self.load(sdk_manifest())
        tags = {"sdk-9.0.3-r1": "1" * 40, "sdk-9.0.3-r3": "2" * 40, "sdk-9.0.4-r1": "3" * 40,
                "sdk-9.1-r1": "4" * 40, "sdk-9.1-r2": "5" * 40, "sdk-9.2.0-rc1": "6" * 40}
        with patch.object(versions, "remote_tags", return_value=tags):
            self.assertCountEqual(versions.sdk_candidates(sdk), [
                {"name": "ffmpeg-sdk", "mode": "auto", "from": "9.0.3-r2", "to": "9.0.4-r1",
                 "tag": "sdk-9.0.4-r1", "commit": "3" * 40},
                {"name": "ffmpeg-sdk", "mode": "review", "from": "9.0.3-r2", "to": "9.1-r2",
                 "tag": "sdk-9.1-r2", "commit": "5" * 40},
            ])

    def test_apply_takes_the_release_manifest_only_when_its_sums_match(self):
        sdk = self.load(sdk_manifest())
        new = sdk_manifest("sdk-9.0.4-r1").encode()
        good = f"{hashlib.sha256(new).hexdigest()}  manifest.toml\n".encode()
        lock = self.dir / "lock.toml"
        self.enterContext(patch.object(versions, "SDK_LOCK", lock))
        self.enterContext(patch.object(versions, "remote_tags", return_value={"sdk-9.0.4-r1": "e" * 40}))
        with patch.object(versions, "download", side_effect=[new, b"0" * 64 + b"  manifest.toml\n"]):
            with self.assertRaisesRegex(ValueError, "SHA256SUMS"):
                versions.apply_sdk(sdk, "sdk-9.0.4-r1", "e" * 40)
        self.assertFalse(lock.exists())
        with patch.object(versions, "download", side_effect=[new, good]):
            versions.apply_sdk(sdk, "sdk-9.0.4-r1", "e" * 40)
        self.assertEqual(lock.read_bytes(), new)

    def test_fetch_checks_the_sha256(self):
        sdk = self.load(sdk_manifest())
        with patch.object(versions, "download", return_value=b"not the archive"):
            with self.assertRaisesRegex(ValueError, "sha256"):
                versions.sdk_fetch(sdk, "linux-x86_64", self.dir / "sdk")
        with self.assertRaisesRegex(ValueError, "no windows-x86_64"):
            versions.sdk_fetch(sdk, "windows-x86_64", self.dir / "sdk")
