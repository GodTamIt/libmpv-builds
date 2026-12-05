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
            self.assertEqual(versions.remote_tags(self.pin), {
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
        self.contents = {name: name.encode() + b"\x00\xff" for name in versions.ASSETS}
        for name, content in self.contents.items():
            (self.dist / name).write_bytes(content)
        self.enterContext(patch.object(versions, "git", return_value=self.commit))

    def test_manifest_rejects_missing_asset(self):
        name = "libmpv-corresponding-source.tar.gz"
        (self.dist / name).unlink()
        with self.assertRaisesRegex(ValueError, "missing.*libmpv-corresponding-source"):
            versions.manifest(self.pins, self.dist, self.tag, self.commit)

    def test_manifest_rejects_extra_file(self):
        (self.dist / "unexpected.zip").write_bytes(b"unexpected")
        with self.assertRaisesRegex(ValueError, "extra.*unexpected"):
            versions.manifest(self.pins, self.dist, self.tag, self.commit)

    def test_manifest_rejects_invalid_or_mismatched_commit(self):
        for commit in ("not-a-sha", "c" * 40):
            with self.subTest(commit=commit):
                with self.assertRaisesRegex(ValueError, "release commit"):
                    versions.manifest(self.pins, self.dist, self.tag, commit)

    def test_manifest_rejects_wrong_version_in_release_tag(self):
        with self.assertRaisesRegex(ValueError, "release tag"):
            versions.manifest(self.pins, self.dist, "0.43.0-r1", self.commit)

    def test_manifest_and_checksums_hash_file_contents(self):
        versions.manifest(self.pins, self.dist, self.tag, self.commit)

        manifest = (self.dist / "manifest.toml").read_bytes()
        metadata = tomllib.loads(manifest.decode("utf-8"))
        self.assertEqual(metadata["tag"], self.tag)
        self.assertEqual(metadata["commit"], self.commit)
        assets = {
            name: {"sha256": hashlib.sha256(content).hexdigest(), "size": len(content)}
            for name, content in self.contents.items()
        }
        self.assertEqual(metadata["assets"], assets)
        checksums = [f"{asset['sha256']}  {name}" for name, asset in assets.items()]
        checksums.append(f"{hashlib.sha256(manifest).hexdigest()}  manifest.toml")
        self.assertCountEqual((self.dist / "SHA256SUMS").read_text().splitlines(), checksums)
