# ── IRSA Helper: trust policy factory ────────────────────────────────────────
# Every IRSA role uses the same trust policy structure — only the
# namespace/service-account subject differs.

locals {
  namespace = "underwriting"

  # Constructs the OIDC sub claim: system:serviceaccount:<namespace>:<sa_name>
  irsa_trust = { for sa in ["underwriting-api", "underwriting-agent", "document-ingestion"] :
    sa => jsonencode({
      Version = "2012-10-17"
      Statement = [{
        Effect = "Allow"
        Principal = {
          Federated = var.oidc_provider_arn
        }
        Action = "sts:AssumeRoleWithWebIdentity"
        Condition = {
          StringEquals = {
            "${var.oidc_provider_url}:sub" = "system:serviceaccount:${local.namespace}:${sa}"
            "${var.oidc_provider_url}:aud" = "sts.amazonaws.com"
          }
        }
      }]
    })
  }
}

# ── underwriting-api IRSA ────────────────────────────────────────────────────
# Needs: Secrets Manager (own prefix), KMS decrypt

resource "aws_iam_role" "api" {
  name               = "${var.cluster_name}-api-role"
  assume_role_policy = local.irsa_trust["underwriting-api"]
}

resource "aws_iam_policy" "api" {
  name        = "${var.cluster_name}-api-policy"
  description = "underwriting-api pod permissions"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "SecretsManager"
        Effect = "Allow"
        Action = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
        Resource = [
          "arn:aws:secretsmanager:${var.aws_region}:${var.aws_account_id}:secret:${var.environment}/underwriting-api/*",
          var.db_secret_arn,
        ]
      },
      {
        Sid      = "KMSDecrypt"
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource = "*"
        Condition = {
          StringLike = {
            "kms:ViaService" = "secretsmanager.${var.aws_region}.amazonaws.com"
          }
        }
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "api" {
  role       = aws_iam_role.api.name
  policy_arn = aws_iam_policy.api.arn
}

# ── underwriting-agent IRSA ───────────────────────────────────────────────────
# Needs: Secrets Manager (own prefix + DB), S3 read on documents bucket, KMS decrypt

resource "aws_iam_role" "agent" {
  name               = "${var.cluster_name}-agent-role"
  assume_role_policy = local.irsa_trust["underwriting-agent"]
}

resource "aws_iam_policy" "agent" {
  name        = "${var.cluster_name}-agent-policy"
  description = "underwriting-agent pod permissions"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "SecretsManager"
        Effect = "Allow"
        Action = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
        Resource = [
          "arn:aws:secretsmanager:${var.aws_region}:${var.aws_account_id}:secret:${var.environment}/underwriting-agent/*",
          var.db_secret_arn,
        ]
      },
      {
        Sid      = "S3DocumentsRead"
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:HeadObject"]
        Resource = "${var.s3_documents_arn}/*"
      },
      {
        Sid    = "KMSDecrypt"
        Effect = "Allow"
        Action = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource = "*"
        Condition = {
          StringLike = {
            "kms:ViaService" = "secretsmanager.${var.aws_region}.amazonaws.com"
          }
        }
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "agent" {
  role       = aws_iam_role.agent.name
  policy_arn = aws_iam_policy.agent.arn
}

# ── document-ingestion IRSA ───────────────────────────────────────────────────
# Needs: Secrets Manager, S3 read+write on documents bucket, S3 write on audit bucket

resource "aws_iam_role" "ingestion" {
  name               = "${var.cluster_name}-ingestion-role"
  assume_role_policy = local.irsa_trust["document-ingestion"]
}

resource "aws_iam_policy" "ingestion" {
  name        = "${var.cluster_name}-ingestion-policy"
  description = "document-ingestion pod permissions"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "SecretsManager"
        Effect = "Allow"
        Action = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
        Resource = [
          "arn:aws:secretsmanager:${var.aws_region}:${var.aws_account_id}:secret:${var.environment}/document-ingestion/*",
          var.db_secret_arn,
        ]
      },
      {
        Sid    = "S3DocumentsReadWrite"
        Effect = "Allow"
        Action = ["s3:GetObject", "s3:PutObject", "s3:HeadObject", "s3:DeleteObject"]
        Resource = "${var.s3_documents_arn}/*"
      },
      {
        Sid      = "S3AuditWrite"
        Effect   = "Allow"
        Action   = ["s3:PutObject"]
        Resource = "${var.s3_audit_arn}/*"
      },
      {
        Sid    = "KMSDecrypt"
        Effect = "Allow"
        Action = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource = "*"
        Condition = {
          StringLike = {
            "kms:ViaService" = "secretsmanager.${var.aws_region}.amazonaws.com"
          }
        }
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "ingestion" {
  role       = aws_iam_role.ingestion.name
  policy_arn = aws_iam_policy.ingestion.arn
}

# ── External Secrets Operator IRSA ────────────────────────────────────────────
# ESO polls Secrets Manager to sync secrets into K8s Secret objects.
# Trust scoped to the ESO service account in the external-secrets namespace.

resource "aws_iam_role" "external_secrets" {
  name = "${var.cluster_name}-external-secrets-role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Principal = {
        Federated = var.oidc_provider_arn
      }
      Action = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "${var.oidc_provider_url}:sub" = "system:serviceaccount:external-secrets:external-secrets"
          "${var.oidc_provider_url}:aud" = "sts.amazonaws.com"
        }
      }
    }]
  })
}

resource "aws_iam_policy" "external_secrets" {
  name        = "${var.cluster_name}-external-secrets-policy"
  description = "External Secrets Operator permissions — scoped to environment prefix"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "SecretsManagerRead"
        Effect = "Allow"
        Action = [
          "secretsmanager:GetSecretValue",
          "secretsmanager:DescribeSecret",
          "secretsmanager:ListSecretVersionIds",
        ]
        Resource = "arn:aws:secretsmanager:${var.aws_region}:${var.aws_account_id}:secret:${var.environment}/*"
      },
      {
        Sid    = "SecretsManagerList"
        Effect = "Allow"
        Action = ["secretsmanager:ListSecrets"]
        Resource = "*"
        Condition = {
          StringLike = {
            "secretsmanager:ResourceTag/Environment" = var.environment
          }
        }
      },
      {
        Sid      = "KMSDecrypt"
        Effect   = "Allow"
        Action   = ["kms:Decrypt"]
        Resource = "*"
        Condition = {
          StringLike = {
            "kms:ViaService" = "secretsmanager.${var.aws_region}.amazonaws.com"
          }
        }
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "external_secrets" {
  role       = aws_iam_role.external_secrets.name
  policy_arn = aws_iam_policy.external_secrets.arn
}

# ── AWS Load Balancer Controller IRSA ─────────────────────────────────────────
# The ALB controller creates and manages Application Load Balancers on behalf
# of Kubernetes Ingress resources. The AWS-managed policy covers all required EC2
# and ELB API permissions.

resource "aws_iam_role" "alb_controller" {
  name = "${var.cluster_name}-alb-controller-role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Principal = {
        Federated = var.oidc_provider_arn
      }
      Action = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "${var.oidc_provider_url}:sub" = "system:serviceaccount:kube-system:aws-load-balancer-controller"
          "${var.oidc_provider_url}:aud" = "sts.amazonaws.com"
        }
      }
    }]
  })
}

# The ALB Controller IAM policy is large and maintained by AWS.
# Download it from: https://raw.githubusercontent.com/kubernetes-sigs/aws-load-balancer-controller/main/docs/install/iam_policy.json
# and create a local managed policy, or reference the data source pattern below.

data "aws_iam_policy_document" "alb_controller_inline" {
  # Minimal statement to allow IAM policy attachment — the full policy
  # should be loaded from the AWS-published JSON file in a real deployment.
  statement {
    effect    = "Allow"
    actions   = ["elasticloadbalancing:*", "ec2:Describe*", "ec2:CreateSecurityGroup", "ec2:AuthorizeSecurityGroupIngress", "ec2:RevokeSecurityGroupIngress", "ec2:DeleteSecurityGroup", "acm:ListCertificates", "acm:DescribeCertificate", "iam:CreateServiceLinkedRole", "wafv2:*", "shield:*", "cognito-idp:DescribeUserPoolClient", "tag:GetResources"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "alb_controller_inline" {
  name   = "alb-controller-inline"
  role   = aws_iam_role.alb_controller.id
  policy = data.aws_iam_policy_document.alb_controller_inline.json
}
