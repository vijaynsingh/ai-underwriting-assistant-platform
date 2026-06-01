variable "cluster_name" {
  description = "EKS cluster name"
  type        = string
}

variable "kubernetes_version" {
  description = "EKS Kubernetes version"
  type        = string
}

variable "vpc_id" {
  description = "VPC ID (from network module)"
  type        = string
}

variable "private_subnet_ids" {
  description = "Private subnet IDs for EKS node groups (from network module)"
  type        = list(string)
}

variable "environment" {
  description = "Deployment environment"
  type        = string
}

variable "system_node_group" {
  description = "System node group config (CoreDNS, ALB controller, ESO)"
  type = object({
    instance_types = list(string)
    min_size       = number
    max_size       = number
    desired_size   = number
    disk_size_gb   = number
  })
}

variable "application_node_group" {
  description = "Application node group config (underwriting-api, agent, ingestion)"
  type = object({
    instance_types = list(string)
    min_size       = number
    max_size       = number
    desired_size   = number
    disk_size_gb   = number
  })
}

variable "eks_public_access_cidrs" {
  description = "CIDR blocks allowed to reach the EKS public API endpoint. Use [\"0.0.0.0/0\"] only in dev. Restrict to VPN/bastion CIDRs in staging and prod."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}
