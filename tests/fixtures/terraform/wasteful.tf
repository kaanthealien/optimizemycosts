terraform {
  required_version = ">= 1.5"
}

# Over-provisioned GPU instance for an inference workload.
resource "aws_instance" "inference_gpu" {
  ami           = "ami-0abcdef1234567890"
  instance_type = "g5.xlarge"
  region        = "eu-central-1"

  root_block_device {
    volume_type = "gp2"
    volume_size = 100
  }

  ebs_block_device {
    device_name = "/dev/sdb"
    volume_type = "io1"
    volume_size = 200
  }
}

# Oversized compute instance.
resource "aws_instance" "web_worker" {
  ami           = "ami-0abcdef1234567890"
  instance_type = "c7i.4xl"
}

# Unnecessary always-on NAT gateway.
resource "aws_nat_gateway" "main_nat" {
  allocation_id = "eipalloc-0abcdef1234567890"
  subnet_id    = "subnet-0abcdef1234567890"
}

# Standalone suboptimal volume.
resource "aws_ebs_volume" "data_vol" {
  availability_zone = "eu-central-1a"
  size              = 500
  type              = "gp2"
}

# RDS instance with Multi-AZ, x86 db.t3 class, and gp2 storage.
resource "aws_db_instance" "app_db" {
  allocated_storage = 50
  engine            = "postgres"
  instance_class    = "db.t3.medium"
  multi_az          = true
  storage_type      = "gp2"
}

# Lambda function with default x86_64 architecture.
resource "aws_lambda_function" "api_handler" {
  function_name = "api_handler"
  runtime       = "python3.12"
  handler       = "index.handler"
}

# S3 bucket without lifecycle transition rules.
resource "aws_s3_bucket" "logs_bucket" {
  bucket = "company-app-logs"
}
