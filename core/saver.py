"""Saves a stream's first HEAD bytes to <part>.<ext> and its last TAIL bytes to
<part>.tail.<ext>, at most LIMIT bytes per run.
"""
import os, shutil

LIMIT = 1 << 30
HEAD = TAIL = 100 << 20
SLOW = 2   # seconds: a quicker run is cheap to repeat, so its folder isn't named
NOTE = ('Some output was not saved: each part keeps its first 100 MB in .out/.err and its last '
        '100 MB in .tail.out/.tail.err, and a run keeps 1 GB at most.')


class Run:
    def __init__(self):
        self.left = LIMIT
        self.dropped = False


class Stream:
    def __init__(self, run, base, ext):
        self.run, self.base, self.ext = run, base, ext   # base(): the part's path without extension
        self.files = {}
        self.head = self.tail = 0   # bytes in each file
        self.pos = None             # once the tail file is full: where the next byte goes in it
        self.total = self.lines = 0

    def path(self, which):
        return self.base() + ('.tail.' if which == 'tail' else '.') + self.ext

    def put(self, which, at, data):
        f = self.files.get(which)
        if f is None:
            p = self.path(which)
            f = self.files[which] = open(p, 'r+b' if os.path.exists(p) else 'w+b')
        f.seek(at)
        f.write(data)
        f.flush()

    def write(self, data):
        self.total += len(data)
        self.lines += data.count(b'\n')
        n = min(len(data), HEAD - self.head, self.run.left)
        if n > 0:
            self.put('head', self.head, data[:n])
            self.head += n
            self.run.left -= n
            data = data[n:]
        if not data:
            return
        if self.head < HEAD:   # the run's limit
            self.run.dropped = True
            return
        if self.pos is None:
            n = min(len(data), TAIL - self.tail, self.run.left)
            if n:
                self.put('tail', self.tail, data[:n])
                self.tail += n
                self.run.left -= n
                data = data[n:]
            if not data:
                return
            self.run.dropped = True
            if not self.tail:
                return
            self.pos = 0
        self.run.dropped = True
        k = self.tail   # the tail file is a ring of k bytes until finish()
        if len(data) > k:
            self.pos = (self.pos + len(data) - k) % k
            data = data[-k:]
        first = data[:k - self.pos]
        self.put('tail', self.pos, first)
        if len(first) < len(data):
            self.put('tail', 0, data[len(first):])
        self.pos = (self.pos + len(data)) % k

    def close(self):
        for f in self.files.values():
            f.close()
        self.files = {}

    def finish(self):
        """Put the tail file in order."""
        self.close()
        if self.pos:
            with open(self.path('tail'), 'r+b') as f:
                d = f.read()
                f.seek(0)
                f.write(d[self.pos:] + d[:self.pos])
            self.pos = 0


def claim(root, make=os.mkdir):
    """Create root/<n> with make, n one past the highest; a run racing for n gets the next."""
    os.makedirs(root, exist_ok=True)
    n = max([int(x) for x in os.listdir(root) if x.isdigit()] or [0]) + 1
    while True:
        p = root + '/' + str(n)   # not os.sep: the shell reads the path
        try:
            make(p)
            return p
        except FileExistsError:
            n += 1


def move_into(src, dst):
    """Move folder src's files into the empty folder dst."""
    try:
        os.rename(src, dst)   # replaces an empty folder, except on Windows
    except OSError:   # copy: a moved file would still get a background job's late output
        for n in os.listdir(src):
            shutil.copy2(os.path.join(src, n), os.path.join(dst, n))


def shown(path):
    """path/ as $BASHFUL_ROOT/<run>/ when it's a run in that folder, with the value once per
    SessionStart (new, resumed, cleared or compacted conversation)."""
    root = os.environ.get('BASHFUL_ROOT')
    if not root or os.path.dirname(path) != root:
        return path + '/'
    s = '$BASHFUL_ROOT/%s/' % os.path.basename(path)
    started = os.environ.get('BASHFUL_STARTED')
    seen = os.path.join(root, '.announced')
    try:
        with open(seen) as f:
            last = f.read()
    except OSError:
        last = None
    if started and last != started:
        with open(seen, 'w') as f:
            f.write(started)
        s += ' (BASHFUL_ROOT=%s)' % root
    return s
