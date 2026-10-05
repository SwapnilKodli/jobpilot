from __future__ import annotations

import pytest
from pydantic import BaseModel

from jobpilot.llm.port import DisabledLLM, LLMClient, LLMUnavailable


class Out(BaseModel):
    text: str


def test_disabled_llm_forces_fallback() -> None:
    client: LLMClient = DisabledLLM()
    assert client.available is False
    with pytest.raises(LLMUnavailable, match="deterministic fallback"):
        client.structured("write_package", "system", "user", Out)
