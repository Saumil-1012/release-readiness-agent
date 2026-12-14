"""Settings read from environment variables (see .env.example)."""

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
VSS_FILE = PROJECT_ROOT / "data" / "vss" / "vss_release_6.0.json"
REQUIREMENTS_FILE = PROJECT_ROOT / "requirements" / "requirements.yaml"
LABELS_FILE = PROJECT_ROOT / "requirements" / "labels.yaml"


@dataclass(frozen=True)
class Settings:
    provider: str = "anthropic"          # "anthropic" or "bedrock"
    model: str = "claude-opus-5-5"
    aws_region: str = "us-east-1"
    max_attempts: int = 3                # per model step, per requirement
    max_cost_usd: float = 1.00           # per run
    max_calls: int = 100                 # per run
    input_price_per_mtok: float = 4.0    # USD per million input tokens
    output_price_per_mtok: float = 20.0  # USD per million output tokens
    kuksa_host: str = "127.0.0.1"
    kuksa_port: int = 55555


def load_dotenv(path: Path = PROJECT_ROOT / ".env") -> None:
    """Read KEY=value lines from .env into the environment (existing variables win).

    Empty values are skipped, so an empty ANTHROPIC_API_KEY= line does not hide a real one.
    """
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if value and key not in os.environ:
            os.environ[key] = value


# Default model and price (USD per million input/output tokens) for each provider.
# anthropic: Anthropic list price for claude-opus-5-5.
# nova: Nova 2 Lite via the US inference profile. AWS lists $0.30-$0.33 input and
#       $2.50-$2.75 output depending on region/endpoint (third-party copies of the
#       AWS pricing page, checked 2026-12-14); we use the higher numbers to be safe.
# bedrock (Claude on Bedrock): no reliable default, set the prices in .env.
PROVIDER_DEFAULTS = {
    "anthropic": ("claude-opus-5-5", 4.0, 20.0),
    "nova": ("us.amazon.nova-2-lite-v1:0", 0.33, 2.75),
    "bedrock": ("claude-opus-5-5", 4.0, 20.0),
}


def load_settings() -> Settings:
    load_dotenv()
    env = os.environ
    provider = env.get("RRA_PROVIDER", "anthropic")
    model, in_price, out_price = PROVIDER_DEFAULTS.get(provider, PROVIDER_DEFAULTS["anthropic"])
    return Settings(
        provider=provider,
        model=env.get("RRA_MODEL", model),
        aws_region=env.get("RRA_AWS_REGION", "us-east-1"),
        max_attempts=int(env.get("RRA_MAX_ATTEMPTS", "3")),
        max_cost_usd=float(env.get("RRA_MAX_COST_USD", "1.00")),
        max_calls=int(env.get("RRA_MAX_CALLS", "100")),
        input_price_per_mtok=float(env.get("RRA_INPUT_PRICE_PER_MTOK", in_price)),
        output_price_per_mtok=float(env.get("RRA_OUTPUT_PRICE_PER_MTOK", out_price)),
        kuksa_host=env.get("RRA_KUKSA_HOST", "127.0.0.1"),
        kuksa_port=int(env.get("RRA_KUKSA_PORT", "55555")),
    )
