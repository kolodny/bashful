"""The command's stdout and stderr go through pipes copied to ours, so the
summary line can go first when nothing was written yet. Output of the first
HOLD seconds waits, so the line can still go first. Not used on a terminal:
programs there need to see one.

Windows: select() takes only sockets, so a thread per pipe reads it, and a
background job's pipes are handed to a copier process (there's no fork).
"""
import os, select, signal, subprocess, sys, threading, time

HOLD = 0.5   # released at once when the command ends
WIN = os.name == 'nt'

# The Windows copier: reads each inherited pipe handle until it closes, writing to fd 1 or 2.
COPIER = r'''
import msvcrt, os, sys, threading
def copy(h, to):
    fd = msvcrt.open_osfhandle(h, os.O_RDONLY)
    while True:
        try:
            data = os.read(fd, 1 << 16)
        except OSError:
            return
        if not data:
            return
        try:
            while data:
                data = data[os.write(to, data):]
        except OSError:
            return
ts = [threading.Thread(target=copy, args=(int(h), int(to))) for h, to in (a.split(':') for a in sys.argv[1:])]
for t in ts:
    t.start()
for t in ts:
    t.join()
'''


class Relay:
    def __init__(self):
        a, b = os.fstat(1), os.fstat(2)
        out = os.pipe()
        # Windows reports 0/0 for every pipe, so it can't tell; separate pipes keep stderr stderr.
        same = (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino) and not (WIN and not a.st_ino)
        err = out if same else os.pipe()   # one pipe keeps their order
        self.out, self.err = out[1], err[1]
        self.open = {out[0]: 1, err[0]: 2}
        self.sent = False
        self.held = []          # [(fd, data)] written during the first HOLD seconds
        self.hold_until = None
        self.stopping = False
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self.tick if WIN else self.copy, daemon=True)
        self.readers = []       # Windows: a thread per pipe
        self.last = 0           # Windows: when data last came
        self.handed = {}        # Windows: pipes given to the copier, fd -> 1 or 2

    def started(self):
        """Call once the command holds the write ends."""
        for fd in {self.out, self.err}:
            os.close(fd)
        self.hold_until = time.time() + HOLD
        if WIN:
            self.readers = [threading.Thread(target=self.pull, args=(fd,), daemon=True) for fd in list(self.open)]
            for t in self.readers:
                t.start()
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

    def pull(self, fd):
        """Windows: read one pipe until it closes."""
        while fd in self.open:
            try:
                data = os.read(fd, 1 << 16)
            except OSError:
                data = b''
            self.last = time.time()
            if not self.deliver(fd, data):
                return

    def tick(self):
        """Windows: release held output once the hold is over."""
        while not self.stopping and any(t.is_alive() for t in self.readers):
            time.sleep(0.05)
            if self.held and time.time() >= self.hold_until:
                with self.lock:
                    self.release()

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
        self.deliver(fd, os.read(fd, 1 << 16))

    def deliver(self, fd, data):
        """Hold or write data read from fd; b'' closes it. False once fd is closed."""
        with self.lock:
            if fd not in self.open:   # Windows: handed off, but this read came first
                try:
                    while data:
                        data = data[os.write(self.handed[fd], data):]
                except (OSError, KeyError):
                    pass
                return False
            try:
                if data and not self.sent and time.time() < self.hold_until:
                    self.held.append((self.open[fd], data))
                    return True
                if data:
                    self.release()
                    self.sent = True
                    while data:
                        data = data[os.write(self.open[fd], data):]
                    return True
            except OSError:   # our reader is gone: let the writers get SIGPIPE, as without us
                pass
            os.close(fd)
            del self.open[fd]
            return False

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
        if not self.thread.ident:   # the command never started
            return
        if WIN:   # the pipes end soon after the command; a background job's stay open
            while any(t.is_alive() for t in self.readers) and time.time() - self.last < 0.1:
                time.sleep(0.01)
        self.stopping = True
        self.thread.join()

    def handoff(self):
        """A background job still holding the pipes gets a child that copies until it closes them."""
        if WIN:
            return self.win_handoff()
        if self.thread.ident and self.open and os.fork() == 0:
            for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(s, signal.SIG_DFL)
            self.copy(stop=False)
            self.release()
            os._exit(0)

    def win_handoff(self):
        """Windows: the pipes still open go to a copier process with their handles."""
        import msvcrt
        with self.lock:
            if not self.thread.ident or not self.open:
                return
            args = []
            for fd, to in self.open.items():
                h = msvcrt.get_osfhandle(fd)
                os.set_handle_inheritable(h, True)
                args.append('%d:%d' % (h, to))
            try:
                subprocess.Popen([sys.executable, '-I', '-c', COPIER] + args, close_fds=False,
                                 stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
            except OSError:
                return
            self.handed = dict(self.open)
            self.open.clear()   # our readers stop after their next read

    def release_and_handoff(self):
        with self.lock:
            self.release()   # held output, after the line
        self.handoff()

def relay():
    try:
        return None if os.isatty(1) or os.isatty(2) else Relay()
    except OSError:   # stdout or stderr closed
        return None
