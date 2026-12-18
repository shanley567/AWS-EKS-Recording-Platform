output "aws_region" {
  description = "AWS region where the infrastructure is deployed"
  value       = var.aws_region
}

output "bucket_name" {
  description = "Name of the S3 recordings bucket"
  value       = aws_s3_bucket.recordings.bucket
}

output "bucket_arn" {
  description = "ARN of the S3 recordings bucket"
  value       = aws_s3_bucket.recordings.arn
}

output "bucket_regional_domain_name" {
  description = "Regional domain name of the S3 recordings bucket"
  value       = aws_s3_bucket.recordings.bucket_regional_domain_name
}

output "ecr_repository_name" {
  description = "Name of the generator ECR repository"
  value       = aws_ecr_repository.generator.name
}

output "ecr_repository_arn" {
  description = "ARN of the generator ECR repository"
  value       = aws_ecr_repository.generator.arn
}

output "ecr_repository_url" {
  description = "URL of the generator ECR repository"
  value       = aws_ecr_repository.generator.repository_url
}

output "cluster_name" {
  description = "Name of the EKS cluster"
  value       = module.eks.cluster_name
}

output "cluster_endpoint" {
  description = "API endpoint of the EKS cluster"
  value       = module.eks.cluster_endpoint
}

output "vpc_id" {
  description = "ID of the VPC hosting the EKS cluster"
  value       = module.vpc.vpc_id
}

output "private_subnet_ids" {
  description = "IDs of the private subnets used by the EKS cluster"
  value       = module.vpc.private_subnets
}

output "generator_iam_role_arn" {
  description = "ARN of the IAM role assumed by the generator through IRSA"
  value       = aws_iam_role.generator.arn
}

output "eks_oidc_provider_arn" {
  description = "ARN of the EKS OIDC provider used for IRSA"
  value       = module.eks.oidc_provider_arn
}

output "spool_efs_file_system_id" {
  description = "Regional EFS filesystem for the recording spool"
  value       = aws_efs_file_system.spool.id
}

output "spool_efs_access_point_id" {
  description = "EFS access point for the recording spool"
  value       = aws_efs_access_point.spool.id
}