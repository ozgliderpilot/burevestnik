from contextlib import contextmanager
import io
import os
from pathlib import Path
import re
import tarfile

import brotli
import pytest

from burevestnik import scrape


def _make_tar_br(entries: list[tuple[str, str, bytes | str]]) -> bytes:
    """Build a Brotli-compressed tar archive from (kind, name, payload) tuples."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for kind, name, payload in entries:
            info = tarfile.TarInfo(name=name)
            if kind == "file":
                assert isinstance(payload, bytes)
                info.size = len(payload)
                info.mode = 0o644
                tf.addfile(info, io.BytesIO(payload))
            elif kind == "symlink":
                assert isinstance(payload, str)
                info.type = tarfile.SYMTYPE
                info.linkname = payload
                tf.addfile(info)
            else:
                raise ValueError(f"unsupported entry kind: {kind}")
    return brotli.compress(buf.getvalue())


def _populate_layer_dir(source_dir: Path) -> None:
    source_dir.mkdir(parents=True, exist_ok=True)
    (source_dir / "chromium.br").write_bytes(
        brotli.compress(b"#!/bin/sh\necho fake-chromium\n")
    )
    (source_dir / "al2023.tar.br").write_bytes(
        _make_tar_br(
            [
                ("file", "lib/libnss3.so.3", b"fake-nss-so"),
                ("symlink", "lib/libnss3.so", "libnss3.so.3"),
            ]
        )
    )
    (source_dir / "swiftshader.tar.br").write_bytes(
        _make_tar_br(
            [
                ("file", "libGLESv2.so", b"fake-gles"),
                ("file", "libEGL.so", b"fake-egl"),
            ]
        )
    )
    (source_dir / "fonts.tar.br").write_bytes(
        _make_tar_br(
            [
                ("file", "fonts.conf", b"<fontconfig/>"),
                ("file", "DejaVuSans.ttf", b"fake-ttf"),
            ]
        )
    )


def test_ensure_chromium_extracts_assets_and_preserves_symlinks(tmp_path, monkeypatch):
    source_dir = tmp_path / "layer"
    target_dir = tmp_path / "extract"
    _populate_layer_dir(source_dir)
    monkeypatch.delenv("LD_LIBRARY_PATH", raising=False)
    monkeypatch.delenv("FONTCONFIG_PATH", raising=False)
    monkeypatch.delenv("HOME", raising=False)

    executable = scrape.ensure_chromium(source_dir=source_dir, target_dir=target_dir)

    assert executable == target_dir / "chromium"
    assert executable.read_bytes() == b"#!/bin/sh\necho fake-chromium\n"
    if os.name != "nt":
        assert (executable.stat().st_mode & 0o777) == 0o755

    # AL2023 shared libs + relative symlink preserved under <target_dir>/al2023/lib
    real_so = target_dir / "al2023" / "lib" / "libnss3.so.3"
    link_so = target_dir / "al2023" / "lib" / "libnss3.so"
    assert real_so.read_bytes() == b"fake-nss-so"
    assert link_so.is_symlink()
    assert os.readlink(link_so) == "libnss3.so.3"
    assert link_so.read_bytes() == b"fake-nss-so"

    # SwiftShader libs extracted directly into <target_dir>
    assert (target_dir / "libGLESv2.so").read_bytes() == b"fake-gles"
    assert (target_dir / "libEGL.so").read_bytes() == b"fake-egl"

    # Fonts extracted into <target_dir>/fonts
    assert (target_dir / "fonts" / "fonts.conf").read_bytes() == b"<fontconfig/>"
    assert (target_dir / "fonts" / "DejaVuSans.ttf").read_bytes() == b"fake-ttf"


def test_ensure_chromium_configures_env_and_deduplicates_ld_library_path(
    tmp_path, monkeypatch
):
    source_dir = tmp_path / "layer"
    target_dir = tmp_path / "extract"
    _populate_layer_dir(source_dir)

    monkeypatch.setenv("LD_LIBRARY_PATH", "/usr/lib:/opt/custom/lib")
    monkeypatch.delenv("FONTCONFIG_PATH", raising=False)
    monkeypatch.delenv("HOME", raising=False)

    scrape.ensure_chromium(source_dir=source_dir, target_dir=target_dir)

    expected_ld = (
        f"{target_dir / 'al2023' / 'lib'}:{target_dir}:/usr/lib:/opt/custom/lib"
    )
    assert os.environ["LD_LIBRARY_PATH"] == expected_ld
    assert os.environ["FONTCONFIG_PATH"] == str(target_dir / "fonts")
    assert os.environ["HOME"] == str(target_dir)

    # Calling again must not duplicate entries in LD_LIBRARY_PATH.
    scrape.ensure_chromium(source_dir=source_dir, target_dir=target_dir)
    assert os.environ["LD_LIBRARY_PATH"] == expected_ld


def test_ensure_chromium_preserves_existing_home(tmp_path, monkeypatch):
    source_dir = tmp_path / "layer"
    target_dir = tmp_path / "extract"
    _populate_layer_dir(source_dir)
    monkeypatch.setenv("HOME", "/already/set")
    monkeypatch.delenv("LD_LIBRARY_PATH", raising=False)

    scrape.ensure_chromium(source_dir=source_dir, target_dir=target_dir)

    assert os.environ["HOME"] == "/already/set"


def test_ensure_chromium_warm_start_skips_reextraction(tmp_path, monkeypatch):
    source_dir = tmp_path / "layer"
    target_dir = tmp_path / "extract"
    _populate_layer_dir(source_dir)
    monkeypatch.delenv("LD_LIBRARY_PATH", raising=False)
    monkeypatch.delenv("FONTCONFIG_PATH", raising=False)

    first = scrape.ensure_chromium(source_dir=source_dir, target_dir=target_dir)
    assert first == target_dir / "chromium"

    # Remove all source .br archives to prove warm start does not re-extract.
    for br in source_dir.glob("*.br"):
        br.unlink()

    monkeypatch.setenv("LD_LIBRARY_PATH", "/existing/lib")
    monkeypatch.delenv("FONTCONFIG_PATH", raising=False)

    second = scrape.ensure_chromium(source_dir=source_dir, target_dir=target_dir)

    assert second == target_dir / "chromium"
    assert (
        os.environ["LD_LIBRARY_PATH"]
        == f"{target_dir / 'al2023' / 'lib'}:{target_dir}:/existing/lib"
    )
    assert os.environ["FONTCONFIG_PATH"] == str(target_dir / "fonts")


@pytest.mark.parametrize(
    "missing_asset",
    ["chromium.br", "al2023.tar.br", "swiftshader.tar.br", "fonts.tar.br"],
)
def test_ensure_chromium_raises_when_required_asset_missing(
    tmp_path, monkeypatch, missing_asset
):
    source_dir = tmp_path / "layer"
    target_dir = tmp_path / "extract"
    _populate_layer_dir(source_dir)
    (source_dir / missing_asset).unlink()

    with pytest.raises(FileNotFoundError, match=re.escape(missing_asset)):
        scrape.ensure_chromium(source_dir=source_dir, target_dir=target_dir)

    assert not (target_dir / "chromium").exists()


def test_browser_page_launches_lambda_chromium_when_lambda_env_set(monkeypatch):
    launch_calls = []

    class FakeContext:
        def add_cookies(self, cookies):
            pass

        def add_init_script(self, script):
            pass

        def new_page(self):
            return "fake-page"

        def close(self):
            pass

    class FakeBrowser:
        def new_context(self, **kwargs):
            return FakeContext()

        def close(self):
            pass

    class FakeChromium:
        def launch(self, **kwargs):
            launch_calls.append(kwargs)
            return FakeBrowser()

    class FakePlaywright:
        chromium = FakeChromium()

    events = []

    @contextmanager
    def fake_sync_playwright():
        events.append("sync_playwright")
        yield FakePlaywright()

    def fake_ensure_chromium():
        events.append("ensure_chromium")
        monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/al2023/lib:/tmp")
        return Path("/tmp/chromium")

    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "burevestnik-prd")
    monkeypatch.setattr(scrape, "sync_playwright", fake_sync_playwright)
    monkeypatch.setattr(scrape, "ensure_chromium", fake_ensure_chromium)

    with scrape._browser_page() as page:
        assert page == "fake-page"

    # ensure_chromium must run before sync_playwright spawns the Node driver.
    assert events == ["ensure_chromium", "sync_playwright"]
    assert len(launch_calls) == 1
    assert launch_calls[0]["executable_path"] == str(Path("/tmp/chromium"))
    assert launch_calls[0]["args"] == list(scrape._LAMBDA_CHROMIUM_ARGS)
    assert launch_calls[0]["env"]["LD_LIBRARY_PATH"] == "/tmp/al2023/lib:/tmp"


def test_browser_page_launches_default_chromium_outside_lambda(monkeypatch):
    launch_calls = []

    class FakeContext:
        def add_cookies(self, cookies):
            pass

        def add_init_script(self, script):
            pass

        def new_page(self):
            return "fake-page"

        def close(self):
            pass

    class FakeBrowser:
        def new_context(self, **kwargs):
            return FakeContext()

        def close(self):
            pass

    class FakeChromium:
        def launch(self, **kwargs):
            launch_calls.append(kwargs)
            return FakeBrowser()

    class FakePlaywright:
        chromium = FakeChromium()

    @contextmanager
    def fake_sync_playwright():
        yield FakePlaywright()

    monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
    monkeypatch.setattr(scrape, "sync_playwright", fake_sync_playwright)

    def should_not_be_called():
        raise AssertionError("ensure_chromium must not run outside Lambda")

    monkeypatch.setattr(scrape, "ensure_chromium", should_not_be_called)

    with scrape._browser_page() as page:
        assert page == "fake-page"

    assert launch_calls == [{}]
