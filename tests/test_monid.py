import json
import os
import tempfile
import threading
import time
import unittest

from tests.fake import FakeMonid, answers
from wpe3.monid import (Budget, Client, Monid, NoCall, OldCalls, RateLimited, Refused, Stops, Store, Tool,
                        call_key, charge_of)

PAID = Tool("apify", "/paid", 1.0)
FREE = Tool("litescrape", "/free", 0.5)


class Sends:
    """A Monid whose send is one function."""

    def __init__(self, send):
        self.send = lambda provider, endpoint, tool_input, on_run=None: send(provider, endpoint, tool_input)


def client(fake, budget=100, ask=None, bell=10, now=lambda: 0, folder=None, old=None):
    store = Store(folder or tempfile.mkdtemp(), old)
    monid = fake if hasattr(fake, "send") else Sends(fake)
    return Client(store, Budget(budget), Stops(ask or answers()), bell, monid, now)


class SavedReplies(unittest.TestCase):
    def test_a_saved_reply_is_reused_free_and_never_sent_twice(self):
        fake = FakeMonid([("/paid", "a", {"x": 1})], charges={"/paid": 1.0})
        c = client(fake)
        first = c.call(PAID, {"body": {"q": "a"}})
        again = c.call(PAID, {"body": {"q": "a"}})
        self.assertEqual((first.output, first.sent), ({"x": 1}, True))
        self.assertEqual((again.output, again.sent), ({"x": 1}, False))
        self.assertEqual(len(fake.sent), 1)
        self.assertEqual(c.budget.spent, 1.0)

    def test_saved_replies_are_reused_across_runs(self):
        folder = tempfile.mkdtemp()
        client(FakeMonid([("/paid", "a", {"x": 1})]), folder=folder).call(PAID, {"body": {"q": "a"}})
        second_run = FakeMonid()
        reply = client(second_run, folder=folder).call(PAID, {"body": {"q": "a"}})
        self.assertEqual((reply.output, reply.sent, second_run.sent), ({"x": 1}, False, []))

    def test_the_key_is_tool_plus_exact_input(self):
        fake = FakeMonid()
        c = client(fake)
        c.call(PAID, {"body": {"q": "a"}})
        c.call(PAID, {"body": {"q": "a "}})
        c.call(FREE, {"body": {"q": "a"}})
        self.assertEqual(len(fake.sent), 3)

    def out_with_no_reply(self, folder):
        """A call that went out, got its run id, and never got its reply."""
        class Lost:
            def send(self, provider, endpoint, tool_input, on_run):
                on_run("run-7")
                raise TimeoutError()
        with self.assertRaises(NoCall):
            client(Lost(), folder=folder).call(PAID, {"body": {}})

    def test_no_saved_reply_and_the_run_was_charged_its_reply_is_used(self):
        folder = tempfile.mkdtemp()
        self.out_with_no_reply(folder)
        fake = FakeMonid(records={"run-7": {"runId": "run-7", "status": "COMPLETED", "output": {"x": 1},
                                            "cost": {"value": 1.0}}})
        c = client(fake, folder=folder)
        reply = c.call(PAID, {"body": {}})
        self.assertEqual((reply.output, reply.sent), ({"x": 1}, False))
        self.assertEqual((fake.asked_records, fake.sent, c.budget.spent), (["run-7"], [], 0))
        self.assertEqual(client(FakeMonid(), folder=folder).call(PAID, {"body": {}}).output, {"x": 1})

    def test_no_saved_reply_and_the_run_was_not_charged_it_is_sent_again(self):
        folder = tempfile.mkdtemp()
        self.out_with_no_reply(folder)
        fake = FakeMonid([("/paid", "", {"x": 2})],
                         records={"run-7": {"runId": "run-7", "status": "FAILED", "output": None, "cost": {"value": 0}}})
        reply = client(fake, folder=folder).call(PAID, {"body": {}})
        self.assertEqual((reply.output, reply.sent, fake.asked_records, len(fake.sent)), ({"x": 2}, True, ["run-7"], 1))

    def test_sent_before_with_no_run_id_is_sent_again_logged_and_counted(self):
        folder = tempfile.mkdtemp()
        with self.assertRaises(NoCall):
            client(lambda provider, endpoint, tool_input: 1 / 0, folder=folder).call(PAID, {"body": {}})
        logged = []
        fake = FakeMonid([("/paid", "", {"x": 3})])
        c = client(fake, folder=folder)
        c.log = lambda event, **facts: logged.append(event)
        self.assertEqual(c.call(PAID, {"body": {}}).output, {"x": 3})
        self.assertEqual((c.sent_again_blind, logged, fake.asked_records),
                         (1, ["sent before, no run id from Monid, sent again"], []))

    def test_when_monid_gives_no_record_the_call_is_not_sent(self):
        folder = tempfile.mkdtemp()
        self.out_with_no_reply(folder)
        fake = FakeMonid()                               # asking for run-7 fails
        with self.assertRaises(NoCall):
            client(fake, folder=folder).call(PAID, {"body": {}})
        self.assertEqual(fake.sent, [])

    def test_a_rate_limited_call_was_not_run_and_is_not_charged(self):
        fake = FakeMonid(rate_limited=[("/paid", "a")], charges={"/paid": 1.0})
        c = client(fake)
        with self.assertRaises(RateLimited):
            c.call(PAID, {"body": {"q": "a"}})
        self.assertEqual((c.budget.spent, c.budget.held), (0, 0))
        self.assertIsNone(c.store.open_run(call_key(PAID, {"body": {"q": "a"}})))


class BudgetRule(unittest.TestCase):
    def test_real_charge_is_read_from_the_reply(self):
        self.assertEqual(charge_of({"billing": {"reportedCost": {"value": 40000, "unit": "MICRO_DOLLAR"}}}), 0.04)
        self.assertEqual(charge_of({"cost": {"value": 0.04, "currency": "USD"}}), 0.04)
        self.assertEqual(charge_of({"cost": {"value": 0, "currency": "USD"}}), 0)
        self.assertIsNone(charge_of({}))

    def test_a_reply_that_states_no_charge_is_not_a_known_0(self):
        logged = []
        c = client(lambda provider, endpoint, tool_input: {"output": 1})
        c.log = lambda event, **facts: logged.append(event)
        c.call(PAID, {"body": {}})
        self.assertEqual((c.budget.spent, c.budget.reserve_for(PAID)), (0, 1.0))
        self.assertEqual(logged, ["reply states no charge"])

    def test_money_held_for_calls_still_out_never_refuses_a_call(self):
        def slow(provider, endpoint, tool_input):
            time.sleep(0.02)
            return {"output": 1, "cost": {"value": 0.1}}
        c = client(slow, budget=2)                       # the listed price holds $1 a call
        made = []

        def one(i):
            made.append(c.call(PAID, {"body": {"q": i}}).sent)
        threads = [threading.Thread(target=one, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(made, [True] * 8)
        self.assertAlmostEqual(c.budget.spent, 0.8)
        self.assertAlmostEqual(c.budget.held, 0)

    def test_the_budget_is_the_cap(self):
        fake = FakeMonid(charges={"/paid": 1.0})
        c = client(fake, budget=3)
        for i in range(3):
            c.call(PAID, {"body": {"q": i}})
        with self.assertRaises(NoCall):
            c.call(PAID, {"body": {"q": 99}})
        self.assertEqual((len(fake.sent), c.budget.spent), (3, 3.0))

    def test_going_over_is_fine_when_the_overspend_is_5_or_less(self):
        five = Tool("apify", "/five", 5.0)
        fake = FakeMonid(charges={"/five": 5.0})
        c = client(fake, budget=3)
        c.call(five, {"body": {}})                       # $0 used, ends $2 over: fine
        self.assertEqual(c.budget.spent, 5.0)

    def test_a_call_that_would_overspend_by_more_than_5_is_not_made(self):
        nine = Tool("apify", "/nine", 9.0)
        fake = FakeMonid(charges={"/nine": 9.0})
        c = client(fake, budget=3)
        with self.assertRaises(NoCall):
            c.call(nine, {"body": {}})
        self.assertEqual(fake.sent, [])

    def test_a_tool_whose_real_charges_are_0_reserves_0(self):
        fake = FakeMonid(charges={"/paid": 1.0})         # /free really charges $0
        c = client(fake, budget=1)
        self.assertEqual(c.budget.reserve_for(FREE), 0.5)   # its listed price before any charge
        c.call(FREE, {"body": {"q": 0}})
        self.assertEqual(c.budget.reserve_for(FREE), 0)
        c.call(PAID, {"body": {}})                       # the cap is now reached
        c.call(FREE, {"body": {"q": 1}})                 # a $0 tool is no spend: still called
        with self.assertRaises(NoCall):
            c.call(PAID, {"body": {"q": 2}})
        self.assertEqual(c.budget.spent, 1.0)

    def test_a_tool_reserves_its_highest_real_charge(self):
        fake = FakeMonid(charges={"/paid": 4.0})
        c = client(fake, budget=100)
        c.call(PAID, {"body": {}})
        self.assertEqual(c.budget.reserve_for(PAID), 4.0)

    def test_held_money_is_released_when_the_reply_arrives(self):
        held = []
        c = client(None)

        def slow(provider, endpoint, tool_input):
            held.append(c.budget.held)
            return {"output": None}
        c.monid = Sends(slow)
        c.call(PAID, {"body": {}})
        self.assertEqual((held, c.budget.held), ([1.0], 0))


class OldSavedReplies(unittest.TestCase):
    """The 8 Dec runs' ledger.jsonl plus replies/, read only."""

    def setUp(self):
        self.old = tempfile.mkdtemp()
        os.mkdir(os.path.join(self.old, "replies"))
        events = [
            {"ev": "asked", "key": "k1", "tool": "apify:/paid", "input": {"body": {"q": "a"}}},
            {"ev": "posted", "key": "k1", "run_id": "old-1"},
            {"ev": "answered", "key": "k1", "run_id": "old-1", "reply": "replies/k1.old-1.json", "status": "COMPLETED"},
            {"ev": "asked", "key": "k4", "tool": "apify:/paid", "input": {"body": {"q": "d"}}},
            {"ev": "posted", "key": "k4", "run_id": "old-4"},
            {"ev": "answered", "key": "k4", "run_id": "old-4", "reply": "replies/k4.old-4.json", "status": "REFUSED"},
            {"ev": "asked", "key": "k2", "tool": "apify:/paid", "input": {"body": {"q": "b"}}},
            {"ev": "posted", "key": "k2", "run_id": "old-2"},
            {"ev": "asked", "key": "k3", "tool": "apify:/paid", "input": {"body": {"q": "c"}}},
            {"ev": "unmade", "key": "k3"}]
        with open(os.path.join(self.old, "ledger.jsonl"), "w") as f:
            f.write("".join(json.dumps(e) + "\n" for e in events) + "not json\n")
        with open(os.path.join(self.old, "replies", "k1.old-1.json"), "w") as f:
            json.dump({"runId": "old-1", "status": "COMPLETED", "output": {"old": 1}}, f)
        self.before = self.snapshot()

    def snapshot(self):
        with open(os.path.join(self.old, "ledger.jsonl")) as f:
            return sorted(os.listdir(self.old)), f.read()

    def test_an_8_dec_reply_with_the_same_tool_and_input_is_reused_and_not_paid_again(self):
        fake = FakeMonid(charges={"/paid": 1.0})
        c = client(fake, old=OldCalls(self.old))
        reply = c.call(PAID, {"body": {"q": "a"}})
        self.assertEqual((reply.output, reply.sent, fake.sent, c.budget.spent), ({"old": 1}, False, [], 0))
        self.assertEqual(c.store.text(reply.key), '{"old": 1}')

    def test_an_8_dec_call_with_no_saved_reply_is_asked_for_by_its_run(self):
        fake = FakeMonid(records={"old-2": {"runId": "old-2", "status": "COMPLETED", "output": {"old": 2},
                                            "cost": {"value": 0.04}}})
        reply = client(fake, old=OldCalls(self.old)).call(PAID, {"body": {"q": "b"}})
        self.assertEqual((reply.output, fake.asked_records, fake.sent), ({"old": 2}, ["old-2"], []))

    def test_an_8_dec_reply_that_is_not_completed_is_not_reused_monid_is_asked(self):
        fake = FakeMonid([("/paid", "d", {"new": 4})],
                         records={"old-4": {"runId": "old-4", "status": "REFUSED", "output": None, "cost": {"value": 0}}})
        reply = client(fake, old=OldCalls(self.old)).call(PAID, {"body": {"q": "d"}})
        self.assertEqual((reply.output, reply.sent, fake.asked_records), ({"new": 4}, True, ["old-4"]))

    def test_a_call_the_8_dec_runs_never_sent_is_sent(self):
        fake = FakeMonid([("/paid", "c", {"new": 3})])
        reply = client(fake, old=OldCalls(self.old)).call(PAID, {"body": {"q": "c"}})
        self.assertEqual((reply.output, reply.sent, fake.asked_records), ({"new": 3}, True, []))

    def test_the_8_dec_folder_is_only_read(self):
        c = client(FakeMonid(), old=OldCalls(self.old))
        for q in "abcd":
            try:
                c.call(PAID, {"body": {"q": q}})
            except NoCall:
                pass
        self.assertEqual(self.snapshot(), self.before)
        self.assertEqual(os.listdir(os.path.join(self.old, "replies")), ["k1.old-1.json"])

    def test_no_8_dec_folder_is_no_saved_replies(self):
        self.assertEqual(OldCalls(os.path.join(self.old, "none")).reply_file, {})


class MonidOverHttps(unittest.TestCase):
    def requests(self, *replies):
        sent, left = [], list(replies)

        def request(method, path, payload=None):
            sent.append((method, path, payload))
            reply = left.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        return request, sent

    def send(self, request, on_run=lambda run_id: None):
        return Monid(request, sleep=lambda s: None).send("apify", "/paid", {"body": {"q": 1}}, on_run)

    def test_one_post_to_v1_run_with_provider_endpoint_and_input(self):
        request, sent = self.requests({"runId": "r1", "status": "COMPLETED", "output": 7})
        runs = []
        self.assertEqual(self.send(request, runs.append)["output"], 7)
        self.assertEqual(sent, [("POST", "/v1/run", {"provider": "apify", "endpoint": "/paid",
                                                     "input": {"body": {"q": 1}}})])
        self.assertEqual(runs, ["r1"])

    def test_a_run_that_is_not_final_is_polled_until_it_is(self):
        request, sent = self.requests({"runId": "r1", "status": "SOMETHING_NEW"}, {"runId": "r1"},
                                      {"runId": "r1", "status": "FAILED", "output": None})
        self.assertEqual(self.send(request)["status"], "FAILED")
        self.assertEqual([m for m, _, _ in sent], ["POST", "GET", "GET"])
        self.assertEqual(sent[1][1], "/v1/runs/r1")

    def test_an_error_while_polling_keeps_polling(self):
        request, sent = self.requests({"runId": "r1", "status": "RUNNING"}, RateLimited("rate limited"),
                                      Refused("refused: HTTP 500"), OSError(),
                                      {"runId": "r1", "status": "COMPLETED", "output": 7})
        self.assertEqual(self.send(request)["output"], 7)
        self.assertEqual(len(sent), 5)

    def test_the_wait_monid_names_is_read(self):
        from wpe3.monid import wait_named
        self.assertEqual(wait_named({"errorCode": "RATE_LIMITED", "message": "Rate limited. Retry after 39166s."}), 39166)
        self.assertIsNone(wait_named({"errorCode": "RATE_LIMITED"}))

    def test_a_refused_first_request_is_raised(self):
        request, _ = self.requests(RateLimited("rate limited"))
        with self.assertRaises(RateLimited):
            self.send(request)

    def test_a_runs_record_is_asked_for_by_its_id(self):
        request, sent = self.requests({"status": "COMPLETED", "output": 7, "cost": {"value": 0.04}})
        record = Monid(request, sleep=lambda s: None).record("r9")
        self.assertEqual((sent, record["output"]), ([("GET", "/v1/runs/r9", None)], 7))

    def test_a_run_that_never_finishes_keeps_its_run_id_for_the_next_run(self):
        monid = Monid(lambda method, path, payload=None: {"runId": "r1", "status": "RUNNING"}, sleep=lambda s: None)
        c = client(monid)
        with self.assertRaises(NoCall):
            c.call(PAID, {"body": {}})
        self.assertEqual(c.store.open_run(call_key(PAID, {"body": {}})), "r1")

    def test_the_real_transport_goes_to_api_monid_ai_with_the_key_from_the_environment(self):
        import inspect
        import wpe3.monid as monid
        self.assertEqual(monid.API, "https://api.monid.ai")
        self.assertIn('os.environ["MONID_API_KEY"]', inspect.getsource(monid._request))


class Bell(unittest.TestCase):
    def test_no_new_calls_after_the_bell(self):
        fake = FakeMonid([("/paid", "a", {"x": 1})])
        clock = [0]
        c = client(fake, bell=10, now=lambda: clock[0])
        c.call(PAID, {"body": {"q": "a"}})
        clock[0] = 10
        with self.assertRaises(NoCall):
            c.call(PAID, {"body": {"q": "b"}})
        self.assertEqual(len(fake.sent), 1)
        self.assertEqual(c.call(PAID, {"body": {"q": "a"}}).output, {"x": 1})   # saved replies still read


    def test_a_call_that_waited_for_an_answer_past_the_bell_is_not_sent(self):
        clock = [0]

        def slow_answer(question):
            clock[0] = 10                                # the bell rings while the user answers
            return "Approve"
        fake = FakeMonid()
        c = client(fake, ask=slow_answer, bell=10, now=lambda: clock[0])
        for _ in range(20):
            c.stops.count(PAID, 0)
        with self.assertRaises(NoCall):
            c.call(PAID, {"body": {}})
        self.assertEqual((fake.sent, c.budget.held), ([], 0))


class CallTypeStop(unittest.TestCase):
    def stops(self, **answer):
        ask = answers(**answer)
        return Stops(ask), ask

    def test_stops_at_20_calls_with_0_names(self):
        stops, ask = self.stops()
        for _ in range(19):
            stops.count(PAID, 0)
        self.assertTrue(stops.allow(PAID))
        stops.count(PAID, 0)
        self.assertFalse(stops.allow(PAID))
        self.assertEqual(len(ask.asked), 1)
        self.assertFalse(stops.allow(PAID))              # stays stopped, not asked again
        self.assertEqual(len(ask.asked), 1)
        self.assertTrue(stops.allow(FREE))               # only that call type stops

    def test_repeats_are_checked_only_after_20_calls(self):
        stops, _ = self.stops()
        for _ in range(19):
            stops.count(PAID, 8, 8)
        self.assertTrue(stops.allow(PAID))
        stops.count(PAID, 8, 8)
        self.assertFalse(stops.allow(PAID))

    def test_stops_only_at_more_than_20_percent_repeats(self):
        exactly, _ = self.stops()
        over, _ = self.stops()
        for _ in range(20):
            exactly.count(PAID, 5, 1)                    # 20%
            over.count(PAID, 100, 21)                    # 21%
        self.assertTrue(exactly.allow(PAID))
        self.assertFalse(over.allow(PAID))

    def test_approve_resets_that_tools_count_to_0_and_it_continues(self):
        stops, ask = self.stops(stopped="Approve")
        for _ in range(20):
            stops.count(PAID, 0)
        self.assertTrue(stops.allow(PAID))
        self.assertEqual(stops.counts["apify:/paid"], [0, 0, 0])
        for _ in range(19):
            stops.count(PAID, 0)
        self.assertTrue(stops.allow(PAID))
        self.assertEqual(len(ask.asked), 1)
        stops.count(PAID, 0)
        self.assertTrue(stops.allow(PAID))               # asked and approved a second time
        self.assertEqual(len(ask.asked), 2)

    def test_any_other_answer_leaves_the_tool_stopped(self):
        stops, _ = self.stops(stopped="yes")
        for _ in range(20):
            stops.count(PAID, 0)
        self.assertFalse(stops.allow(PAID))

    def test_a_tool_waiting_for_its_answer_does_not_hold_up_other_tools(self):
        asked, answer = threading.Event(), threading.Event()

        def ask(question):
            asked.set()
            answer.wait()
            return "Approve"
        stops = Stops(ask)
        for _ in range(20):
            stops.count(PAID, 0)
        waiting = threading.Thread(target=stops.allow, args=(PAID,))
        waiting.start()
        asked.wait()
        self.assertTrue(stops.allow(FREE))               # PAID is stopped and unanswered
        stops.count(FREE, 3)
        answer.set()
        waiting.join()
        self.assertTrue(stops.allow(PAID))

    def test_a_stopped_call_type_sends_no_calls(self):
        fake = FakeMonid()
        c = client(fake)
        for _ in range(20):
            c.stops.count(PAID, 0)
        with self.assertRaises(NoCall):
            c.call(PAID, {"body": {}})
        self.assertEqual(fake.sent, [])


if __name__ == "__main__":
    unittest.main()
