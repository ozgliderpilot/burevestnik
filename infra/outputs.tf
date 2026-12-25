output "lambda_function_name" {
  description = "Name of the Burevestnik Lambda function."
  value       = aws_lambda_function.burevestnik.function_name
}

output "lambda_function_arn" {
  description = "ARN of the Burevestnik Lambda function."
  value       = aws_lambda_function.burevestnik.arn
}

output "sns_topic_arn" {
  description = "ARN of the SNS topic receiving Lambda error alerts."
  value       = aws_sns_topic.alerts.arn
}

output "schedule_names" {
  description = "Names of the EventBridge Scheduler schedules triggering the Lambda function."
  value       = { for k, s in aws_scheduler_schedule.forecast : k => s.name }
}
