variable "vpc_id" {
  description = "VPC ID (from network module)"
  type        = string
}

variable "isolated_subnet_ids" {
  description = "Isolated subnet IDs for RDS and ElastiCache (no internet route)"
  type        = list(string)
}

variable "private_subnet_ids" {
  description = "Private subnet IDs (used for S3 VPC endpoint routes)"
  type        = list(string)
}

variable "environment" {
  description = "Deployment environment"
  type        = string
}

variable "db_instance_class" {
  description = "RDS instance class"
  type        = string
}

variable "db_allocated_storage" {
  description = "Initial RDS storage in GB"
  type        = number
}

variable "db_multi_az" {
  description = "Enable RDS Multi-AZ"
  type        = bool
}

variable "db_deletion_protection" {
  description = "Prevent accidental RDS deletion"
  type        = bool
}

variable "redis_node_type" {
  description = "ElastiCache Redis node type"
  type        = string
}

variable "redis_num_cache_nodes" {
  description = "Number of ElastiCache Redis nodes"
  type        = number
}

variable "eks_security_group_id" {
  description = "EKS cluster security group ID — allowed to connect to RDS and Redis"
  type        = string
}
