# ---------------------------------------------------------------- ECS: test workers

resource "aws_ecs_cluster" "main" {
  name = "${local.name}-cluster"
  setting {
    name  = "containerInsights"
    value = "disabled" # extra CloudWatch cost; the worker writes its own JSON log line
  }
}

locals {
  worker_vcpu      = 1
  worker_memory_gb = 2
  worker_image     = "${aws_ecr_repository.repo["worker"].repository_url}:${var.image_tag}"
  agent_image      = "${aws_ecr_repository.repo["agent"].repository_url}:${var.image_tag}"
}

resource "aws_ecs_task_definition" "worker" {
  count                    = var.deploy_runtime ? 1 : 0
  family                   = "${local.name}-worker"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = local.worker_vcpu * 1024
  memory                   = local.worker_memory_gb * 1024
  execution_role_arn       = aws_iam_role.worker_execution.arn
  # task_role_arn is left out on purpose: generated tests run in this container.

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }

  volume {
    name = "scratch" # empty, deleted with the task
  }

  container_definitions = jsonencode([{
    name                   = "worker"
    image                  = local.worker_image
    essential              = true
    readonlyRootFilesystem = true
    user                   = "1000:1000"
    linuxParameters        = { capabilities = { drop = ["ALL"] } }
    mountPoints            = [{ sourceVolume = "scratch", containerPath = "/scratch", readOnly = false }]
    stopTimeout            = 10
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.worker.name
        awslogs-region        = var.region
        awslogs-stream-prefix = "worker"
      }
    }
  }])
}

# ---------------------------------------------------------------- AgentCore: the agent

resource "aws_bedrockagentcore_agent_runtime" "agent" {
  count              = var.deploy_runtime ? 1 : 0
  agent_runtime_name = local.agent_name
  description        = "Release Readiness Agent: generates tests and starts isolated workers. Recommends only."
  role_arn           = aws_iam_role.agent.arn
  platform_version   = "V2" # the version offered in eu-north-1 (ARM64)

  agent_runtime_artifact {
    container_configuration {
      container_uri = local.agent_image
    }
  }

  # The agent itself needs Bedrock and ECS APIs. Generated code never runs here, only in
  # the workers, which are in the private subnet above.
  network_configuration {
    network_mode = "PUBLIC"
  }

  protocol_configuration {
    server_protocol = "HTTP"
  }

  lifecycle_configuration {
    idle_runtime_session_timeout = 900  # 15 min without work -> session ends
    max_lifetime                 = 3600 # no session lives longer than 1 hour (cost cap)
  }

  environment_variables = {
    RRA_PROVIDER              = "nova"
    RRA_MODEL                 = var.model_id
    RRA_AWS_REGION            = var.region
    RRA_INPUT_PRICE_PER_MTOK  = tostring(var.model_price_in)
    RRA_OUTPUT_PRICE_PER_MTOK = tostring(var.model_price_out)
    RRA_MAX_COST_USD          = tostring(var.max_cost_usd_per_run)
    RRA_BUCKET                = aws_s3_bucket.runs.bucket
    RRA_ECS_CLUSTER           = aws_ecs_cluster.main.name
    RRA_TASK_DEFINITION       = aws_ecs_task_definition.worker[0].arn
    RRA_SUBNETS               = aws_subnet.private.id
    RRA_SECURITY_GROUPS       = aws_security_group.worker.id
    RRA_WORKER_IMAGE          = local.worker_image
    RRA_WORKER_VCPU           = tostring(local.worker_vcpu)
    RRA_WORKER_MEMORY_GB      = tostring(local.worker_memory_gb)
  }

  depends_on = [aws_iam_role_policy.agent]
}
