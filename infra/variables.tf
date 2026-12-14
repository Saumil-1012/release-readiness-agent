variable "region" {
  description = "AWS region. AgentCore Runtime and Nova 2 Lite were checked in eu-north-1."
  type        = string
  default     = "eu-north-1"
}

variable "project" {
  description = "Name prefix and Project tag for every resource."
  type        = string
  default     = "rra"
}

variable "deploy_runtime" {
  description = "Step 1 (false): network, buckets, registries, roles. Step 2 (true, after images are pushed): ECS task definition and the AgentCore agent."
  type        = bool
  default     = false
}

variable "image_tag" {
  description = "Tag of the agent and worker images in ECR (the git commit, set by the Makefile)."
  type        = string
  default     = "latest"
}

variable "model_id" {
  description = "Bedrock model or inference profile used for test generation."
  type        = string
  default     = "eu.amazon.nova-2-lite-v1:0"
}

variable "model_price_in" {
  description = "USD per million input tokens (for the per-run cost limit)."
  type        = number
  default     = 0.363
}

variable "model_price_out" {
  description = "USD per million output tokens."
  type        = number
  default     = 2.992
}

variable "max_cost_usd_per_run" {
  description = "The agent stops calling the model when a run reaches this cost (failure mode 7)."
  type        = number
  default     = 0.50
}

variable "budget_limit_usd" {
  description = "Monthly AWS Budget for everything tagged with this project."
  type        = number
  default     = 10
}

variable "budget_email" {
  description = "Where budget alerts go. Empty = no budget. Keep it in terraform.tfvars (git-ignored)."
  type        = string
  default     = ""
}

variable "github_repository" {
  description = "owner/name of the repository whose main branch may push images (OIDC). Empty = no CI role."
  type        = string
  default     = ""
}

variable "create_github_oidc_provider" {
  description = "Set false if this AWS account already has the GitHub OIDC provider."
  type        = bool
  default     = true
}
