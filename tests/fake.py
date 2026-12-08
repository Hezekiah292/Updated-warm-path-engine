"""A fake Monid for the tests: no network. Each route is (endpoint, text in the input) -> output."""
import json

from wpe3.monid import RateLimited


class FakeMonid:
    def __init__(self, routes=(), charges=None, rate_limited=(), limited_once=()):
        self.routes = list(routes)
        self.charges = charges or {}             # endpoint -> real charge in dollars
        self.rate_limited = set(rate_limited)    # (endpoint, text in the input)
        self.limited_once = list(limited_once)   # (endpoint, text in the input, seconds to wait)
        self.sent = []                           # (endpoint, input) for every call sent

    def __call__(self, provider, endpoint, tool_input):
        text = json.dumps(tool_input)
        self.sent.append((endpoint, tool_input))
        if any(e == endpoint and t in text for e, t in self.rate_limited):
            raise RateLimited("rate limited")
        for once in self.limited_once:
            if once[0] == endpoint and once[1] in text:
                self.limited_once.remove(once)
                raise RateLimited("rate limited", once[2])
        output = next((out for e, t, out in self.routes if e == endpoint and t in text), None)
        micro = round(self.charges.get(endpoint, 0) * 1_000_000)
        return {"runId": "r%d" % len(self.sent), "status": "COMPLETED", "output": output,
                "billing": {"reportedCost": {"value": micro, "unit": "MICRO_DOLLAR"}}}

    def count(self, endpoint):
        return sum(1 for e, _ in self.sent if e == endpoint)


def answers(**by_word):
    """An ask() that answers by a word in the question, and keeps the questions."""
    asked = []

    def ask(question):
        asked.append(question)
        return next((a for word, a in by_word.items() if word.lower() in question.lower()), "")
    ask.asked = asked
    return ask
