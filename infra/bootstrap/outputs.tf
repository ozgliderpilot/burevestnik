output "state_bucket_name" {
  description = "Name of the S3 bucket storing Terraform state and deployment artifacts."
  value       = aws_s3_bucket.tfstate.bucket
}

output "github_deploy_role_arn" {
  description = "ARN of the IAM role assumed by GitHub Actions via OIDC for Lambda deployments."
  value       = aws_iam_role.github_deploy.arn
}

output "aws_region" {
  description = "AWS region where bootstrap resources were provisioned."
  value       = var.aws_region
}
