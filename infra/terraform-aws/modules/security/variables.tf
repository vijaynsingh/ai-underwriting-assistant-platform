variable "cluster_name" {
  description = "EKS cluster name (from eks module)"
  type        = string
}

variable "oidc_provider_arn" {
  description = "OIDC provider ARN (from eks module)"
  type        = string
}

variable "oidc_provider_url" {
  description = "OIDC provider URL without https:// (from eks module)"
  type        = string
}

variable "environment" {
  description = "Deployment environment"
  type        = string
}

variable "aws_account_id" {
  description = "AWS account ID"
  type        = string
}

variable "aws_region" {
  description = "AWS region"
  type        = string
}

variable "s3_documents_arn" {
  description = "S3 documents bucket ARN (from data module)"
  type        = string
}

variable "s3_audit_arn" {
  description = "S3 audit bucket ARN (from data module)"
  type        = string
}

variable "db_secret_arn" {
  description = "Secrets Manager ARN for DB credentials (from data module)"
  type        = string
}
