data "aws_caller_identity" "current" {}

data "aws_kms_alias" "ssm" {
  name = "alias/aws/ssm"
}

data "archive_file" "placeholder" {
  type        = "zip"
  output_path = "${path.module}/.terraform/placeholder.zip"

  source {
    filename = "burevestnik/main.py"
    content  = <<-EOT
      def handler(event, context):
          raise RuntimeError("placeholder — deploy via CI")
    EOT
  }
}

resource "aws_cloudwatch_log_group" "lambda" {
  name              = "/aws/lambda/burevestnik-prd"
  retention_in_days = 14
}

data "aws_iam_policy_document" "lambda_assume_role" {
  statement {
    sid     = "LambdaAssumeRole"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda_exec" {
  name               = "burevestnik-prd-lambda-exec"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "lambda_basic_execution" {
  role       = aws_iam_role.lambda_exec.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_iam_policy_document" "lambda_ssm_read" {
  statement {
    sid       = "ReadBurevestnikParameters"
    effect    = "Allow"
    actions   = ["ssm:GetParameters"]
    resources = ["arn:aws:ssm:${var.aws_region}:${data.aws_caller_identity.current.account_id}:parameter/burevestnik/prd/*"]
  }

  statement {
    sid       = "DecryptSSMParameters"
    effect    = "Allow"
    actions   = ["kms:Decrypt"]
    resources = [data.aws_kms_alias.ssm.target_key_arn]
  }
}

resource "aws_iam_role_policy" "lambda_ssm_read" {
  name   = "burevestnik-prd-ssm-read"
  role   = aws_iam_role.lambda_exec.id
  policy = data.aws_iam_policy_document.lambda_ssm_read.json
}

resource "aws_lambda_function" "burevestnik" {
  function_name = "burevestnik-prd"
  role          = aws_iam_role.lambda_exec.arn
  runtime       = "python3.12"
  architectures = ["arm64"]
  handler       = "burevestnik.main.handler"
  memory_size   = 2048
  timeout       = 120

  ephemeral_storage {
    size = 1024
  }

  filename         = data.archive_file.placeholder.output_path
  source_code_hash = data.archive_file.placeholder.output_base64sha256

  environment {
    variables = {
      FORECAST_TZ                  = "Australia/Melbourne"
      SSM_TELEGRAM_BOT_TOKEN_PARAM = var.ssm_token_param
      SSM_TELEGRAM_CHAT_ID_PARAM   = var.ssm_chat_id_param
    }
  }

  depends_on = [aws_cloudwatch_log_group.lambda]

  lifecycle {
    ignore_changes = [
      filename,
      source_code_hash,
      s3_bucket,
      s3_key,
      s3_object_version,
      layers,
    ]
  }
}

resource "aws_lambda_function_event_invoke_config" "burevestnik" {
  function_name          = aws_lambda_function.burevestnik.function_name
  maximum_retry_attempts = 0
}

data "aws_iam_policy_document" "scheduler_assume_role" {
  statement {
    sid     = "EventBridgeSchedulerAssumeRole"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "scheduler" {
  name               = "burevestnik-prd-scheduler"
  assume_role_policy = data.aws_iam_policy_document.scheduler_assume_role.json
}

data "aws_iam_policy_document" "scheduler_invoke_lambda" {
  statement {
    sid       = "InvokeBurevestnikLambda"
    effect    = "Allow"
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.burevestnik.arn]
  }
}

resource "aws_iam_role_policy" "scheduler_invoke_lambda" {
  name   = "burevestnik-prd-scheduler-invoke"
  role   = aws_iam_role.scheduler.id
  policy = data.aws_iam_policy_document.scheduler_invoke_lambda.json
}

resource "aws_scheduler_schedule" "forecast" {
  for_each = {
    morning = "cron(6 6 * * ? *)"
    evening = "cron(5 17 * * ? *)"
  }

  name                         = "burevestnik-prd-${each.key}"
  state                        = var.schedule_enabled ? "ENABLED" : "DISABLED"
  schedule_expression          = each.value
  schedule_expression_timezone = "Australia/Melbourne"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.burevestnik.arn
    role_arn = aws_iam_role.scheduler.arn

    retry_policy {
      maximum_retry_attempts       = 1
      maximum_event_age_in_seconds = 900
    }
  }
}

resource "aws_sns_topic" "alerts" {
  name = "burevestnik-prd-alerts"
}

resource "aws_sns_topic_subscription" "email" {
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

resource "aws_cloudwatch_metric_alarm" "lambda_errors" {
  alarm_name          = "burevestnik-prd-lambda-errors"
  alarm_description   = "Alert when burevestnik-prd Lambda logs one or more invocation errors."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]

  dimensions = {
    FunctionName = aws_lambda_function.burevestnik.function_name
  }
}
