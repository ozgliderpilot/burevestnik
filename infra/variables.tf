variable "aws_region" {
  description = "AWS region where Burevestnik production resources are provisioned."
  type        = string
  default     = "ap-southeast-2"
}

variable "alert_email" {
  description = "Email address subscribed to the SNS topic for Lambda error alerts. Provide via gitignored infra/terraform.tfvars."
  type        = string
  sensitive   = true
}

variable "schedule_enabled" {
  description = "Whether the morning and evening EventBridge Scheduler schedules are enabled."
  type        = bool
  default     = false
}

variable "ssm_token_param" {
  description = "SSM Parameter Store path for the Telegram bot token."
  type        = string
  default     = "/burevestnik/prd/telegram-bot-token"
}

variable "ssm_chat_id_param" {
  description = "SSM Parameter Store path for the Telegram chat ID."
  type        = string
  default     = "/burevestnik/prd/telegram-chat-id"
}
