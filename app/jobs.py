"""Background jobs with progress, cancel and a list of problems."""
import ctypes, itertools, sys, threading, time, traceback
from collections import deque
from concurrent.futures import ThreadPoolExecutor

jobs, _ids, _lock = {}, itertools.count(1), threading.Lock()


class Job:
    def __init__(self, kind, title):
        self.id, self.kind, self.title = next(_ids), kind, title
        self.state, self.phase = "running", "Starting"
        self.total = self.done = self.failed = self.skipped = 0
        self.weight_total = self.weight_done = 0.0   # bytes or seconds, for a fair time estimate
        self.lanes = {}      # work that runs side by side, each kind at its own speed: name -> [weight in total, weight done]
        self.active, self.problems, self.result = {}, deque(maxlen=300), {}
        self.started, self.work_started, self.ended = time.time(), None, None
        self._cancel, self._l = threading.Event(), threading.Lock()

    def cancelled(self):
        return self._cancel.is_set()

    def cancel(self):
        self._cancel.set()

    def begin(self, phase, total, weight=0, lanes=None):
        self.lanes = {k: [w, 0.0] for k, w in (lanes or {}).items()}
        self.phase, self.total, self.weight_total, self.work_started = phase, total, weight, time.time()
        self.done, self.weight_done = 0, 0.0       # a job can have several steps, each counted on its own

    def problem(self, name, msg):
        with self._l:
            self.problems.append({"name": name, "error": str(msg)[-300:]})

    def step(self, weight=0, ok=True, lane=None):
        with self._l:
            self.done += 1
            self.weight_done += weight
            if lane in self.lanes:
                self.lanes[lane][1] += weight
            self.failed += not ok

    def note(self, key, name=None, frac=0, weight=0, lane=None):
        with self._l:
            if name is None:
                self.active.pop(key, None)
            else:
                old = self.active.get(key, {})      # later notes on the same file only say how far it is
                self.active[key] = {"name": name, "frac": round(frac, 3), "weight": weight or old.get("weight", 0), "lane": lane or old.get("lane")}

    def _eta(self):
        """Seconds left. Kinds of work that run side by side are timed apart, and the slowest one counts: a few hundred
        photos done in the first minute say nothing about the long videos still being read."""
        if self.state != "running" or not self.work_started or not self.weight_total:
            return None
        el = time.time() - self.work_started
        out = []
        for lane, (total, done) in (self.lanes or {None: (self.weight_total, self.weight_done)}).items():
            left = total - done
            if left <= 0:
                continue
            done += sum(a["frac"] * a["weight"] for a in self.active.values() if a["lane"] == lane)
            if done <= 0 or (el < 20 and done < total * 0.1):      # too early to tell
                return None
            out.append(el * (total - done) / done)
        return max(out, default=None)

    def public(self):
        with self._l:
            return {"id": self.id, "kind": self.kind, "title": self.title, "state": self.state, "phase": self.phase,
                    "total": self.total, "done": self.done, "failed": self.failed, "skipped": self.skipped,
                    "eta": self._eta(), "elapsed": (self.ended or time.time()) - self.started,
                    "active": [{"name": a["name"], "frac": a["frac"]} for a in list(self.active.values())[:12]], "problems": list(self.problems)[-50:],
                    "result": dict(self.result)}


def start(kind, title, fn):
    with _lock:
        old = next((j for j in jobs.values() if j.kind == kind and j.state == "running"), None)
        if old:
            raise RuntimeError(f"{old.title} is still running. Wait until it is finished, or stop it under Activity")
        j = Job(kind, title)
        jobs[j.id] = j

    def go():
        if sys.platform == "win32":     # do not let Windows fall asleep mid-job
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
        try:
            fn(j)
            j.state = "cancelled" if j.cancelled() else "done"
        except Exception as e:
            traceback.print_exc()
            j.problem(title, e)
            j.state = "failed"
        j.active.clear()
        j.ended = time.time()
    threading.Thread(target=go, daemon=True).start()
    return j


def run_parallel(groups):
    """groups: [(workers, items, fn)] - all groups run side by side."""
    pools = []
    for n, items, fn in groups:
        ex = ThreadPoolExecutor(n)
        pools.append((ex, [ex.submit(fn, i) for i in items]))
    for ex, fs in pools:
        for f in fs:
            f.result()
        ex.shutdown()
