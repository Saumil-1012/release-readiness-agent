terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75" # first checked version with aws_bedrockagentcore_agent_runtime platform_version
    }
  }
  # State stays on this machine (infra/terraform.tfstate, git-ignored). One person, one demo stack.
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      Project   = var.project
      ManagedBy = "terraform"
    }
  }
}

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  account = data.aws_caller_identity.current.account_id
  name    = var.project
}
