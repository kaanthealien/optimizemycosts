variable "region" {}
variable "instance_type" {}
variable "subnet_count" {}

provider "aws" {
  region = var.region
}

resource "aws_instance" "server" {
  instance_type = var.instance_type
}

resource "aws_subnet" "dynamic" {
  count = var.subnet_count
}

resource "aws_cloudwatch_log_group" "logs" {}

resource "aws_ecs_service" "app" {}

resource "aws_vpc" "network" {}
