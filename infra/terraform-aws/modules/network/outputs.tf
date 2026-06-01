output "vpc_id" {
  description = "VPC ID"
  value       = aws_vpc.main.id
}

output "public_subnet_ids" {
  description = "Public subnet IDs (one per AZ) — ALB subnets"
  value       = aws_subnet.public[*].id
}

output "private_subnet_ids" {
  description = "Private subnet IDs (one per AZ) — EKS node subnets"
  value       = aws_subnet.private[*].id
}

output "isolated_subnet_ids" {
  description = "Isolated subnet IDs (one per AZ) — RDS / ElastiCache subnets, no internet route"
  value       = aws_subnet.isolated[*].id
}

output "nat_gateway_ips" {
  description = "Elastic IPs attached to NAT Gateways — add these to external API allowlists"
  value       = aws_eip.nat[*].public_ip
}
