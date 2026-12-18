# --------------------------------------------------
# Regional EFS recording spool
# --------------------------------------------------

data "aws_subnet" "private" {
  for_each = toset(module.vpc.private_subnets)
  id       = each.value
}

resource "aws_security_group" "efs_spool" {
  name        = "radio-platform-efs-spool"
  description = "Allow EKS worker nodes to mount the recording spool"
  vpc_id      = module.vpc.vpc_id

  ingress {
    description     = "NFS from EKS worker nodes"
    from_port       = 2049
    to_port         = 2049
    protocol        = "tcp"
    security_groups = [module.eks.node_security_group_id]
  }

  egress {
    description = "Allow required outbound traffic"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name = "radio-platform-efs-spool"
  }
}

resource "aws_efs_file_system" "spool" {
  creation_token = "radio-platform-recording-spool"
  encrypted      = true

  lifecycle_policy {
    transition_to_ia = "AFTER_30_DAYS"
  }

  tags = {
    Name      = "radio-platform-recording-spool"
    ManagedBy = "Terraform"
  }
}

# EFS permits one mount target per AZ. This map deduplicates subnets
# that happen to be in the same AZ.
resource "aws_efs_mount_target" "spool" {
  for_each = {
    for subnet_id, subnet in data.aws_subnet.private :
    subnet.availability_zone => subnet_id
  }

  file_system_id  = aws_efs_file_system.spool.id
  subnet_id       = each.value
  security_groups = [aws_security_group.efs_spool.id]
}

resource "aws_efs_access_point" "spool" {
  file_system_id = aws_efs_file_system.spool.id

  root_directory {
    path = "/radio-platform-spool"

    creation_info {
      owner_uid   = 1000
      owner_gid   = 1000
      permissions = "0770"
    }
  }

  posix_user {
    uid = 1000
    gid = 1000
  }

  tags = {
    Name      = "radio-platform-spool"
    ManagedBy = "Terraform"
  }

  depends_on = [aws_efs_mount_target.spool]
}