# Look up the configured AWS region so the endpoint uses the matching
# regional S3 service name.
data "aws_region" "current" {}

# Limit this endpoint to the S3 operations needed to upload recordings.
# This policy does not grant the worker permission; the worker's IAM role
# must also allow these actions.
data "aws_iam_policy_document" "s3_gateway_endpoint" {
  # Multipart uploads may be used for larger recording objects.
  statement {
    sid    = "AllowRecordingMultipartUploadListing"
    effect = "Allow"

    principals {
      type        = "AWS"
      identifiers = ["*"]
    }

    actions = [
      "s3:ListBucketMultipartUploads",
    ]

    resources = [
      aws_s3_bucket.recordings.arn,
    ]
  }

  statement {
    sid    = "AllowRecordingObjectUploads"
    effect = "Allow"

    principals {
      type        = "AWS"
      identifiers = ["*"]
    }

    actions = [
      "s3:PutObject",
      "s3:AbortMultipartUpload",
      "s3:ListMultipartUploadParts",
    ]

    # Object-level S3 permissions must use object ARNs.
    resources = [
      "${aws_s3_bucket.recordings.arn}/*",
    ]
  }
}

# Add the S3 Gateway Endpoint to the worker VPC and its private route tables.
# AWS manages the S3 routes in these route tables; do not add a manual route.
# Attach the S3 Gateway Endpoint to the existing VPC module's private
# route tables. The VPC module manages those resources.
resource "aws_vpc_endpoint" "s3" {
  vpc_id       = module.vpc.vpc_id
  service_name = "com.amazonaws.${data.aws_region.current.region}.s3"

  vpc_endpoint_type = "Gateway"

  # These are the private route table IDs created by module "vpc".
  route_table_ids = module.vpc.private_route_table_ids

  policy = data.aws_iam_policy_document.s3_gateway_endpoint.json

  tags = {
    Name      = "radio-recordings-s3-gateway"
    ManagedBy = "Terraform"
  }
}