"""The command's stdout and stderr go through pipes copied to ours, so the
summary line can go first when nothing was written yet. Output of the first
HOLD seconds waits, so the line can still go first. Not used on a terminal:
programs there need to see one.
"""
import os, select, signal, threading, time

HOLD = 0.5   # released at once when the command ends


class Relay:
    def __init__(self):
        a, b = os.fstat(1), os.fstat(2)
        out = os.pipe()
        err = out if (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino) else os.pipe()   # one pipe keeps their order
        self.out, self.err = out[1], err[1]
        self.open = {out[0]: 1, err[0]: 2}
        self.sent = False
        self.held = []          # [(fd, data)] written during the first HOLD seconds
        self.hold_until = None
        self.stopping = False
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self.copy, daemon=True)

    def started(self):
        """Call once the command holds the write ends."""
        for fd in {self.out, self.err}:
            os.close(fd)
        self.hold_until = time.time() + HOLD
        self.thread.start()

    def copy(self, stop=True):
        """Until the pipes close, or with stop until stop(); then the caller releases what's held."""
        while self.open:
            ready = select.select(list(self.open), [], [], 0.05)[0]
            if self.held and time.time() >= self.hold_until:
                with self.lock:
                    self.release()
            if not ready and stop and self.stopping:
                return
            for fd in ready:
                self.forward(fd)

    def release(self):
        """Write the held output (with the lock held)."""
        if self.held:
            self.sent = True
        for to, data in self.held:
            try:
                while data:
                    data = data[os.write(to, data):]
            except OSError:
                pass
        self.held = []

    def forward(self, fd):
        data = os.read(fd, 1 << 16)
        with self.lock:
            try:
                if data and not self.sent and time.time() < self.hold_until:
                    self.held.append((self.open[fd], data))
                    return
                if data:
                    self.release()
                    self.sent = True
                    while data:
                        data = data[os.write(self.open[fd], data):]
                    return
            except OSError:   # our reader is gone: let the writers get SIGPIPE, as without us
                pass
            os.close(fd)
            del self.open[fd]

    def first(self, text):
        """Write text to stderr if nothing else was written yet."""
        with self.lock:
            if self.sent:
                return False
            self.sent = True
            try:
                os.write(2, text.encode())
            except OSError:
                pass
            self.release()
            return True

    def stop(self):
        if self.thread.ident:   # else the command never started
            self.stopping = True
            self.thread.join()

    def handoff(self):
        """A background job still holding the pipes gets a child that copies until it closes them."""
        if self.thread.ident and self.open and os.fork() == 0:
            for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(s, signal.SIG_DFL)
            self.copy(stop=False)
            self.release()
            os._exit(0)

    def release_and_handoff(self):
        with self.lock:
            self.release()   # held output, after the line
        self.handoff()

def relay():
    try:
        return None if os.isatty(1) or os.isatty(2) else Relay()
    except OSError:   # stdout or stderr closed
        return None
