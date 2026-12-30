# Burevestnik

[![Deploy Lambda](https://github.com/ozgliderpilot/burevestnik/actions/workflows/deploy-lambda.yml/badge.svg)](https://github.com/ozgliderpilot/burevestnik/actions/workflows/deploy-lambda.yml)

Burevestnik (буревестник, "stormy petrel") is a small bot that flies to meteoblue twice a day, screenshots Melbourne CBD's hourly forecast, and squawks the result into a Telegram channel. On Monday and Thursday mornings it also posts a 5-day outlook chart ahead of the daily forecast.

<img src="docs/example-post.png" alt="drawing" width="452"/>

## How it flies

```
scrape (Playwright)  →  parse (HTML → Forecast)  →  caption (Forecast → str)  →  send (Telegram)
```

Side effects live at the edges; the middle is pure and tested against a fixed HTML fixture. EventBridge Scheduler flaps the wings twice a day (`06:06` and `17:05` `Australia/Melbourne` time), invoking an `arm64` Python 3.12 AWS Lambda function (`burevestnik-prd`) in `ap-southeast-2`.

## Develop & test locally

```sh
uv sync --extra dev --frozen
uv run python -m pytest
```

All tests run offline against `tests/fixtures/meteoblue.html` with no browser or AWS calls.

## Deploy & invoke

Infrastructure is managed locally with Terraform (`infra/bootstrap/` for the S3 state/artifacts bucket and GitHub OIDC role, `infra/` for the Lambda function, EventBridge schedules, and CloudWatch → SNS error alarm). Pushing to `master` deploys Lambda code and layers via `.github/workflows/deploy-lambda.yml`.

Telegram credentials live out-of-band in AWS SSM Parameter Store as Standard `SecureString` parameters:

| SSM Parameter | Notes |
|---|---|
| `/burevestnik/prd/telegram-bot-token` | Bot token from BotFather. |
| `/burevestnik/prd/telegram-chat-id` | Numeric (`-100…`) or `@channel_username`. |

Optional Lambda environment variables:

| Name | Default | Notes |
|---|---|---|
| `METEOBLUE_URL` | Melbourne CBD weekly view | Any meteoblue weekly-view URL. The `?day=2` swap is appended automatically. |
| `FORECAST_TZ` | `Australia/Melbourne` | IANA timezone name; controls the today/tomorrow cutoff (`16:00` local) and the `"Updated HH:MM TZ"` caption stamp. |
| `SSM_TELEGRAM_BOT_TOKEN_PARAM` | `/burevestnik/prd/telegram-bot-token` | Override SSM parameter name for the bot token. |
| `SSM_TELEGRAM_CHAT_ID_PARAM` | `/burevestnik/prd/telegram-chat-id` | Override SSM parameter name for the chat ID. |

Manual invocation (with optional dry-run that exercises scraping and parsing without posting to Telegram):

```sh
aws lambda invoke --function-name burevestnik-prd --log-type Tail response.json
aws lambda invoke --function-name burevestnik-prd --payload '{"dry_run":true,"force_outlook":true}' --cli-binary-format raw-in-base64-out --log-type Tail response.json
```

For architecture invariants and parser internals, see [CLAUDE.md](CLAUDE.md), [CONTEXT.md](CONTEXT.md), and [ADR 0001](docs/adr/0001-aws-lambda-deployment.md).
