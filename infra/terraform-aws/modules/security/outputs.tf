output "api_service_role_arn" {
  description = "IAM role ARN for underwriting-api service account"
  value       = aws_iam_role.api.arn
}

output "agent_service_role_arn" {
  description = "IAM role ARN for underwriting-agent service account"
  value       = aws_iam_role.agent.arn
}

output "ingestion_service_role_arn" {
  description = "IAM role ARN for document-ingestion service account"
  value       = aws_iam_role.ingestion.arn
}

output "external_secrets_role_arn" {
  description = "IAM role ARN for External Secrets Operator service account"
  value       = aws_iam_role.external_secrets.arn
}

output "alb_controller_role_arn" {
  description = "IAM role ARN for AWS Load Balancer Controller service account"
  value       = aws_iam_role.alb_controller.arn
}
