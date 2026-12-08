import glob
import json
import os
import tempfile
import unittest

from tests.fake import FakeAgents
from wpe3 import agents


def items(count):
    return [{"id": "n%d" % i, "investor": "Paul Kudlow", "name_as_found": "Name %d" % i,
             "reply_text": "Paper X by Jane Doe and Name %d" % i} for i in range(1, count + 1)]


class AgentTaskFiles(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp()
        self.said, self.slept = [], []

    def tasks(self, hook=None):
        return agents.AgentTasks(self.out, self.said.append, self.slept.append, hook)

    def test_batch_files_are_written_under_out_agent_tasks_step(self):
        self.tasks().write("step4_names", "do it", items(3))
        folder = os.path.join(self.out, "agent_tasks", "step4_names")
        files = sorted(os.listdir(folder))
        self.assertEqual(len(files), 3)
        with open(os.path.join(folder, files[0])) as f:
            batch = json.load(f)
        self.assertEqual((batch["step"], batch["instructions"], batch["items"]), ("step4_names", "do it", items(3)[:1]))

    def test_a_step_is_split_over_at_most_20_agents_and_every_item_is_in_one_batch(self):
        waiting = self.tasks().write("step4_names", "do it", items(45))
        self.assertEqual(len(waiting), 20)
        ids = sorted(item["id"] for _, batch in waiting for item in batch)
        self.assertEqual(ids, sorted(item["id"] for item in items(45)))

    def test_the_engine_pauses_until_every_batch_has_its_verdict_file(self):
        tasks = self.tasks()
        waiting = tasks.write("step4_names", "do it", items(2))
        agent = FakeAgents()

        def one_more_file_per_look(seconds):
            self.slept.append(seconds)
            missing = [path for path, _ in waiting if not os.path.exists(path)]
            batch = missing[0][:-len(".verdict.json")] + ".json"
            only = tempfile.mkdtemp()
            os.link(batch, os.path.join(only, os.path.basename(batch)))
            agent("step4_names", only)
            os.rename(os.path.join(only, os.path.basename(missing[0])), missing[0])
        tasks.sleep = one_more_file_per_look
        verdicts = tasks.verdicts(waiting, agents.name_verdict)
        self.assertEqual(sorted(verdicts), ["n1", "n2"])
        self.assertEqual(self.slept, [agents.LOOK_EVERY] * 2)

    def test_an_incomplete_verdict_file_is_said_and_waited_for(self):
        tasks = self.tasks()
        waiting = tasks.write("step4_names", "do it", items(1))
        path = waiting[0][0]
        with open(path, "w") as f:
            json.dump({"verdicts": [{"id": "n1", "verdict": "keep", "name": "Name 1"}]}, f)       # no quote

        def corrected(seconds):
            with open(path, "w") as f:
                json.dump({"verdicts": [{"id": "n1", "verdict": "keep", "name": "Name 1", "quote": "by Jane Doe"}]}, f)
        tasks.sleep = corrected
        self.assertEqual(tasks.verdicts(waiting, agents.name_verdict)["n1"]["name"], "Name 1")
        self.assertTrue(any("the verdict for item n1 is not complete" in line for line in self.said))

    def test_what_is_wrong_with_a_verdict_file(self):
        path = os.path.join(self.out, "v.json")
        self.assertIsNone(agents.read_verdicts(path, items(1), agents.name_verdict))
        for text, wrong in (("{", "not valid JSON"), ("[]", 'no "verdicts" list'),
                            ('{"verdicts": []}', "no verdict for item n1")):
            with open(path, "w") as f:
                f.write(text)
            self.assertEqual(agents.read_verdicts(path, items(1), agents.name_verdict), wrong)

    def test_verdicts_already_there_are_used_at_once_on_the_next_run(self):
        self.tasks(FakeAgents()).ask("step4_names", "do it", items(3), agents.name_verdict)
        again = self.tasks().ask("step4_names", "do it", items(3), agents.name_verdict)     # no agents this time
        self.assertEqual((sorted(again), self.slept), (["n1", "n2", "n3"], []))
        self.assertEqual(len(glob.glob(os.path.join(self.out, "agent_tasks", "step4_names", "*.verdict.json"))), 3)

    def test_what_a_complete_verdict_is(self):
        item = items(1)[0]
        self.assertTrue(agents.name_verdict({"verdict": "keep", "name": "Name 1", "quote": "by Jane Doe"}, item))
        self.assertFalse(agents.name_verdict({"verdict": "keep", "name": "Name 1", "quote": " "}, item))
        self.assertTrue(agents.name_verdict({"verdict": "delete", "reason": "a journal"}, item))
        self.assertFalse(agents.name_verdict({"verdict": "delete"}, item))
        self.assertTrue(agents.searches_verdict({"searches": ["a", "b"]}, item))
        self.assertFalse(agents.searches_verdict({"searches": "a"}, item))
        self.assertTrue(agents.check_verdict({"verdict": "keep"}, item))
        self.assertTrue(agents.check_verdict({"verdict": "remove", "reason": "namesake"}, item))
        self.assertFalse(agents.check_verdict({"verdict": "remove"}, item))

    def test_the_quote_and_an_expanded_name_must_really_be_in_the_reply(self):
        reply_file = os.path.join(self.out, "reply.json")
        with open(reply_file, "w") as f:
            json.dump({"reply": {"output": {"snippet": "Authors: Roger S. McIntyre,\n Paul Kudlow"}}}, f)
        item = {"id": "n1", "name_as_found": "RS McIntyre", "reply_file": reply_file,
                "reply_text": json.dumps({"authors": ["RS McIntyre", "Paul Kudlow"]})}
        keep = {"verdict": "keep", "name": "Roger S. McIntyre", "quote": "roger s. mcintyre,  paul kudlow"}
        self.assertTrue(agents.name_verdict(keep, item))                      # whitespace and case aside
        self.assertTrue(agents.name_verdict(dict(keep, name="RS McIntyre", quote="RS McIntyre"), item))
        self.assertFalse(agents.name_verdict(dict(keep, quote="they worked together for years"), item))
        self.assertFalse(agents.name_verdict(dict(keep, name="Robert S. McIntyre"), item))

    def test_a_name_an_agent_pulls_from_a_full_reply_needs_its_quote_in_that_reply(self):
        text = json.dumps({"snippet": "Paul Kudlow co-founded TrendMD with Alan Turing in 2014."})
        item = {"id": "f1", "kind": "reply", "investor": "Paul Kudlow", "reply_text": text, "reply_file": "none"}
        alan = {"name": "Alan Turing", "quote": "co-founded TrendMD with Alan Turing", "tie": "cofounder",
                "company": "TrendMD"}
        ok = lambda *names: agents.review_verdict({"names": list(names)}, item)
        self.assertTrue(ok(alan))
        self.assertTrue(ok())                                                 # the reply names nobody
        self.assertFalse(ok(dict(alan, quote="they built TrendMD together")))  # a quote that is not there
        self.assertFalse(ok(dict(alan, name="Alan M. Turing")))               # a name that is not there
        self.assertFalse(ok(dict(alan, company="Turing Labs")))               # a company that is not there
        self.assertFalse(ok(dict(alan, tie="friend")))
        self.assertFalse(ok({"name": "Alan Turing", "tie": "cofounder"}))     # no quote
        self.assertFalse(agents.review_verdict({"verdict": "keep"}, item))

    def test_a_step_can_be_one_batch(self):
        self.assertEqual(len(self.tasks().write("step9_deep_check", "do it", items(45), agents=1)), 1)

    def test_no_items_means_no_files_and_no_pause(self):
        self.assertEqual(self.tasks().ask("step4_names", "do it", [], agents.name_verdict), {})
        self.assertEqual(self.said, [])


if __name__ == "__main__":
    unittest.main()
