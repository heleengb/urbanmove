terraform {
  required_version = ">= 1.6"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }

  # Estado local (terraform.tfstate, ignorado por git). En AWS Academy no hay una cuenta
  # estable donde guardar un backend remoto: la cuenta se recrea si se agota el presupuesto.
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      Project   = "urbanmove"
      ManagedBy = "terraform"
    }
  }
}
