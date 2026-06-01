# ── Random DB password (stored immediately in Secrets Manager) ────────────────

resource "random_password" "db" {
  length           = 32
  special          = true
  override_special = "!#$%&*()-_=+[]{}<>:?"
}

# ── Secrets Manager: DB credentials ──────────────────────────────────────────
# The password is generated once by Terraform and stored in Secrets Manager.
# After initial creation, rotation is handled by the AWS-managed Lambda rotation
# function (not by Terraform) so re-running `terraform apply` never touches the
# live password.

resource "aws_secretsmanager_secret" "db" {
  name                    = "${var.environment}/underwriting/db-credentials"
  description             = "PostgreSQL credentials for underwriting platform — ${var.environment}"
  recovery_window_in_days = var.environment == "prod" ? 30 : 7
}

resource "aws_secretsmanager_secret_version" "db" {
  secret_id = aws_secretsmanager_secret.db.id
  secret_string = jsonencode({
    username = "underwriting"
    password = random_password.db.result
    engine   = "postgres"
    host     = aws_db_instance.postgres.address
    port     = 5432
    dbname   = "underwriting"
    # Pre-assembled connection strings consumed directly by app services via ExternalSecret.
    # The async driver (asyncpg) requires postgresql+asyncpg://; the sync driver (psycopg2)
    # used by Alembic migrations requires postgresql://.
    connection_string      = "postgresql+asyncpg://underwriting:${random_password.db.result}@${aws_db_instance.postgres.address}:5432/underwriting"
    alembic_connection_string = "postgresql://underwriting:${random_password.db.result}@${aws_db_instance.postgres.address}:5432/underwriting"
  })

  # Ignore future changes — password rotation is handled by the AWS Lambda rotation
  # function. Re-running terraform apply must not overwrite a rotated password.
  lifecycle {
    ignore_changes = [secret_string]
  }

  # Must wait for the RDS instance to exist so the endpoint is available.
  depends_on = [aws_db_instance.postgres]
}

# ── Security Groups ───────────────────────────────────────────────────────────

resource "aws_security_group" "rds" {
  name        = "underwriting-${var.environment}-rds-sg"
  description = "Allow PostgreSQL from EKS nodes only"
  vpc_id      = var.vpc_id

  ingress {
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [var.eks_security_group_id]
    description     = "PostgreSQL from EKS cluster SG"
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name = "underwriting-${var.environment}-rds-sg"
  }
}

resource "aws_security_group" "redis" {
  name        = "underwriting-${var.environment}-redis-sg"
  description = "Allow Redis from EKS nodes only"
  vpc_id      = var.vpc_id

  ingress {
    from_port       = 6379
    to_port         = 6379
    protocol        = "tcp"
    security_groups = [var.eks_security_group_id]
    description     = "Redis from EKS cluster SG"
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name = "underwriting-${var.environment}-redis-sg"
  }
}

# ── RDS PostgreSQL ────────────────────────────────────────────────────────────
# PostgreSQL 16 with pgvector support.
# The `vector` extension is installed via the Alembic migration already in the
# codebase — RDS does not require a custom parameter group to enable pgvector
# on PostgreSQL 16 (it ships as part of the pgvector RDS extension).

resource "aws_db_subnet_group" "main" {
  name       = "underwriting-${var.environment}-db-subnet"
  subnet_ids = var.isolated_subnet_ids

  tags = {
    Name = "underwriting-${var.environment}-db-subnet"
  }
}

resource "aws_db_instance" "postgres" {
  identifier = "underwriting-${var.environment}"

  engine               = "postgres"
  engine_version       = "16.3"
  instance_class       = var.db_instance_class
  allocated_storage    = var.db_allocated_storage
  max_allocated_storage = var.db_allocated_storage * 3   # Autoscaling up to 3× initial

  db_name  = "underwriting"
  username = "underwriting"
  password = random_password.db.result

  db_subnet_group_name   = aws_db_subnet_group.main.name
  vpc_security_group_ids = [aws_security_group.rds.id]
  publicly_accessible    = false

  multi_az               = var.db_multi_az
  deletion_protection    = var.db_deletion_protection
  skip_final_snapshot    = !var.db_deletion_protection
  final_snapshot_identifier = var.db_deletion_protection ? "underwriting-${var.environment}-final-${formatdate("YYYY-MM-DD", timestamp())}" : null

  backup_retention_period = var.environment == "prod" ? 30 : 7
  backup_window           = "03:00-04:00"
  maintenance_window      = "sun:04:00-sun:05:00"

  # Enable enhanced monitoring (CloudWatch metrics every 60s)
  monitoring_interval = 60
  monitoring_role_arn = aws_iam_role.rds_enhanced_monitoring.arn

  # Enable Performance Insights for query analysis
  performance_insights_enabled = true
  performance_insights_retention_period = var.environment == "prod" ? 731 : 7

  enabled_cloudwatch_logs_exports = ["postgresql", "upgrade"]

  # Connection pool settings are handled at the application layer (SQLAlchemy).
  # pool_pre_ping=True and pool_recycle=3600 are set in all services.

  tags = {
    Name = "underwriting-${var.environment}"
  }

  lifecycle {
    # Password is rotated by Secrets Manager — ignore Terraform drift.
    ignore_changes = [password]
  }
}

resource "aws_iam_role" "rds_enhanced_monitoring" {
  name = "underwriting-${var.environment}-rds-monitoring"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "monitoring.rds.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "rds_enhanced_monitoring" {
  role       = aws_iam_role.rds_enhanced_monitoring.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonRDSEnhancedMonitoringRole"
}

# ── ElastiCache Redis ─────────────────────────────────────────────────────────
# Used for the task queue (Redis list LPUSH/BRPOP pattern) and LangGraph
# checkpointing. A replication group supports single-node (dev) and
# multi-node (prod) config via the same resource type.

resource "aws_elasticache_subnet_group" "main" {
  name       = "underwriting-${var.environment}-redis-subnet"
  subnet_ids = var.isolated_subnet_ids

  tags = {
    Name = "underwriting-${var.environment}-redis-subnet"
  }
}

resource "aws_elasticache_replication_group" "redis" {
  replication_group_id = "underwriting-${var.environment}"
  description          = "Underwriting platform task queue and checkpoint store — ${var.environment}"

  node_type            = var.redis_node_type
  num_cache_clusters   = var.redis_num_cache_nodes
  port                 = 6379

  subnet_group_name  = aws_elasticache_subnet_group.main.name
  security_group_ids = [aws_security_group.redis.id]

  at_rest_encryption_enabled  = true
  transit_encryption_enabled  = true   # Requires REDISS:// URL in app config
  transit_encryption_mode     = "required"

  automatic_failover_enabled  = var.redis_num_cache_nodes > 1
  multi_az_enabled            = var.redis_num_cache_nodes > 1

  # Snapshot for disaster recovery (not backup — Redis is ephemeral task data)
  snapshot_retention_limit = var.environment == "prod" ? 1 : 0
  snapshot_window          = "05:00-06:00"

  apply_immediately = var.environment != "prod"

  log_delivery_configuration {
    destination      = aws_cloudwatch_log_group.redis.name
    destination_type = "cloudwatch-logs"
    log_format       = "json"
    log_type         = "slow-log"
  }

  tags = {
    Name = "underwriting-${var.environment}-redis"
  }
}

resource "aws_cloudwatch_log_group" "redis" {
  name              = "/underwriting/${var.environment}/redis/slow-log"
  retention_in_days = 30
}

# ── S3 Buckets ────────────────────────────────────────────────────────────────

resource "aws_s3_bucket" "documents" {
  bucket = "underwriting-documents-${var.environment}-${data.aws_caller_identity.current.account_id}"

  tags = {
    Name    = "underwriting-documents-${var.environment}"
    Purpose = "policy-documents"
  }
}

resource "aws_s3_bucket" "audit" {
  bucket = "underwriting-audit-${var.environment}-${data.aws_caller_identity.current.account_id}"

  tags = {
    Name    = "underwriting-audit-${var.environment}"
    Purpose = "audit-logs"
  }
}

data "aws_caller_identity" "current" {}

resource "aws_s3_bucket_versioning" "documents" {
  bucket = aws_s3_bucket.documents.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_versioning" "audit" {
  bucket = aws_s3_bucket.audit.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "documents" {
  bucket = aws_s3_bucket.documents.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "aws:kms"
    }
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "audit" {
  bucket = aws_s3_bucket.audit.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "aws:kms"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "documents" {
  bucket                  = aws_s3_bucket.documents.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_public_access_block" "audit" {
  bucket                  = aws_s3_bucket.audit.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}
