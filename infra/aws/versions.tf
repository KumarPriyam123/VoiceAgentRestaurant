terraform {
  required_version = "~> 1.17.3"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.75.0"
    }
  }

  # Bucket and region come from scripts/aws-setup.sh (-backend-config).
  backend "s3" {
    key          = "orderbol/terraform.tfstate"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = var.region

  default_tags {
    tags = { Project = var.name }
  }
}
