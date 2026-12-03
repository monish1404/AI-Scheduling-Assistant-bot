"""A scripted stand-in for AsyncAnthropic, so agent tests need no API key or network."""

import copy
from types import SimpleNamespace
from typing import Any


def text(t: str) -> dict:
    return {"type": "text", "text": t}


def tool_use(id_: str, name: str, input_: dict) -> dict:
    return {"type": "tool_use", "id": id_, "name": name, "input": input_}


class FakeClaude:
    def __init__(self, *responses: tuple[str, list[dict]]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        # Snapshot: the agent keeps appending to the same lists after the call.
        self.calls.append(copy.deepcopy(kwargs))
        if not self._responses:
            raise AssertionError("FakeClaude ran out of scripted responses")
        stop_reason, content = self._responses.pop(0)
        return SimpleNamespace(stop_reason=stop_reason, content=content)
