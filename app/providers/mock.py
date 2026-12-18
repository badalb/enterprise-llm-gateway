from collections import deque

from app.models.chat import Completion, GatewayRequest, Usage


def generate(label: str, prompt: str, limit: int) -> tuple[str, bool]:
    words = [label, *prompt.split()]
    return " ".join(words[:limit]), len(words) > limit


class ScriptedMock:
    def __init__(self, script=()):
        self.script = deque(script)
        self.calls = 0

    def before_call(self):
        self.calls += 1
        if self.script:
            failure = self.script.popleft()
            if failure is not None:
                raise failure


class MockOpenAIProvider(ScriptedMock):
    identifier = "mock-openai"

    async def complete(self, request: GatewayRequest) -> Completion:
        self.before_call()
        payload = dict(model=request.model, messages=[m.model_dump() for m in request.messages],
                       temperature=request.temperature, max_tokens=request.max_output_tokens)
        text, cut = generate("OpenAI:", payload["messages"][-1]["content"], payload["max_tokens"])
        raw = {"choices": [{"message": {"content": text}, "finish_reason": "length" if cut else "stop"}],
               "usage": {"prompt_tokens": request.simulated_input_tokens(), "completion_tokens": len(text.split())}}
        choice = raw["choices"][0]
        return Completion(
            text=choice["message"]["content"], finish_reason=choice["finish_reason"],
            usage=Usage(source="simulated", input_tokens=raw["usage"]["prompt_tokens"],
                        output_tokens=raw["usage"]["completion_tokens"]),
        )


class MockAnthropicProvider(ScriptedMock):
    identifier = "mock-anthropic"

    async def complete(self, request: GatewayRequest) -> Completion:
        self.before_call()
        payload = {"model": request.model, "temperature": request.temperature,
                   "messages": [{"role": m.role, "content": [{"type": "text", "text": m.content}]}
                                for m in request.messages], "max_tokens": request.max_output_tokens}
        prompt = payload["messages"][-1]["content"][0]["text"]
        text, cut = generate("Anthropic:", prompt, payload["max_tokens"])
        raw = {"content": [{"text": text}], "stop_reason": "max_tokens" if cut else "end_turn",
               "usage": {"input_tokens": request.simulated_input_tokens(), "output_tokens": len(text.split())}}
        return Completion(
            text=raw["content"][0]["text"],
            finish_reason="length" if raw["stop_reason"] == "max_tokens" else "stop",
            usage=Usage(source="simulated", **raw["usage"]),
        )


class MockLocalProvider(ScriptedMock):
    identifier = "mock-local"

    async def complete(self, request: GatewayRequest) -> Completion:
        self.before_call()
        payload = {"name": request.model, "prompt": request.messages[-1].content,
                   "options": {"num_predict": request.max_output_tokens}}
        text, cut = generate("Local:", payload["prompt"], payload["options"]["num_predict"])
        raw = {"response": text, "truncated": cut}
        return Completion(text=raw["response"], finish_reason="length" if raw["truncated"] else "stop",
                          usage=Usage())
