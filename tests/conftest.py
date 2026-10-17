"""Mock SDK create() methods, without network requests or paid model calls."""

from types import SimpleNamespace

import pytest
from anthropic.resources.messages import Messages
from openai.resources.chat.completions import Completions


@pytest.fixture
def sdk_call(monkeypatch):
    def install(api_format, responses):
        pending = iter(responses)
        calls = []

        def create(_client, **params):
            calls.append(params)
            result = next(pending)
            if isinstance(result, Exception):
                raise result
            return SimpleNamespace(model_dump=lambda **options: result)

        resource = Completions if api_format == "openai" else Messages
        monkeypatch.setattr(resource, "create", create)
        return calls

    return install
