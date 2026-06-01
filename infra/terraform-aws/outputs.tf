# ── Network outputs ───────────────────────────────────────────────────────────

output "vpc_id" {
  description = "VPC ID"
  value       = module.network.vpc_id
}

output "private_subnet_ids" {
  description = "Private subnet IDs (EKS nodes, RDS, Redis)"
  value       = module.network.private_subnet_ids
}

output "public_subnet_ids" {
  description = "Public subnet IDs (ALB)"
  value       = module.network.public_subnet_ids
}

# ── EKS outputs ───────────────────────────────────────────────────────────────

output "cluster_name" {
  description = "EKS cluster name — use in: aws eks update-kubeconfig --name <value>"
  value       = module.eks.cluster_name
}

output "cluster_endpoint" {
  description = "EKS API server endpoint"
  value       = module.eks.cluster_endpoint
  sensitive   = true
}

output "cluster_ca_certificate" {
  description = "Base64-encoded cluster CA certificate"
  value       = module.eks.cluster_ca_certificate
  sensitive   = true
}

output "oidc_provider_arn" {
  description = "OIDC provider ARN — referenced by IRSA role trust policies"
  value       = module.eks.oidc_provider_arn
}

# ── Security / IRSA outputs ───────────────────────────────────────────────────

output "api_service_role_arn" {
  description = "IAM role ARN for underwriting-api service account"
  value       = module.security.api_service_role_arn
}

output "agent_service_role_arn" {
  description = "IAM role ARN for underwriting-agent service account"
  value       = module.security.agent_service_role_arn
}

output "ingestion_service_role_arn" {
  description = "IAM role ARN for document-ingestion service account"
  value       = module.security.ingestion_service_role_arn
}

output "external_secrets_role_arn" {
  description = "IAM role ARN for External Secrets Operator service account"
  value       = module.security.external_secrets_role_arn
}

output "alb_controller_role_arn" {
  description = "IAM role ARN for AWS Load Balancer Controller service account"
  value       = module.security.alb_controller_role_arn
}

# ── Data outputs ──────────────────────────────────────────────────────────────

output "rds_endpoint" {
  description = "RDS PostgreSQL endpoint (host:port)"
  value       = module.data.rds_endpoint
  sensitive   = true
}

output "rds_secret_arn" {
  description = "Secrets Manager ARN for DB credentials"
  value       = module.data.rds_secret_arn
}

output "redis_endpoint" {
  description = "ElastiCache Redis primary endpoint"
  value       = module.data.redis_endpoint
  sensitive   = true
}

output "s3_documents_bucket" {
  description = "S3 bucket name for policy documents"
  value       = module.data.s3_documents_bucket
}

output "s3_audit_bucket" {
  description = "S3 bucket name for audit logs"
  value       = module.data.s3_audit_bucket
}

# ── Convenience: kubeconfig update command ────────────────────────────────────

output "kubeconfig_command" {
  description = "Run this to update your local kubeconfig"
  value       = "aws eks update-kubeconfig --region ${var.aws_region} --name ${module.eks.cluster_name}"
}
