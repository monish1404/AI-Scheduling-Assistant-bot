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
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **kwargs) -> "_FakeStream":
        # Snapshot: the agent keeps appending to the same lists after the call.
        self.calls.append(copy.deepcopy(kwargs))
        if not self._responses:
            raise AssertionError("FakeClaude ran out of scripted responses")
        stop_reason, content = self._responses.pop(0)
        return _FakeStream(SimpleNamespace(stop_reason=stop_reason, content=content))


class _FakeStream:
    """Mimics the SDK's async message stream: text events, then the final message."""

    def __init__(self, message: SimpleNamespace) -> None:
        self.message = message

    async def __aenter__(self) -> "_FakeStream":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def __aiter__(self):
        for block in self.message.content:
            if block.get("type") == "text":
                # Two chunks per block, like a real token stream.
                half = len(block["text"]) // 2
                for chunk in (block["text"][:half], block["text"][half:]):
                    if chunk:
                        yield SimpleNamespace(type="text", text=chunk)

    async def get_final_message(self) -> SimpleNamespace:
        return self.message
