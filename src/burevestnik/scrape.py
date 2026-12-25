"""Playwright I/O for meteoblue. Returns rendered HTML and a JPEG screenshot.

This module is the only one with browser side effects. parse.py / caption.py
work entirely on its outputs.
"""
from contextlib import contextmanager
import io
import os
from pathlib import Path
import re
import tarfile
import tempfile

import brotli
from playwright.sync_api import sync_playwright

_DEFAULT_CHROMIUM_LAYER_DIR = Path(
    "/opt/nodejs/node_modules/@sparticuz/chromium/bin"
)
_DEFAULT_CHROMIUM_EXTRACT_DIR = Path("/tmp")
_REQUIRED_CHROMIUM_ASSETS = (
    "chromium.br",
    "al2023.tar.br",
    "swiftshader.tar.br",
    "fonts.tar.br",
)

_LAMBDA_CHROMIUM_ARGS = (
    "--no-sandbox",
    "--disable-setuid-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--no-zygote",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-features=AudioServiceOutOfProcess",
    "--hide-scrollbars",
    "--mute-audio",
    "--use-gl=angle",
    "--use-angle=swiftshader-webgl",
    "--enable-unsafe-swiftshader",
    "--window-size=1280,900",
)

# meteoblue stores each unit preference in its own cookie (keyed by the
# `data-type` attribute on the unit anchors in the settings menu). Pre-seeding
# the cookies lets us skip the click-through-the-settings-menu dance and avoids
# losing query strings like ?day=2 to the unit anchors' bare-URL href.
_UNIT_COOKIES = (
    {"name": "temp", "value": "CELSIUS"},
    {"name": "speed", "value": "KNOT"},
    {"name": "precip", "value": "MILLIMETER"},
)
_COOKIE_DOMAIN = "www.meteoblue.com"

# Vertical crop of the meteogram element, as fractions of its height, keeping
# just the temperature panel: from below the "Melbourne CBD"/logo title band
# (TOP) down to below the temperature panel's hour-tick row, before the
# precipitation panel (BOTTOM). The clouds + wind panels are dropped. Tuned
# against a live 650px render — see the crop sample under docs/superpowers/specs.
_TEMP_PANEL_TOP_FRACTION = 0.10
_TEMP_PANEL_BOTTOM_FRACTION = 0.42


# The GDPR/consent overlay (Google Funding Choices, `.fc-consent-root`) blocks
# clicks and covers the screenshot. It is injected by a third-party script that
# loads ~1s *after* domcontentloaded, so a one-shot removal right after goto
# races it and usually fires before the banner exists — the intermittent "modal
# covers the screenshot" bug. Instead, install a MutationObserver as a context
# init script (runs before page scripts on every navigation) that deletes the
# overlay the instant it is added, no matter when that happens. We observe
# `document.documentElement`, falling back to `document` because documentElement
# is still null this early (readyState === "loading") and observing null throws.
_HIDE_CONSENT_SCRIPT = """
(() => {
  const kill = () =>
    document.querySelectorAll('.fc-consent-root').forEach(e => e.remove());
  kill();
  new MutationObserver(kill).observe(document.documentElement || document, {
    childList: true,
    subtree: true,
  });
})();
"""


def _configure_chromium_env(target_dir: Path) -> None:
    """Configure LD_LIBRARY_PATH, FONTCONFIG_PATH, and HOME for extracted Chromium."""
    al2023_lib = str(target_dir / "al2023" / "lib")
    target = str(target_dir)
    existing_raw = os.environ.get("LD_LIBRARY_PATH", "")
    if os.name == "nt":
        existing = re.findall(r"[A-Za-z]:[\\/][^:]*|[^:]+", existing_raw)
    else:
        existing = [p for p in existing_raw.split(":") if p]

    ordered: list[str] = []
    for entry in (al2023_lib, target, *existing):
        if entry not in ordered:
            ordered.append(entry)
    os.environ["LD_LIBRARY_PATH"] = ":".join(ordered)
    os.environ["FONTCONFIG_PATH"] = str(target_dir / "fonts")
    if not os.environ.get("HOME"):
        os.environ["HOME"] = target


def _extract_tar_br(archive_path: Path, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    raw_tar = brotli.decompress(archive_path.read_bytes())
    with tarfile.open(fileobj=io.BytesIO(raw_tar), mode="r:*") as tf:
        # Use filter="tar" rather than "data" so valid relative .so symlinks in
        # al2023.tar.br (e.g. libnss3.so -> libnss3.so.X) are preserved.
        tf.extractall(dest_dir, filter="tar")


def ensure_chromium(
    source_dir: Path = _DEFAULT_CHROMIUM_LAYER_DIR,
    target_dir: Path = _DEFAULT_CHROMIUM_EXTRACT_DIR,
) -> Path:
    """Decompress @sparticuz/chromium assets into target_dir and configure env vars.

    Matches the upstream @sparticuz/chromium layout:
      - chromium.br -> <target_dir>/chromium (0o755)
      - al2023.tar.br -> <target_dir>/al2023
      - swiftshader.tar.br -> <target_dir>
      - fonts.tar.br -> <target_dir>/fonts

    Warm-start idempotent: if <target_dir>/chromium already exists, skips
    extraction and still ensures environment variables are configured.
    """
    executable = target_dir / "chromium"
    if not executable.exists():
        for name in _REQUIRED_CHROMIUM_ASSETS:
            asset = source_dir / name
            if not asset.is_file():
                raise FileNotFoundError(
                    f"missing required Chromium layer asset {name!r} in {source_dir}"
                )

        target_dir.mkdir(parents=True, exist_ok=True)
        _extract_tar_br(source_dir / "al2023.tar.br", target_dir / "al2023")
        _extract_tar_br(source_dir / "swiftshader.tar.br", target_dir)
        _extract_tar_br(source_dir / "fonts.tar.br", target_dir / "fonts")

        fd, tmp_name = tempfile.mkstemp(dir=target_dir, prefix=".chromium.")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(brotli.decompress((source_dir / "chromium.br").read_bytes()))
            os.chmod(tmp_name, 0o755)
            os.replace(tmp_name, executable)
        except BaseException:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    _configure_chromium_env(target_dir)
    return executable


@contextmanager
def _browser_page():
    """Yield a Playwright page with metric-unit cookies + consent killer set.

    Shared by fetch() and fetch_meteogram() so the cookie seeding and the
    consent-overlay MutationObserver init script live in one place.
    """
    # Must unpack and set LD_LIBRARY_PATH / FONTCONFIG_PATH *before* starting
    # sync_playwright(), because the Playwright Node driver inherits os.environ
    # at spawn time and passes that env down to Chromium.
    executable = (
        ensure_chromium() if os.environ.get("AWS_LAMBDA_FUNCTION_NAME") else None
    )
    with sync_playwright() as p:
        if executable is not None:
            browser = p.chromium.launch(
                executable_path=str(executable),
                args=list(_LAMBDA_CHROMIUM_ARGS),
                env=dict(os.environ),
            )
        else:
            browser = p.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        try:
            context.add_cookies(
                [{**c, "domain": _COOKIE_DOMAIN, "path": "/"} for c in _UNIT_COOKIES]
            )
            context.add_init_script(_HIDE_CONSENT_SCRIPT)
            yield context.new_page()
        finally:
            context.close()
            browser.close()


def fetch(url: str) -> tuple[str, bytes]:
    """Open URL, force metric units via cookies, toggle 1h view, screenshot.

    Returns (rendered_html, jpeg_bytes). Raises if the toggle or table never
    appears within 5 seconds (treated as a meteoblue layout change).
    """
    with _browser_page() as page:
        page.goto(url, wait_until="domcontentloaded")

        page.locator("label.switch-with-label").first.click()
        page.locator("table.hourlywind").wait_for(state="visible", timeout=5000)
        # The UV-index / celestial-bodies block hydrates separately from the
        # hourly table, so table visibility doesn't guarantee it's in the DOM
        # yet — snapshotting too early drops it and makes parse_uv fail
        # intermittently. Wait for it (attached, not visible: parse.py reads
        # whichever responsive copy comes first in document order, which may
        # be the CSS-hidden one).
        page.locator("div.uv-index").first.wait_for(state="attached", timeout=5000)
        # The init-script observer removes the consent overlay asynchronously;
        # assert it's actually gone before we screenshot. Resolves immediately
        # if the banner never appeared, and raises (instead of silently posting
        # a covered table) if a future meteoblue/vendor change defeats removal.
        page.locator(".fc-consent-root").wait_for(state="detached", timeout=5000)
        html = page.content()
        jpeg = page.locator("table.hourlywind").screenshot(type="jpeg", quality=90)
        return html, jpeg


def fetch_meteogram(url: str) -> tuple[str, bytes]:
    """Open URL, screenshot the meteogram cropped to its temperature panel.

    Returns (rendered_html, jpeg_bytes). The chart (#blooimage) is a lazy,
    JS-hydrated Highcharts SVG; we scroll it into view to trigger hydration,
    wait for it to render, then clip a full-width band between the
    _TEMP_PANEL_TOP_FRACTION and _TEMP_PANEL_BOTTOM_FRACTION of its height.
    Raises if the chart never renders within 15 seconds (a layout change).
    """
    with _browser_page() as page:
        page.goto(url, wait_until="domcontentloaded")

        # The meteogram is lazy-loaded: it only hydrates once scrolled into the
        # viewport, so scroll first, then wait for the Highcharts SVG to render.
        target = page.locator("#blooimage")
        target.scroll_into_view_if_needed()
        page.locator("#blooimage svg.highcharts-root").wait_for(
            state="visible", timeout=15000
        )
        page.locator(".fc-consent-root").wait_for(state="detached", timeout=5000)
        html = page.content()

        box = target.bounding_box()
        if box is None:
            raise RuntimeError("meteogram #blooimage has no bounding box")
        top = box["y"] + box["height"] * _TEMP_PANEL_TOP_FRACTION
        bottom = box["y"] + box["height"] * _TEMP_PANEL_BOTTOM_FRACTION
        clip = {
            "x": box["x"],
            "y": top,
            "width": box["width"],
            "height": bottom - top,
        }
        jpeg = page.screenshot(type="jpeg", quality=90, clip=clip)
        return html, jpeg
