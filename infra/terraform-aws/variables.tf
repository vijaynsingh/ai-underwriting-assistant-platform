# ── Environment ───────────────────────────────────────────────────────────────

variable "environment" {
  description = "Deployment environment: dev | staging | prod"
  type        = string

  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "environment must be one of: dev, staging, prod"
  }
}

variable "aws_region" {
  description = "AWS region for all resources"
  type        = string
  default     = "us-east-1"
}

variable "aws_account_id" {
  description = "AWS account ID — used in IRSA trust policies and S3 state bucket naming"
  type        = string
}

# ── Networking ────────────────────────────────────────────────────────────────

variable "vpc_cidr" {
  description = "CIDR block for the VPC"
  type        = string
  default     = "10.0.0.0/16"
}

variable "availability_zones" {
  description = "List of AZs to use — typically 3 for HA, 2 for cost-optimised dev"
  type        = list(string)
  default     = ["us-east-1a", "us-east-1b", "us-east-1c"]
}

variable "single_nat_gateway" {
  description = "Use a single NAT Gateway across all AZs (true in dev to save ~$100/month per AZ)"
  type        = bool
  default     = false
}

variable "eks_public_access_cidrs" {
  description = "CIDR blocks allowed to reach the EKS public API endpoint. Restrict to VPN/corp IP ranges in prod. Open to 0.0.0.0/0 in dev only."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

# ── EKS ───────────────────────────────────────────────────────────────────────

variable "cluster_name" {
  description = "EKS cluster name — used as prefix for all related AWS resources"
  type        = string
}

variable "kubernetes_version" {
  description = "EKS Kubernetes version"
  type        = string
  default     = "1.30"
}

variable "system_node_group" {
  description = "Node group configuration for system workloads (CoreDNS, ALB controller, ESO)"
  type = object({
    instance_types = list(string)
    min_size       = number
    max_size       = number
    desired_size   = number
    disk_size_gb   = number
  })
  default = {
    instance_types = ["m6i.large"]
    min_size       = 2
    max_size       = 4
    desired_size   = 2
    disk_size_gb   = 50
  }
}

variable "application_node_group" {
  description = "Node group configuration for application workloads"
  type = object({
    instance_types = list(string)
    min_size       = number
    max_size       = number
    desired_size   = number
    disk_size_gb   = number
  })
  default = {
    instance_types = ["m6i.xlarge"]
    min_size       = 2
    max_size       = 10
    desired_size   = 3
    disk_size_gb   = 100
  }
}

# ── Database ──────────────────────────────────────────────────────────────────

variable "db_instance_class" {
  description = "RDS instance class for PostgreSQL"
  type        = string
  default     = "db.t3.medium"
}

variable "db_allocated_storage_gb" {
  description = "Initial allocated storage for RDS in GB"
  type        = number
  default     = 100
}

variable "db_multi_az" {
  description = "Enable RDS Multi-AZ for standby failover (required in prod)"
  type        = bool
  default     = false
}

variable "db_deletion_protection" {
  description = "Prevent accidental RDS deletion"
  type        = bool
  default     = true
}

# ── Redis ─────────────────────────────────────────────────────────────────────

variable "redis_node_type" {
  description = "ElastiCache node type"
  type        = string
  default     = "cache.t3.medium"
}

variable "redis_num_cache_nodes" {
  description = "Number of cache nodes (1 = single-node, >1 = cluster)"
  type        = number
  default     = 1
}

# ── Application ───────────────────────────────────────────────────────────────

variable "ecr_registry" {
  description = "ECR registry URL, e.g. 123456789012.dkr.ecr.us-east-1.amazonaws.com"
  type        = string
}

variable "image_tag" {
  description = "Docker image tag to deploy — set by CI from the git SHA"
  type        = string
  default     = "latest"
}
