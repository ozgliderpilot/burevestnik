# Run scheduled posts on AWS Lambda with `@sparticuz/chromium` zip/layers

Scheduled execution moves off GitHub Actions runners to a single-environment (`prd`) AWS Lambda function (`arm64`, Python 3.12) in `ap-southeast-2`, triggered by EventBridge Scheduler at `06:06` and `17:05` `Australia/Melbourne` time. Infrastructure is managed locally with Terraform (S3 backend with native lockfile) while GitHub Actions deploys only Lambda code and layers on `master` via OIDC.

## Considered Options

- **Private ECR container image for Playwright + Chromium**: Simpler browser packaging and fewer moving parts, but rejected because Private ECR storage (~$0.05–$0.08/month) breaks the strict ~$0.00/month target.
- **AWS Secrets Manager**: Rejected at $0.40/secret/month in favour of SSM Parameter Store Standard `SecureString` ($0.00/month) for static Telegram credentials.
- **Running `terraform apply` from GitHub Actions**: Rejected to avoid granting broad IAM/infrastructure write permissions to CI in a public repository; CI OIDC is restricted strictly to `artifacts/*` S3 uploads and Lambda code/layer updates.
- **Retaining the local CLI + env-var runner path**: Dropped because ad-hoc runs will use `aws lambda invoke`, eliminating dual secret-loading and browser-launch paths.

## Consequences

- `scrape.py` must brotli-decompress `@sparticuz/chromium` (pinned to the Chromium milestone matching `playwright` in `uv.lock`, currently `v147.0.2` for Chromium 147) from `/opt` into `/tmp` on cold start and set `LD_LIBRARY_PATH` and `FONTCONFIG_PATH` before launching Playwright.
- Both the Python deps layer and the Chromium layer exceed Lambda's 50 MB direct-upload cap and must deploy via S3 (combined unzipped size ~187 MB, safely under Lambda's 250 MB limit).
- Terraform sets `lifecycle { ignore_changes = [s3_key, s3_object_version, source_code_hash, layers] }` on the Lambda function so local `terraform apply` never reverts CI-deployed code or layers.
- Secrets (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`) are populated out-of-band in SSM Parameter Store so they never enter git or Terraform state; the SNS alert email lives in a gitignored local `infra/terraform.tfvars`.
- Native `Australia/Melbourne` scheduling eliminates the 1-hour AEST/AEDT drift from the old UTC cron, using two EventBridge Scheduler schedules (`06:06` and `17:05`).
