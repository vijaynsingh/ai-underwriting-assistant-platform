output "rds_endpoint" {
  description = "RDS PostgreSQL endpoint (host:port)"
  value       = "${aws_db_instance.postgres.address}:${aws_db_instance.postgres.port}"
}

output "rds_secret_arn" {
  description = "Secrets Manager ARN for DB credentials"
  value       = aws_secretsmanager_secret.db.arn
}

output "redis_endpoint" {
  description = "ElastiCache Redis primary endpoint"
  value       = aws_elasticache_replication_group.redis.primary_endpoint_address
}

output "s3_documents_bucket" {
  description = "S3 documents bucket name"
  value       = aws_s3_bucket.documents.id
}

output "s3_documents_arn" {
  description = "S3 documents bucket ARN"
  value       = aws_s3_bucket.documents.arn
}

output "s3_audit_bucket" {
  description = "S3 audit bucket name"
  value       = aws_s3_bucket.audit.id
}

output "s3_audit_arn" {
  description = "S3 audit bucket ARN"
  value       = aws_s3_bucket.audit.arn
}
