# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Purpose

Telegram bot that scrapes a meteoblue weather page for Melbourne CBD, screenshots the hourly table, and posts a captioned image to a Telegram channel. Runs on AWS Lambda (`burevestnik-prd`, `arm64`, Python 3.12, `ap-southeast-2`), triggered by EventBridge Scheduler at `06:06` and `17:05` `Australia/Melbourne` local time.

See `CONTEXT.md` for domain vocabulary (**Forecast day**, **Forecast**, **DaySummary**, **Outlook**) and `docs/adr/0001-aws-lambda-deployment.md` for architectural trade-offs.

## Commands

Dependencies are managed with `uv` (lockfile is `uv.lock`):

```powershell
uv sync --extra dev --frozen                                                     # install runtime + dev deps from lockfile
uv run python -m pytest                                                          # run all offline tests (Windows-safe)
uv run python -m pytest tests/test_parse.py::test_parse_day_today_extracts_temps # single test
terraform fmt -check -recursive infra                                            # check Terraform formatting
terraform -chdir=infra plan                                                      # preview infra changes (local only)
aws lambda invoke --function-name burevestnik-prd --log-type Tail response.json  # live end-to-end smoke test
```

Manual dry-run invoke (exercises SSM, both Chromium launches, and Highcharts SVG crop without posting to Telegram):

```powershell
# Pass {"force_outlook": true, "dry_run": true} via fileb:// on Windows PowerShell
aws lambda invoke --function-name burevestnik-prd --payload fileb://payload.json --log-type Tail response.json
```

Runtime credentials (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`) are stored out-of-band as Standard `SecureString` parameters in AWS SSM Parameter Store (`/burevestnik/prd/telegram-bot-token`, `/burevestnik/prd/telegram-chat-id`), fetched via Lambda's preinstalled `boto3`, and cached across warm invocations. Missing or empty parameters raise `RuntimeError` so Lambda records an Error metric and triggers the CloudWatch Alarm. Optional env overrides on Lambda: `METEOBLUE_URL`, `FORECAST_TZ` (defaults to `Australia/Melbourne`), `SSM_TELEGRAM_BOT_TOKEN_PARAM`, and `SSM_TELEGRAM_CHAT_ID_PARAM`.

## Architecture

The pipeline is a strict 4-stage flow with side effects pushed to the edges:

```
main.handler → scrape.fetch(url) [one retry on failure] → parse.extract(html, day=…) → caption.render(forecast, now, url) → telegram.send_photo()
               (Playwright I/O,    (pure, HTML→Forecast)         (pure, Forecast→HTML-formatted str)  (httpx POST,
                returns html+jpeg)                                                                     HTML parse_mode)
```

`forecast_day(now)` (in `models.py`) is the only path through the 16:00 `FORECAST_TZ` cutoff; it returns a **Forecast day** (Today or Tomorrow, plus that day's date, plus a derived meteoblue page index). `main.py` computes that value once, shapes the fetch URL via `forecast_page_url` (Tomorrow appends `?day=2`; the unmodified URL is what the caption links to), and passes the same value into `parse.extract`. `Forecast` carries it as `day`, so `caption.render` has no parallel flag. `scrape.py` itself is URL-agnostic — it opens whatever it's given.

Two key invariants make the parser tractable:

1. **`scrape.py` is the only module with browser side effects.** On cold start, `ensure_chromium()` brotli-decompresses `@sparticuz/chromium` assets (`chromium.br`, `al2023.tar.br`, `swiftshader.tar.br`, `fonts.tar.br`) from `/opt/nodejs/node_modules/@sparticuz/chromium/bin` into `/tmp` and sets `LD_LIBRARY_PATH` / `FONTCONFIG_PATH` *before* `sync_playwright()` spawns the Playwright Node driver (warm starts skip extraction). It pre-seeds the `temp` / `speed` / `precip` cookies on `www.meteoblue.com` so the page renders in `CELSIUS / KNOT / MILLIMETER` regardless of egress IP — this is what makes `parse.py` regex-based and geo-IP-independent. (Cookie-based unit setting also avoids losing query strings like `?day=2`: meteoblue's settings-menu unit anchors point at the bare base URL, so clicking them after a `?day=2` fetch would silently revert the hourly table to today.) It then dismisses the GDPR overlay, flips the table to the 1-hour view via `label.switch-with-label`, and screenshots `table.hourlywind`.

2. **`parse.py` and `caption.py` are pure.** `parse.py` takes HTML strings and returns frozen `DaySummary` / `Forecast` dataclasses (defined in `models.py`); `caption.py` takes a `Forecast` + `datetime` + source URL and returns an HTML-formatted Telegram caption string (must stay under 1024 chars — Telegram's caption limit; `parse_mode=HTML` in `telegram.send_photo`). All parser tests run against `tests/fixtures/meteoblue.html` — no live network or AWS calls in the test suite.

`Forecast` carries a **Forecast day** plus that day's summary and hourly-table-derived metrics: peak rain (mm + `HH:00`), felt temp range, wind range, peak gust, UV index, and sunrise/sunset. Each metric is extracted by a dedicated `parse_*` helper that reads one row of `table.hourlywind` (or a sibling page-level block for UV / sun times). They reflect whichever day the page was fetched for — `?day=2` swaps the table to tomorrow at the URL level — so they need no extra flag. When **Forecast day** is Tomorrow the `next_day_preview` field is `None` (no day-after teaser at end-of-day).

Each `DaySummary` also carries `condition` — meteoblue's day-pictogram `alt` text (e.g. `"Partly cloudy"`, `"Overcast with rain"`) read from `.weather-pictogram-wrapper.day img.weather-pictogram` inside the `#dayN` tab. `caption._condition_emoji` maps it to the headline emoji via priority-ordered keyword rules (thunder > snow > fog > rain > clouds > clear), with light/occasional rain split off as 🌦 vs heavy 🌧. Unknown or missing labels fall back to 🌦, so the caption can't be broken by a meteoblue label we haven't seen. The caption omits the city name (the channel name covers it) and runs the headline directly into the felt-temp line so the iPhone push-notification preview shows both at a glance.

### Monday/Thursday 5-day Outlook

On Monday and Thursday mornings (gated by the pure `main.should_post_outlook(now)` — weekday is Mon/Thu and **Forecast day** is Today), `main.handler` posts one **extra** photo *before* the **Forecast**. `main._post_outlook` orchestrates it: `scrape.fetch_meteogram(url)` screenshots the "Hourly weather forecast" meteogram (`#blooimage`, a lazy-loaded Highcharts SVG — it must be scrolled into view to hydrate) cropped vertically to just its **temperature panel** via `_TEMP_PANEL_TOP_FRACTION`/`_TEMP_PANEL_BOTTOM_FRACTION` of the element height; `parse.parse_days(html, 5)` reads `#day1`…`#day5` into a `list[DaySummary]` (the page carries 14 day tabs; `#day1` is always today); and `caption.render_outlook(days, now, url)` renders a compact one-line-per-day caption (condition emoji · weekday · hi/lo · rain · sun hours; wind omitted; no header line; same `Updated …/meteoblue` footer). The branch is **best-effort** (wrapped in `try/except` in `main._run`) so a meteogram failure logs a warning and never blocks the **Forecast** that follows. `scrape.fetch` and `fetch_meteogram` share browser/cookie/consent setup via `_browser_page` (and reuse the same `/tmp/chromium` extraction).

## Infrastructure & CI

- **Terraform (`infra/bootstrap/` + `infra/`)**: Applied manually from a local workstation (never from CI). `infra/bootstrap/` (local gitignored state) manages the S3 state/artifacts bucket, GitHub OIDC provider, and least-privilege `burevestnik-github-deploy` IAM role. `infra/` (S3 remote state with native lockfile `use_lockfile = true`; gitignored `infra/terraform.tfvars` holds `alert_email` and `schedule_enabled`) manages the Lambda function (with `lifecycle.ignore_changes` on code/layers so local applies never revert CI deploys), SSM read role, 14-day CloudWatch Log Group, two EventBridge Scheduler schedules (`06:06` & `17:05` `Australia/Melbourne`, 1 retry / 15 min max age for delivery failures), Lambda async invoke retries (`maximum_retry_attempts = 2` for function errors), and CloudWatch Error Alarm → SNS email.
- **GitHub Actions**:
  - `.github/workflows/test.yml`: runs `pytest` on pull requests (no AWS credentials).
  - `.github/workflows/terraform-validate.yml`: runs `terraform fmt -check` and backend-free `terraform validate` on pushes and pull requests (no AWS credentials).
  - `.github/workflows/deploy-lambda.yml`: on pushes to `master` (after `pytest` passes), authenticates via AWS OIDC (`vars.AWS_ROLE_ARN`), ensures the pinned `@sparticuz/chromium` `v147.0.2` `arm64` layer (matched to `playwright==1.59.0` Chromium 147) and `uv.lock`-hashed `arm64` Python deps layer are cached in S3 (`vars.ARTIFACTS_BUCKET`) and published, uploads the code zip, and updates `burevestnik-prd`.
