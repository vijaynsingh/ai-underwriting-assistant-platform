terraform {
  required_version = ">= 1.7"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.50"
    }
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "~> 2.30"
    }
    helm = {
      source  = "hashicorp/helm"
      version = "~> 2.13"
    }
    tls = {
      source  = "hashicorp/tls"
      version = "~> 4.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }

  # Values are injected via -backend-config flags in CI — nothing is hardcoded here.
  # See .github/workflows/infra-plan.yml for the exact init command.
  #
  # terraform init \
  #   -backend-config="bucket=${ORG}-tfstate-${AWS_ACCOUNT_ID}" \
  #   -backend-config="key=${ENVIRONMENT}/underwriting-platform.tfstate" \
  #   -backend-config="region=us-east-1" \
  #   -backend-config="encrypt=true" \
  #   -backend-config="dynamodb_table=terraform-state-locks" \
  #   -backend-config="kms_key_id=alias/terraform-state"
  #
  # One state file per environment (dev / staging / prod).
  # Do NOT use terraform workspaces — separate keys allow per-env IAM restrictions
  # so the prod-apply role cannot touch dev state and vice versa.
  backend "s3" {}
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      Project     = "underwriting-platform"
      Environment = var.environment
      ManagedBy   = "terraform"
    }
  }
}
