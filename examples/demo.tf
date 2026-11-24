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
