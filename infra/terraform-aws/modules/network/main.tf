# ── VPC ───────────────────────────────────────────────────────────────────────

locals {
  az_count = length(var.availability_zones)

  # Carve the VPC CIDR into equal /20 slices (4096 IPs each).
  # Order: public AZ-0..N, private AZ-0..N, isolated AZ-0..N
  public_cidrs   = [for i in range(local.az_count) : cidrsubnet(var.vpc_cidr, 4, i)]
  private_cidrs  = [for i in range(local.az_count) : cidrsubnet(var.vpc_cidr, 4, i + local.az_count)]
  isolated_cidrs = [for i in range(local.az_count) : cidrsubnet(var.vpc_cidr, 4, i + local.az_count * 2)]

  # When single_nat_gateway=true, only the first EIP / NAT is created.
  nat_count = var.single_nat_gateway ? 1 : local.az_count
}

resource "aws_vpc" "main" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true   # Required for EKS node → API server communication

  tags = {
    Name = "underwriting-${var.environment}"
  }
}

# ── Internet Gateway ──────────────────────────────────────────────────────────

resource "aws_internet_gateway" "main" {
  vpc_id = aws_vpc.main.id

  tags = {
    Name = "underwriting-${var.environment}-igw"
  }
}

# ── Public Subnets (ALB lives here) ───────────────────────────────────────────
# Tagged so the AWS LB Controller can discover them for external ALBs.

resource "aws_subnet" "public" {
  count             = local.az_count
  vpc_id            = aws_vpc.main.id
  cidr_block        = local.public_cidrs[count.index]
  availability_zone = var.availability_zones[count.index]

  map_public_ip_on_launch = true

  tags = {
    Name                                          = "underwriting-${var.environment}-public-${var.availability_zones[count.index]}"
    "kubernetes.io/cluster/${var.cluster_name}"   = "shared"
    "kubernetes.io/role/elb"                      = "1"
  }
}

# ── Private Subnets (EKS nodes, pods) ─────────────────────────────────────────
# Tagged so the ALB Controller can discover them for internal ALBs and
# so EKS knows which subnets to use for node groups.

resource "aws_subnet" "private" {
  count             = local.az_count
  vpc_id            = aws_vpc.main.id
  cidr_block        = local.private_cidrs[count.index]
  availability_zone = var.availability_zones[count.index]

  tags = {
    Name                                          = "underwriting-${var.environment}-private-${var.availability_zones[count.index]}"
    "kubernetes.io/cluster/${var.cluster_name}"   = "shared"
    "kubernetes.io/role/internal-elb"             = "1"
  }
}

# ── Isolated Subnets (RDS, ElastiCache — no internet route in or out) ─────────

resource "aws_subnet" "isolated" {
  count             = local.az_count
  vpc_id            = aws_vpc.main.id
  cidr_block        = local.isolated_cidrs[count.index]
  availability_zone = var.availability_zones[count.index]

  tags = {
    Name = "underwriting-${var.environment}-isolated-${var.availability_zones[count.index]}"
  }
}

# ── NAT Gateways ──────────────────────────────────────────────────────────────
# Each NAT gateway needs an Elastic IP. In prod we have one per AZ so an AZ
# failure does not break outbound internet access for pods in surviving AZs.
# In dev a single NAT is sufficient and saves ~$100/month per avoided AZ.

resource "aws_eip" "nat" {
  count  = local.nat_count
  domain = "vpc"

  tags = {
    Name = "underwriting-${var.environment}-nat-${count.index}"
  }

  depends_on = [aws_internet_gateway.main]
}

resource "aws_nat_gateway" "main" {
  count         = local.nat_count
  allocation_id = aws_eip.nat[count.index].id
  subnet_id     = aws_subnet.public[count.index].id

  tags = {
    Name = "underwriting-${var.environment}-nat-${count.index}"
  }

  depends_on = [aws_internet_gateway.main]
}

# ── Route Tables ──────────────────────────────────────────────────────────────

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.main.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.main.id
  }

  tags = {
    Name = "underwriting-${var.environment}-public-rt"
  }
}

resource "aws_route_table_association" "public" {
  count          = local.az_count
  subnet_id      = aws_subnet.public[count.index].id
  route_table_id = aws_route_table.public.id
}

# Private subnets route 0.0.0.0/0 through the NAT gateway.
# When single_nat_gateway=true, all private subnets use NAT index 0.

resource "aws_route_table" "private" {
  count  = local.az_count
  vpc_id = aws_vpc.main.id

  route {
    cidr_block     = "0.0.0.0/0"
    nat_gateway_id = var.single_nat_gateway ? aws_nat_gateway.main[0].id : aws_nat_gateway.main[count.index].id
  }

  tags = {
    Name = "underwriting-${var.environment}-private-rt-${var.availability_zones[count.index]}"
  }
}

resource "aws_route_table_association" "private" {
  count          = local.az_count
  subnet_id      = aws_subnet.private[count.index].id
  route_table_id = aws_route_table.private[count.index].id
}

# Isolated subnets have no default route — RDS and Redis cannot reach the internet.

resource "aws_route_table" "isolated" {
  vpc_id = aws_vpc.main.id

  tags = {
    Name = "underwriting-${var.environment}-isolated-rt"
  }
}

resource "aws_route_table_association" "isolated" {
  count          = local.az_count
  subnet_id      = aws_subnet.isolated[count.index].id
  route_table_id = aws_route_table.isolated.id
}
