from __future__ import annotations

from typing import Any, Callable

from .errors import fail
from .util import safe_text


ASK_USER_PREFIX = "[model question - this answer is not approval]"


class AskUserBroker:
    """Host-side handler for the model-visible ask_user tool.

    The returned answer is plain data for the model. It never creates or
    validates an approval token, and it never calls HostApprovalBroker.
    """

    def __init__(self, input_fn: Callable[[str], str] = input, output_fn: Callable[[str], None] = print):
        self.input_fn = input_fn
        self.output_fn = output_fn

    def ask(self, question: Any, options: Any = None) -> dict[str, Any]:
        if not isinstance(question, str) or not question.strip() or len(question) > 2000:
            fail("invalid_question", "ask_user question must be a non-empty string of at most 2000 characters")
        if options is not None:
            if not isinstance(options, list) or not 2 <= len(options) <= 10:
                fail("invalid_options", "ask_user options must contain 2..10 items")
            if any(not isinstance(item, str) or not item or len(item) > 200 for item in options):
                fail("invalid_options", "ask_user options must be non-empty strings of at most 200 characters")
        self.output_fn(ASK_USER_PREFIX)
        self.output_fn(safe_text(question, limit=2000))
        if options is not None:
            for index, option in enumerate(options, start=1):
                self.output_fn(f"  {index}. {safe_text(option, limit=200)}")
        answer = self.input_fn("answer> ")
        return {"answer": answer, "approval": False}
