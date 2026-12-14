"""Phase 4: cost of one run, written to cost.json next to the report.

Model cost is measured (tokens from every model response x price).
Compute cost is CALCULATED from measured seconds x list price, so it is an estimate.
After a cloud run, compare it with AWS Billing (see docs/results.md).

List prices, eu-north-1 (Stockholm), ARM64, checked 2026-12-14. Change them here if AWS does.
"""

# ECS Fargate, Linux/ARM: per vCPU-hour and per GB-hour, billed per second (1 minute minimum).
FARGATE_VCPU_HOUR = 0.0356
FARGATE_GB_HOUR = 0.00392
FARGATE_MIN_S = 60

# Bedrock AgentCore Runtime (consumption-based): per vCPU-hour and per GB-hour.
# AWS bills CPU only while it is active; we multiply the whole run time by the session size,
# so this number is an UPPER BOUND, not the real bill.
AGENTCORE_VCPU_HOUR = 0.1276
AGENTCORE_GB_HOUR = 0.0169


def fargate_usd(task_seconds: list[float], vcpu: float, memory_gb: float) -> float:
    billed_hours = sum(max(s, FARGATE_MIN_S) for s in task_seconds) / 3600
    return billed_hours * (vcpu * FARGATE_VCPU_HOUR + memory_gb * FARGATE_GB_HOUR)


def agentcore_upper_bound_usd(seconds: float, vcpu: float, memory_gb: float) -> float:
    return seconds / 3600 * (vcpu * AGENTCORE_VCPU_HOUR + memory_gb * AGENTCORE_GB_HOUR)


def run_cost(model: dict, tasks: list[dict], agent_seconds: float,
             worker_size: tuple[float, float], agent_size: tuple[float, float]) -> dict:
    """model: {"calls", "input_tokens", "output_tokens", "cost_usd"} from the generation step."""
    fargate = fargate_usd([t["seconds"] for t in tasks], *worker_size)
    agent = agentcore_upper_bound_usd(agent_seconds, *agent_size)
    return {
        "model": model,
        "fargate": {"tasks": len(tasks), "task_seconds": round(sum(t["seconds"] for t in tasks), 1),
                    "vcpu": worker_size[0], "memory_gb": worker_size[1],
                    "usd_estimate": round(fargate, 5)},
        "agentcore": {"seconds": round(agent_seconds, 1), "vcpu": agent_size[0],
                      "memory_gb": agent_size[1], "usd_upper_bound": round(agent, 5)},
        "total_usd_estimate": round(model.get("cost_usd", 0) + fargate + agent, 5),
        "not_included": "S3 requests, CloudWatch Logs, VPC endpoint hours (fixed cost while "
                        "the stack exists, not per run), ECR storage",
    }
