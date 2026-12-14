"""NovaLLM, tested offline with botocore's Stubber.

The Stubber checks our request against the real Bedrock API definition shipped with
botocore, so a wrong parameter name fails here, without AWS credentials or cost.
"""

import boto3
import pytest
from botocore.stub import Stubber

from rra.config import load_settings
from rra.llm import ModelUnavailable, NovaLLM

MODEL = "us.amazon.nova-2-lite-v1:0"


def make_client():
    return boto3.client("bedrock-runtime", region_name="us-east-1",
                        aws_access_key_id="test", aws_secret_access_key="test")


def ok_response(text, stop="end_turn"):
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": text}]}},
        "stopReason": stop,
        "usage": {"inputTokens": 120, "outputTokens": 45, "totalTokens": 165},
        "metrics": {"latencyMs": 10},
    }


def expected_request():
    return {
        "modelId": MODEL,
        "system": [{"text": "sys"}],
        "messages": [{"role": "user", "content": [{"text": "hello"}]}],
        "inferenceConfig": {"maxTokens": 8000},
    }


def test_nova_returns_text_and_token_counts():
    client = make_client()
    with Stubber(client) as stub:
        stub.add_response("converse", ok_response("hi there"), expected_request())
        reply = NovaLLM(MODEL, "us-east-1", client=client).complete("sys", "hello")
    assert reply.text == "hi there"
    assert (reply.input_tokens, reply.output_tokens) == (120, 45)


def test_nova_cut_off_answer_gives_empty_text_but_still_counts_tokens():
    client = make_client()
    with Stubber(client) as stub:
        stub.add_response("converse", ok_response("partial", stop="max_tokens"), expected_request())
        reply = NovaLLM(MODEL, "us-east-1", client=client).complete("sys", "hello")
    assert reply.text == ""
    assert reply.output_tokens == 45  # we were still billed for it


@pytest.mark.parametrize("code", ["AccessDeniedException", "ThrottlingException",
                                  "ValidationException", "ServiceUnavailableException"])
def test_nova_errors_become_model_unavailable(code):
    client = make_client()
    with Stubber(client) as stub:
        stub.add_client_error("converse", service_error_code=code, http_status_code=400)
        with pytest.raises(ModelUnavailable, match=code):
            NovaLLM(MODEL, "us-east-1", client=client).complete("sys", "hello")


def test_nova_settings_defaults(monkeypatch):
    for var in ("RRA_MODEL", "RRA_INPUT_PRICE_PER_MTOK", "RRA_OUTPUT_PRICE_PER_MTOK", "RRA_AWS_REGION"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("RRA_PROVIDER", "nova")
    monkeypatch.setattr("rra.config.load_dotenv", lambda *a, **k: None)
    s = load_settings()
    assert (s.model, s.aws_region) == (MODEL, "us-east-1")
    assert (s.input_price_per_mtok, s.output_price_per_mtok) == (0.33, 2.75)


def test_nova_credential_error_at_client_creation_is_not_a_crash(monkeypatch):
    """Regression: a credential problem while creating the client crashed the run
    instead of giving 'not verified' (found in the first real call, see docs/failures.md F5)."""
    from botocore.exceptions import MissingDependencyException

    def broken_client(*args, **kwargs):
        raise MissingDependencyException(msg="botocore[crt] missing")

    monkeypatch.setattr("boto3.client", broken_client)
    llm = NovaLLM(MODEL, "eu-north-1")  # must not raise here
    with pytest.raises(ModelUnavailable, match="MissingDependency"):
        llm.complete("sys", "hello")
