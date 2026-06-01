# Module execution order (Terraform resolves this via dependency graph, but the
# ordering here also reflects the dependency chain for readability):
#   network → eks → data → security

# ── Network ────────────────────────────────────────────────────────────────────
# Creates the VPC, subnets, NAT gateways, and route tables.
# All downstream modules receive IDs from this module's outputs.

module "network" {
  source = "./modules/network"

  vpc_cidr           = var.vpc_cidr
  environment        = var.environment
  aws_region         = var.aws_region
  availability_zones = var.availability_zones
  single_nat_gateway = var.single_nat_gateway
  cluster_name       = var.cluster_name
}

# ── EKS ────────────────────────────────────────────────────────────────────────
# Creates the EKS cluster, managed node groups, cluster IAM role,
# and the OIDC provider required for IRSA.

module "eks" {
  source = "./modules/eks"

  cluster_name              = var.cluster_name
  kubernetes_version        = var.kubernetes_version
  vpc_id                    = module.network.vpc_id
  private_subnet_ids        = module.network.private_subnet_ids
  environment               = var.environment
  system_node_group         = var.system_node_group
  application_node_group    = var.application_node_group
  eks_public_access_cidrs   = var.eks_public_access_cidrs
}

# ── Data ───────────────────────────────────────────────────────────────────────
# RDS PostgreSQL 16 with pgvector, ElastiCache Redis, and S3 buckets.
# Defined before security because security needs S3/RDS ARNs for IRSA policies.

module "data" {
  source = "./modules/data"

  vpc_id                 = module.network.vpc_id
  isolated_subnet_ids    = module.network.isolated_subnet_ids
  private_subnet_ids     = module.network.private_subnet_ids
  environment            = var.environment
  db_instance_class      = var.db_instance_class
  db_allocated_storage   = var.db_allocated_storage_gb
  db_multi_az            = var.db_multi_az
  db_deletion_protection = var.db_deletion_protection
  redis_node_type        = var.redis_node_type
  redis_num_cache_nodes  = var.redis_num_cache_nodes
  eks_security_group_id  = module.eks.cluster_security_group_id
}

# ── Security (IRSA) ────────────────────────────────────────────────────────────
# Creates IAM roles for each Kubernetes service account using IRSA.
# Depends on both eks (for OIDC provider) and data (for S3/RDS ARNs in policies).
# No EC2 instance profiles — pods authenticate to AWS via projected token volumes.

module "security" {
  source = "./modules/security"

  cluster_name       = module.eks.cluster_name
  oidc_provider_arn  = module.eks.oidc_provider_arn
  oidc_provider_url  = module.eks.oidc_provider_url
  environment        = var.environment
  aws_account_id     = var.aws_account_id
  aws_region         = var.aws_region
  s3_documents_arn   = module.data.s3_documents_arn
  s3_audit_arn       = module.data.s3_audit_arn
  db_secret_arn      = module.data.rds_secret_arn
}
