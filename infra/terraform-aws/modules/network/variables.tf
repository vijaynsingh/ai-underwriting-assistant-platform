variable "vpc_cidr" {
  description = "CIDR block for the VPC"
  type        = string
}

variable "environment" {
  description = "Deployment environment"
  type        = string
}

variable "aws_region" {
  description = "AWS region"
  type        = string
}

variable "availability_zones" {
  description = "List of AZs to distribute subnets across"
  type        = list(string)
}

variable "single_nat_gateway" {
  description = "Use a single NAT Gateway for all private subnets (cost optimisation for non-prod)"
  type        = bool
  default     = false
}

variable "cluster_name" {
  description = "EKS cluster name — added as tag so the ALB controller can discover subnets"
  type        = string
}
