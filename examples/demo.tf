provider "aws" {
  region = "eu-central-1"
}

resource "aws_instance" "web_server" {
  ami           = "ami-0abcdef1234567890"
  instance_type = "t3.medium"

  root_block_device {
    volume_type = "gp2"
    volume_size = 50
  }
}

resource "aws_db_instance" "app_database" {
  allocated_storage = 100
  engine            = "postgres"
  instance_class    = "db.t3.medium"
  storage_type      = "gp2"
}

resource "aws_ebs_volume" "data" {
  availability_zone = "eu-central-1a"
  type              = "gp2"
  size              = 200
}

resource "aws_nat_gateway" "public" {
  allocation_id = "eipalloc-0123456789abcdef0"
  subnet_id     = "subnet-0123456789abcdef0"
}

resource "aws_elasticache_cluster" "sessions" {
  cluster_id      = "sessions"
  engine          = "redis"
  node_type       = "cache.t3.micro"
  num_cache_nodes = 2
}

resource "aws_dynamodb_table" "orders" {
  name           = "orders"
  read_capacity  = 20
  write_capacity = 10
}

resource "aws_cloudwatch_log_group" "app" {
  name = "/app/api"
}

resource "aws_iam_role" "app_role" {
  name               = "app-runtime-role"
  assume_role_policy = "{}"
}
