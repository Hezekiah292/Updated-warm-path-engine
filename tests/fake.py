"""Fakes for the tests: no network, no real agents."""
import glob
import json
import os

from wpe3.monid import RateLimited


class FakeMonid:
    """Each route is (endpoint, text in the input) -> output."""

    def __init__(self, routes=(), charges=None, rate_limited=(), limited_once=(), records=None):
        self.routes = list(routes)
        self.charges = charges or {}             # endpoint -> real charge in dollars
        self.rate_limited = set(rate_limited)    # (endpoint, text in the input)
        self.limited_once = list(limited_once)   # (endpoint, text in the input, seconds to wait)
        self.records = records or {}             # run id -> the run's record
        self.sent = []                           # (endpoint, input) for every call sent
        self.asked_records = []

    def send(self, provider, endpoint, tool_input, on_run=lambda run_id: None):
        text = json.dumps(tool_input)
        self.sent.append((endpoint, tool_input))
        if any(e == endpoint and t in text for e, t in self.rate_limited):
            raise RateLimited("rate limited")
        for once in self.limited_once:
            if once[0] == endpoint and once[1] in text:
                self.limited_once.remove(once)
                raise RateLimited("rate limited", once[2])
        run_id = "r%d" % len(self.sent)
        on_run(run_id)
        output = next((out for e, t, out in self.routes if e == endpoint and t in text), None)
        micro = round(self.charges.get(endpoint, 0) * 1_000_000)
        return {"runId": run_id, "status": "COMPLETED", "output": output,
                "billing": {"reportedCost": {"value": micro, "unit": "MICRO_DOLLAR"}}}

    def record(self, run_id):
        self.asked_records.append(run_id)
        return self.records[run_id]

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


class FakeAgents:
    """Writes a verdict file for every batch file, as the agents would."""

    def __init__(self, names=None, searches=None, check1=None, check2=None, pulled=None, deep=None, authoring=None):
        self.names = names or {}                 # name as found -> full name, or ("delete", why)
        self.searches = searches or {}           # investor -> [search, ...]
        self.removes = {"step9_check1": check1 or {}, "step9_check2": check2 or {}}   # name -> why
        self.pulled = pulled or {}               # text in a reply -> the names an agent pulls from it
        self.deep = deep or {}                   # name -> (deep-check verdict, quote)
        self.authoring = authoring or {}         # name as found -> the authoring facts an agent adds
        self.items = {}                          # step -> every item written for it

    def __call__(self, step, folder):
        for path in sorted(glob.glob(os.path.join(folder, "batch_*.json"))):
            if path.endswith(".verdict.json"):
                continue
            with open(path, encoding="utf-8") as f:
                batch = json.load(f)
            self.items.setdefault(step, []).extend(batch["items"])
            verdicts = [dict(self.verdict(step, item), id=item["id"]) for item in batch["items"]]
            with open(path[:-len(".json")] + ".verdict.json", "w", encoding="utf-8") as f:
                json.dump({"verdicts": verdicts}, f)

    def verdict(self, step, item):
        if step.startswith("step7_searches"):
            return {"searches": self.searches.get(item["investor"], [])}
        if step == "step9_deep_check":
            return dict(zip(("verdict", "quote"), self.deep.get(item["name"], ("DROP_ROW", item["investor"]))))
        if item.get("kind") == "reply":
            return {"names": [n for text, names in self.pulled.items() if text in item["reply_text"]
                              for n in names]}
        if step.startswith("step9"):
            why = self.removes[step].get(item["name"])
            return {"verdict": "remove", "reason": why} if why else {"verdict": "keep"}
        said = self.names.get(item["name_as_found"], item["name_as_found"])
        if isinstance(said, tuple):
            return {"verdict": "delete", "reason": said[1]}
        return dict(self.authoring.get(item["name_as_found"], {}),
                    verdict="keep", name=said, quote=item["name_as_found"])
