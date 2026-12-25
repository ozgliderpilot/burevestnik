variable "aws_region" {
  description = "AWS region for the Terraform state bucket and IAM resources."
  type        = string
  default     = "ap-southeast-2"
}

variable "github_repo" {
  description = "GitHub repository (owner/name) allowed to assume the deploy role via OIDC."
  type        = string
  default     = "ozgliderpilot/burevestnik"
}

variable "github_branch" {
  description = "GitHub branch allowed to assume the deploy role via OIDC."
  type        = string
  default     = "master"
}
