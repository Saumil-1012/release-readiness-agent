"""Model access behind one small interface, plus a cost limit (failure modes 7 and 9).

Three implementations of the same `complete(system, user)` method:
  - AnthropicLLM : Claude through the Anthropic API
  - BedrockLLM   : Claude through Amazon Bedrock
  - FakeLLM      : returns scripted answers, used by unit tests (no key, no cost)
"""

from dataclasses import dataclass
from typing import Callable, Protocol

import anthropic


@dataclass
class LLMReply:
    text: str
    input_tokens: int
    output_tokens: int


class LLMClient(Protocol):
    def complete(self, system: str, user: str) -> LLMReply: ...


class ModelUnavailable(Exception):
    """The model could not be reached. The result must be 'not verified', never 'passed'."""


class BudgetExceeded(Exception):
    """The run hit its cost or call limit."""


class CostTracker:
    """Counts calls and money for one run, and refuses calls past the limit."""

    def __init__(self, max_cost_usd: float, max_calls: int,
                 input_price_per_mtok: float, output_price_per_mtok: float):
        self.max_cost_usd = max_cost_usd
        self.max_calls = max_calls
        self.input_price = input_price_per_mtok
        self.output_price = output_price_per_mtok
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0

    @property
    def cost_usd(self) -> float:
        return (self.input_tokens * self.input_price
                + self.output_tokens * self.output_price) / 1_000_000

    def call(self, llm: LLMClient, system: str, user: str) -> LLMReply:
        # Check BEFORE calling, so we never start a call we cannot afford.
        if self.calls >= self.max_calls:
            raise BudgetExceeded(f"call limit {self.max_calls} reached")
        if self.cost_usd >= self.max_cost_usd:
            raise BudgetExceeded(f"cost limit ${self.max_cost_usd:.2f} reached")
        reply = llm.complete(system, user)
        self.calls += 1
        self.input_tokens += reply.input_tokens
        self.output_tokens += reply.output_tokens
        return reply


class AnthropicLLM:
    def __init__(self, model: str, client=None):
        self.model = model
        # Reads ANTHROPIC_API_KEY or an `ant auth login` profile. No key in code.
        self.client = client or anthropic.Anthropic()

    def complete(self, system: str, user: str) -> LLMReply:
        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=16000,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"effort": "medium"},
            )
        except (anthropic.APIConnectionError, anthropic.AuthenticationError,
                anthropic.PermissionDeniedError, anthropic.RateLimitError,
                anthropic.NotFoundError) as exc:
            raise ModelUnavailable(f"{type(exc).__name__}: {exc}") from exc
        except anthropic.APIStatusError as exc:
            raise ModelUnavailable(f"API error {exc.status_code}: {exc.message}") from exc

        # A refusal or a cut-off answer gives empty text; the caller treats it as a failed attempt.
        text = ""
        if response.stop_reason not in ("refusal", "max_tokens"):
            text = "".join(b.text for b in response.content if b.type == "text")
        return LLMReply(text, response.usage.input_tokens, response.usage.output_tokens)


class BedrockLLM(AnthropicLLM):
    """Same request, sent through Amazon Bedrock. Uses normal AWS credentials."""

    def __init__(self, model: str, aws_region: str):
        super().__init__(model, client=anthropic.AnthropicBedrockMantle(aws_region=aws_region))


class NovaLLM:
    """Amazon Nova through the Bedrock Converse API (boto3).

    Nova models are sold by AWS itself, so AWS Free plan credits apply to them.
    Request/response shapes checked against the installed botocore 1.44.23 service model.
    Reasoning is left off (Nova 2 Lite's default) to keep cost low.
    """

    def __init__(self, model: str, aws_region: str, client=None):
        self.model = model
        self.aws_region = aws_region
        self.client = client  # created on first use, so credential errors are caught in complete()

    def _get_client(self):
        if self.client is None:
            import boto3
            from botocore.config import Config

            # Normal AWS credential chain (env vars, `aws login`, ~/.aws). No keys in code.
            self.client = boto3.client(
                "bedrock-runtime", region_name=self.aws_region,
                config=Config(read_timeout=120, retries={"mode": "standard", "total_max_attempts": 3}),
            )
        return self.client

    def complete(self, system: str, user: str) -> LLMReply:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            response = self._get_client().converse(
                modelId=self.model,
                system=[{"text": system}],
                messages=[{"role": "user", "content": [{"text": user}]}],
                inferenceConfig={"maxTokens": 8000},
            )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "ClientError")
            raise ModelUnavailable(f"{code}: {exc}") from exc
        except BotoCoreError as exc:  # no credentials, no network, ...
            raise ModelUnavailable(f"{type(exc).__name__}: {exc}") from exc

        usage = response.get("usage", {})
        text = ""
        if response.get("stopReason") in ("end_turn", "stop_sequence"):
            content = response["output"]["message"]["content"]
            text = "".join(block.get("text", "") for block in content)
        return LLMReply(text, usage.get("inputTokens", 0), usage.get("outputTokens", 0))


class FakeLLM:
    """Scripted model for unit tests.

    `script` is either a list of answers (returned in order) or a function
    (system, user) -> answer. Every call is recorded in `self.calls`.
    """

    def __init__(self, script: list[str] | Callable[[str, str], str]):
        self.script = script
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str) -> LLMReply:
        self.calls.append((system, user))
        if callable(self.script):
            text = self.script(system, user)
        else:
            text = self.script[len(self.calls) - 1]
        return LLMReply(text, input_tokens=1000, output_tokens=500)


class UnavailableLLM:
    """Always fails, to test the 'model not available' path."""

    def complete(self, system: str, user: str) -> LLMReply:
        raise ModelUnavailable("simulated outage")


def make_llm(settings) -> LLMClient:
    if settings.provider == "anthropic":
        return AnthropicLLM(settings.model)
    if settings.provider == "bedrock":
        model = settings.model if settings.model.startswith("anthropic.") else f"anthropic.{settings.model}"
        return BedrockLLM(model, settings.aws_region)
    if settings.provider == "nova":
        return NovaLLM(settings.model, settings.aws_region)
    raise ValueError(f"unknown provider: {settings.provider}")
