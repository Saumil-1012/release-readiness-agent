output "bucket" {
  value = aws_s3_bucket.runs.bucket
}

output "agent_repository_url" {
  value = aws_ecr_repository.repo["agent"].repository_url
}

output "worker_repository_url" {
  value = aws_ecr_repository.repo["worker"].repository_url
}

output "agent_runtime_arn" {
  value = var.deploy_runtime ? aws_bedrockagentcore_agent_runtime.agent[0].agent_runtime_arn : ""
}

output "github_role_arn" {
  value = var.github_repository != "" ? aws_iam_role.github[0].arn : ""
}

# `make cloud-env` writes these lines into .env.cloud for the rra cloud-* commands.
output "env" {
  value = <<-EOT
    RRA_AWS_REGION=${var.region}
    RRA_BUCKET=${aws_s3_bucket.runs.bucket}
    RRA_AGENT_RUNTIME_ARN=${var.deploy_runtime ? aws_bedrockagentcore_agent_runtime.agent[0].agent_runtime_arn : ""}
  EOT
}
