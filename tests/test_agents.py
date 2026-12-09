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

    # ---- no wait without a limit ---------------------------------------------------------

    def timed(self, bell=None, limit=None, hook=None):
        """Tasks whose clock every pause moves on."""
        self.clock, self.logged = [0], []

        def sleep(seconds):
            self.slept.append(seconds)
            self.clock[0] += seconds
            if len(self.slept) > 500:
                raise AssertionError("the wait never ends")
        return agents.AgentTasks(self.out, self.said.append, sleep, hook, lambda: self.clock[0], bell, limit,
                                 lambda event, **facts: self.logged.append(dict(facts, event=event)))

    def test_a_wait_for_verdicts_ends_at_the_bell_and_the_missing_items_get_the_steps_default(self):
        tasks = self.timed(bell=12)
        verdicts = tasks.ask("step4_names", "do it", items(2), agents.name_verdict, missing=agents.no_review)
        self.assertEqual(self.slept, [5, 5, 5])              # looked at 0, 5, 10 and, the bell rung, at 15
        self.assertEqual({k: v["verdict"] for k, v in verdicts.items()}, {"n1": "delete", "n2": "delete"})
        self.assertEqual(verdicts["n1"]["reason"], "not reviewed: no valid agent verdict in time")
        self.assertEqual([(e["event"], e["step"], e["item"], e["why"]) for e in self.logged], [
            ("agent verdict missing: the item is dropped", "step4_names", "n1", "no verdict file at the bell"),
            ("agent verdict missing: the item is dropped", "step4_names", "n2", "no verdict file at the bell")])
        self.assertTrue(any("item n1 has no valid verdict" in line for line in self.said))
        self.assertFalse(os.path.exists(os.path.join(self.out, "agent_verdicts")))      # a default is not kept

    def test_each_batch_has_its_own_time_limit_well_before_the_bell(self):
        tasks = self.timed(bell=10 ** 6, limit=12)
        verdicts = tasks.ask("step7_searches", "do it", items(1), agents.searches_verdict, missing=agents.no_searches)
        self.assertEqual((verdicts["n1"]["searches"], self.slept), ([], [5, 5, 5]))
        self.assertEqual(self.logged[0]["why"], "no verdict file at the batch time limit")

    def test_only_the_missing_or_invalid_items_are_dropped_the_valid_ones_of_the_batch_count(self):
        def half(step, folder):                              # an agent answers one item well, one badly, skips one
            for path in glob.glob(os.path.join(folder, "batch_*.json")):
                with open(path[:-len(".json")] + ".verdict.json", "w") as f:
                    json.dump({"verdicts": [{"id": "n1", "verdict": "keep", "name": "Name 1", "quote": "by Jane Doe"},
                                            {"id": "n2", "verdict": "keep", "name": "Name 2", "quote": "not there"}]}, f)
        tasks = self.timed(bell=12, hook=half)
        verdicts = tasks.ask("step4_names", "do it", items(3), agents.name_verdict, agents=1, missing=agents.no_review)
        self.assertEqual([verdicts[k]["verdict"] for k in ("n1", "n2", "n3")], ["keep", "delete", "delete"])
        self.assertEqual([(e["item"], e["why"]) for e in self.logged], [
            ("n2", "the verdict for item n2 is not complete at the bell"),
            ("n3", "the verdict for item n2 is not complete at the bell")])

    def test_after_the_bell_the_verdicts_that_are_there_are_still_read(self):
        tasks = self.timed(bell=0, hook=FakeAgents())
        verdicts = tasks.ask("step4_names", "do it", items(3), agents.name_verdict, missing=agents.no_review)
        self.assertEqual(([v["verdict"] for v in verdicts.values()], self.slept, self.logged), (["keep"] * 3, [], []))

    def test_what_a_step_does_with_an_item_nobody_checked_in_time(self):
        self.assertEqual(agents.no_review({"kind": "reply"}), {"names": []})
        self.assertEqual(agents.no_finding({}), {"missed": [], "links": []})
        self.assertEqual(agents.no_check({}), {"verdict": "remove", "reason": agents.NOT_CHECKED})
        self.assertEqual(agents.no_deep_check({})["verdict"], "DROP_ROW")
        self.assertEqual(agents.no_az({}), {"verdict": "FALSE", "reason": agents.NOT_CHECKED, "not_checked": True})
        with self.assertRaises(TimeoutError):                # and never a wait with no way out
            self.timed(bell=0).ask("step4_names", "do it", items(1), agents.name_verdict)

    # ---- verdicts kept per item ----------------------------------------------------------

    def batches(self, step="step4_names"):
        folder = os.path.join(self.out, "agent_tasks", step)
        found = []
        for path in sorted(glob.glob(os.path.join(folder, "batch_*.json"))):
            if not path.endswith(".verdict.json"):
                with open(path) as f:
                    found.append([i["name_as_found"] for i in json.load(f)["items"]])
        return found

    def test_one_new_item_does_not_redo_the_others_even_when_they_are_renumbered(self):
        first = FakeAgents()
        self.tasks(first).ask("step4_names", "do it", items(3), agents.name_verdict, agents=1)
        more = [{"id": "n1", "investor": "Paul Kudlow", "name_as_found": "New Name", "reply_text": "New Name"}] + [
            dict(item, id="n%d" % n) for n, item in enumerate(items(3), 2)]          # every old item has a new id
        second = FakeAgents()
        verdicts = self.tasks(second).ask("step4_names", "do it", more, agents.name_verdict, agents=1)
        self.assertEqual([i["name_as_found"] for i in second.items["step4_names"]], ["New Name"])   # only it is asked
        self.assertEqual({k: v["name"] for k, v in verdicts.items()},
                         {"n1": "New Name", "n2": "Name 1", "n3": "Name 2", "n4": "Name 3"})
        self.assertEqual(self.batches(), [["Name 1", "Name 2", "Name 3"], ["New Name"]])
        self.assertEqual(len(os.listdir(os.path.join(self.out, "agent_verdicts", "step4_names"))), 4)

    def test_a_changed_item_is_asked_again(self):
        self.tasks(FakeAgents()).ask("step4_names", "do it", items(2), agents.name_verdict)
        changed = items(2)
        changed[1]["reply_text"] = "Another reply with Name 2"
        again = FakeAgents()
        self.tasks(again).ask("step4_names", "do it", changed, agents.name_verdict)
        self.assertEqual([i["id"] for i in again.items["step4_names"]], ["n2"])

    def test_an_items_own_key_keeps_its_verdict_whatever_else_changes_while_the_verdict_is_still_valid(self):
        keyed = [dict(item, key="reply k%d" % n) for n, item in enumerate(items(2))]
        self.tasks(FakeAgents()).ask("step4_names", "do it", keyed, agents.name_verdict)
        keyed[0]["investor"] = "Somebody Else"               # not what the verdict is checked against
        keyed[1]["reply_text"] = "the quote is gone"         # the kept verdict's quote is no longer in the reply
        again = FakeAgents({"Name 2": ("delete", "gone")})
        self.tasks(again).ask("step4_names", "do it", keyed, agents.name_verdict)
        self.assertEqual([i["id"] for i in again.items["step4_names"]], ["n2"])

    def test_verdict_files_an_earlier_process_never_read_are_used_when_the_batches_are_cut_anew(self):
        tasks = self.tasks()
        tasks.write("step4_names", "do it", items(4), 2)
        FakeAgents()("step4_names", os.path.join(self.out, "agent_tasks", "step4_names"))   # the agents answered,
        again = FakeAgents()                                                                  # the engine had died
        verdicts = self.tasks(again).ask("step4_names", "do it", items(5), agents.name_verdict, agents=1)
        self.assertEqual([i["id"] for i in again.items["step4_names"]], ["n5"])
        self.assertEqual(sorted(verdicts), ["n1", "n2", "n3", "n4", "n5"])

    def test_a_kept_verdict_of_a_refused_agent_is_not_used(self):
        one = lambda agent: FakeAgents(agent_ids={"step4_names": agent})
        self.tasks(one("agent-7")).ask("step4_names", "do it", items(1), agents.name_verdict, refused_agents=set())
        self.assertEqual(self.tasks().agent_ids("step4_names"), {"agent-7"})
        other = one("agent-8")
        other.redo = True
        verdicts = self.tasks(other).ask("step4_names", "do it", items(1), agents.name_verdict, refused_agents={"agent-7"})
        self.assertEqual(len(other.items["step4_names"]), 1)             # agent-7's kept verdict is not used
        self.assertEqual(sorted(verdicts), ["n1"])
        self.assertEqual(self.tasks().agent_ids("step4_names"), {"agent-8"})

    def test_a_step_can_be_one_batch(self):
        self.assertEqual(len(self.tasks().write("step9_deep_check", "do it", items(45), agents=1)), 1)

    def test_no_items_means_no_files_and_no_pause(self):
        self.assertEqual(self.tasks().ask("step4_names", "do it", [], agents.name_verdict), {})
        self.assertEqual(self.said, [])


if __name__ == "__main__":
    unittest.main()
