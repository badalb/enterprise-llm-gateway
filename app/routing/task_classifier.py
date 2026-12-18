import re

from app.models.chat import GatewayRequest
from app.routing.routing_models import Task

RULES: dict[Task, str] = {
    "complex_reasoning": r"complex reasoning|prove|derive|step.by.step|trade.offs?",
    "code_generation": r"implement|debug|refactor|(?:write|generate|create).*?(?:code|function|python|sql|script)",
    "summarization": r"summari[sz]e|summary|tl;dr",
    "classification": r"classify|label|categori[sz]e|sentiment",
}


def classify(request: GatewayRequest) -> Task:
    if request.task:
        return request.task
    text = next((m.content.lower() for m in reversed(request.messages) if m.role == "user"), "")
    matches = [task for task, pattern in RULES.items() if re.search(rf"\b(?:{pattern})\b", text)]
    if len(matches) > 1:
        return "complex_reasoning"
    if matches:
        return matches[0]
    if text.endswith("?") or re.match(r"^(who|what|where|when|why|how)\b", text):
        return "question_answering"
    return "general"
