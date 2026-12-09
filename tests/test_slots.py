import threading, time
from wpe3 import monid as m


class Slow:
    def __init__(self):
        self.out = 0; self.most = 0; self.lock = threading.Lock()

    def send(self, provider, endpoint, tool_input, on_run=None):
        with self.lock:
            self.out += 1; self.most = max(self.most, self.out)
        time.sleep(0.05)
        with self.lock:
            self.out -= 1
        return {"ok": True}


def test_never_more_than_max_out_at_once(monkeypatch):
    monkeypatch.setattr(m, "MAX_OUT", 3)
    client = m.Client.__new__(m.Client)
    client.slots = threading.BoundedSemaphore(m.MAX_OUT)
    client.bell, client.now, client.monid = time.time() + 60, time.time, Slow()

    def one():
        client.take_slot()
        client.send_in_slot("p", "/e", {}, on_run=None)

    threads = [threading.Thread(target=one) for _ in range(12)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert client.monid.most == 3


def test_bell_ends_the_wait():
    client = m.Client.__new__(m.Client)
    client.slots = threading.BoundedSemaphore(1)
    client.slots.acquire()
    client.bell, client.now = time.time() - 1, time.time
    try:
        client.take_slot()
        assert False
    except m.NoCall as why:
        assert "bell" in str(why)
