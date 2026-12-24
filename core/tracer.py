"""Usage: tracer.py <output root> <label> <shell> <shell args...>   (via boot.py; Python 3.6+)

Runs the shell under strace and keeps <output root>/<n> up to date: one part per
process (split at exec) with its argv, where fds 0-2 pointed, what it wrote to
stdout and stderr, and its exit.
"""
import ctypes, glob, os, re, shlex, shutil, signal, subprocess, sys, tempfile, time

root, label = sys.argv[1], sys.argv[2]
out_dir = None   # root/<n>, claimed once there are two parts
cmd = sys.argv[3:]

def note(text):
    try:  # stderr may be closed
        sys.stderr.write(text)
        sys.stderr.flush()
    except Exception:
        pass

try:
    tmp = tempfile.mkdtemp(prefix=f'bashful-trace-{os.getpid()}-')
except OSError as e:   # e.g. disk full
    if os.environ.get('BASHFUL_DEBUG'):
        note(f'[bashful] not tracing: {e}\n')
    os.execvp(cmd[0], cmd)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from relay import relay
import saver
rl = relay()
told = False   # the folder was named
window = None   # when unseen output began waiting for a line
said = 0        # lines naming parts

inherited = {}
for fd, own in (('0', 0), ('1', rl and rl.out or 1), ('2', rl and rl.err or 2)):
    try:
        inherited[fd] = os.readlink(f'/proc/self/fd/{own}')
    except OSError:
        pass

class Stopped(Exception):
    pass

def on_signal(signum, frame):
    raise Stopped(signum)

for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(s, on_signal)

user_cmd = label or cmd[-1] if len(cmd) > 2 and re.match(r'-\w*c$', cmd[-2]) else ' '.join(cmd)

began = time.time()
proc = subprocess.Popen(['strace', '-ff', '-q', '-ttt', '-y', '-xx', '-s', str((1 << 30) - 1),
                         '-e', 'trace=execve,write,writev,dup2,dup3,clone,clone3,fork,vfork',
                         # Contents only for fds 1 and 2, as a dump after the call: with them in the
                         # call, a program writing a big file filled the disk with its hex copy.
                         '-e', 'raw=write,writev', '-e', 'write=1,2',
                         '-o', f'{tmp}/t'] + cmd, stdout=rl and rl.out, stderr=rl and rl.err)
if rl:
    rl.started()

HEX = r'(?:\\x[0-9a-f]{2})*'
str_re = re.compile(rf'"({HEX})"')
exec_re = re.compile(rf'^execve\("{HEX}", \[(.*?)\](?:, | /\*).*\)\s+= (0|-1 \w+)')
fork_re = re.compile(r'^(?:clone3?|v?fork)\(.*\)\s+= (\d+)$')
dup_re = re.compile(rf'^dup[23]\(.* = ([012])<({HEX})>$')
io_re = re.compile(r'^writev?\(0x([0-9a-f]+), ')
dump_re = re.compile(r'^ \| [0-9a-f]{5,}  ((?:[0-9a-f]{2} ){1,8})(?: ((?:[0-9a-f]{2} ){1,8}))?')   # 16 bytes in two groups
exit_re = re.compile(r'^\+\+\+ (?:exited with (\d+)|killed by (SIG\w+))')
hexd = lambda h: bytes.fromhex(h.replace('\\x', ''))
hexs = lambda h: hexd(h).decode(errors='replace')
shell = os.path.basename(cmd[0])
try:
    fallocate = ctypes.CDLL(None, use_errno=True).fallocate64
    fallocate.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_longlong, ctypes.c_longlong]
except (OSError, AttributeError):
    fallocate = None


def free(f):
    """strace's log holds a hex copy of what went to stdout and stderr: free what was read."""
    if fallocate:
        fallocate(f.fileno(), 3, 0, f.tell())   # FALLOC_FL_KEEP_SIZE | FALLOC_FL_PUNCH_HOLE


class Tracer:

    def __init__(self):
        self.root = None
        self.readers = {}       # pid -> [file, partial line]
        self.waiting = {}       # pid -> lines read before its parent's fork line
        self.state = {}         # pid -> {'fds', 'owner', 'prog'} (owner: for threads)
        self.known = {}         # child pid -> (fds, owner, prog, started) from the parent's fork
        self.phases = {}        # pid -> [part, ...]
        self.execs = {}
        self.start, self.parent = {}, {}
        self.parts = []         # in creation order (file numbering)
        self.root_exit = None
        self.dir = os.path.join(tmp, 'staged')   # moved to out_dir once there are two parts
        os.makedirs(self.dir)
        self.dir_ready = False
        self.dirty = False
        self.run = saver.Run()

    def poll(self):
        for path in glob.glob(f'{tmp}/t.*'):
            pid = int(path.rsplit('.', 1)[1])
            if pid not in self.readers:
                self.readers[pid] = [open(path, 'r+b'), b'', False]   # file, partial line, done
        if self.root is None and self.readers:
            self.root = self.find_root()
            self.known[self.root] = (dict(inherited), None, None, None)
        for pid, r in list(self.readers.items()):
            if r[2]:
                continue
            chunk = r[0].read(64 << 20)   # strace can be far ahead
            if not chunk:
                continue
            free(r[0])
            r[1] += chunk
            *lines, r[1] = r[1].split(b'\n')
            for raw in lines:
                line = raw.decode(errors='replace')
                self.feed(pid, line)
                if ' +++ exited with ' in line or ' +++ killed by ' in line:
                    r[0].seek(0, 2)
                    free(r[0])
                    r[0].close()   # else thousands of processes exhaust our fds
                    r[2] = True
                    break
            self.flush(pid)
        if self.dirty:
            self.write_index()

    def find_root(self):
        try:
            for t in os.listdir(f'/proc/{proc.pid}/task'):
                with open(f'/proc/{proc.pid}/task/{t}/children') as f:
                    kids = f.read().split()
                if kids:
                    return int(kids[0])
        except OSError:
            pass
        return min(self.readers)

    def feed(self, pid, line):
        if pid not in self.state:
            if pid not in self.known:
                self.waiting.setdefault(pid, []).append(line)   # parent's fork line not read yet
                return
            fds, owner, prog, started = self.known.pop(pid)
            self.state[pid] = {'fds': fds, 'owner': owner}
            if owner is None:
                self.start[pid] = started
                self.new_phase(pid, started, fds, prog=prog)
        self.handle(pid, line)

    def new_phase(self, pid, ts, fds, argv=None, prog=None):
        P = {'pid': pid, 'ts': ts, 'argv': argv, 'failed': None, 'fds': dict(fds), 'exit': None,
             'root_shell': False, 'lazy_ts': False, 'prog': os.path.basename(argv[0]) if argv else prog,
             'n': None, 'base': None, 'nout': 0, 'nerr': 0, 'lout': 0, 'lerr': 0, 'streams': {},
             'alive': True, 'forked': False, 'last': None, 'named': False}
        self.phases.setdefault(pid, []).append(P)
        if argv is not None and not P['root_shell']:
            self.dirty = True
        return P

    def part_name(self, P, n=None):
        name = shell if P['root_shell'] else (os.path.basename(P['argv'][0]) if P['argv'] else
                                              os.path.basename(P['failed'][0]) if P['failed'] else P['prog'] or shell)
        return f"{n or P['n']}-{re.sub(r'[^A-Za-z0-9._+-]', '_', name)[:40] or 'x'}"

    def rename(self, P, base):
        self.close(P)
        for ext in ('out', 'err', 'tail.out', 'tail.err'):
            old = f"{self.dir}/{P['base']}.{ext}"
            if os.path.exists(old):
                os.replace(old, f"{self.dir}/{base}.{ext}")
        P['base'] = base
        self.dirty = True

    def materialize(self, P):
        if P['n'] is not None:
            return
        P['n'] = len(self.parts) + 1
        P['base'] = self.part_name(P)
        self.parts.append(P)
        self.dirty = True
        if len(self.parts) == 2 and not self.dir_ready:   # one process isn't worth a folder
            global out_dir
            out_dir = saver.claim(root)
            saver.move_into(self.dir, out_dir)
            self.dir, self.dir_ready = out_dir, True
            for Q in self.parts:
                self.close(Q)            # reopen under the new path on next write
        open(f"{self.dir}/{P['base']}.out", 'wb').close()

    def close(self, P):
        for s in P['streams'].values():
            s.close()

    def append(self, P, stream, data, ts):
        self.materialize(P)
        s = P['streams'].get(stream)
        if s is None:
            s = P['streams'][stream] = saver.Stream(self.run, lambda: f"{self.dir}/{P['base']}", stream)
        s.write(data)
        P['n' + stream] += len(data)
        P['l' + stream] += data.count(b'\n')
        P['last'] = ts
        self.dirty = True

    def flush(self, pid):
        """Save the dump read so far of the last write."""
        d = self.state.get(pid, {}).get('dump')
        if d and d[3]:
            self.append(d[0], d[1], bytes(d[3]), d[2])
            d[3] = bytearray()

    def handle(self, pid, line):
        st = self.state[pid]
        if line.startswith(' | '):   # the dump of a write to fd 1 or 2
            m = dump_re.match(line)
            if m and st.get('dump'):
                st['dump'][3] += bytes.fromhex(m.group(1) + (m.group(2) or ''))
            return
        if line.startswith(' * '):   # writev's buffer header
            return
        self.flush(pid)
        st['dump'] = None
        me = st['owner'] or pid
        fds = st['fds']
        ts, _, line = line.partition(' ')
        ts = float(ts) if ts.replace('.', '', 1).isdigit() else 0.0
        P = self.phases[me][-1]
        if P['ts'] is None and not P['lazy_ts']:
            P['ts'] = ts
        m = exit_re.match(line)
        if m:
            if st['owner'] is None:
                P['exit'] = m.group(1) or m.group(2)
                P['alive'] = False
                if pid == self.root:
                    sig = getattr(signal, m.group(2), None) if m.group(2) else None
                    self.root_exit = int(m.group(1)) if m.group(1) else 128 + int(sig or 1)
                if P['failed'] and P['argv'] is None:   # a program that never started
                    self.materialize(P)
                self.close(P)
                self.dirty = True
            return
        m = exec_re.match(line)
        if m:
            argv = [hexs(a) for a in str_re.findall(m.group(1))]
            if m.group(2) != '0':
                if P['failed'] is None:
                    P['failed'] = argv
                return
            self.execs[me] = self.execs.get(me, 0) + 1
            root_shell = me == self.root and self.execs[me] == 1
            if P['nout'] == 0 and P['nerr'] == 0 and not P['forked']:   # nothing seen yet: same part
                P['argv'], P['fds'], P['prog'], P['failed'] = argv, dict(fds), os.path.basename(argv[0]), None
                P['root_shell'] = root_shell
                if P['ts'] is None:
                    P['ts'] = ts
                if P['n'] is not None:
                    self.rename(P, self.part_name(P))
            else:
                P['exit'], P['alive'] = 'exec', False
                self.close(P)
                P = self.new_phase(me, ts, fds, argv)
                P['root_shell'] = root_shell
            if not P['root_shell']:
                self.materialize(P)
            return
        m = fork_re.match(line)
        if m:
            child = int(m.group(1))
            thread = 'CLONE_THREAD' in line
            self.known[child] = (dict(fds), me if thread else None, P['prog'], ts)
            if not thread:
                self.parent[child] = me
                P['forked'] = True
                if P['root_shell'] or P['argv'] is None:
                    # A shell's builtin output after a fork is a new part, so parts stay in time order.
                    if P['n'] is not None:
                        self.close(P)
                        P['alive'] = False
                        cont = self.new_phase(me, None, P['fds'], prog=P['prog'])
                        cont['root_shell'], cont['lazy_ts'] = P['root_shell'], True
                        cont['forked'] = True
                    else:
                        P['ts'], P['lazy_ts'] = None, True
            if child in self.waiting:   # its log was read before this fork line
                for queued in self.waiting.pop(child):
                    self.feed(child, queued)
            return
        m = dup_re.match(line)
        if m:
            fds[m.group(1)] = hexs(m.group(2))
            if (P['argv'] is None and not P['root_shell'] and P['n'] is None
                    and fds[m.group(1)].startswith('pipe:')):   # subshell wired into a pipeline
                P['fds'][m.group(1)] = fds[m.group(1)]
            return
        m = io_re.match(line)
        if not m:
            return
        fd = str(int(m.group(1), 16))
        if fd not in ('1', '2'):
            return
        target = fds.get(fd)
        # Classify by destination, not fd: shells do `>&2` by pointing fd 1 at stderr.
        o1, o2 = P['fds'].get('1'), P['fds'].get('2')
        if o1 == o2:
            stream = ('out' if fd == '1' else 'err') if target == o1 else None
        else:
            stream = 'out' if target == o1 else 'err' if target == o2 else None
        if stream is None:
            return
        if P['ts'] is None:
            P['ts'] = ts
        st['dump'] = [P, stream, ts, bytearray()]

    def ordered(self):
        """Parts in process-tree order, each process's parts and children by start time."""
        kids = {}
        for c, p in self.parent.items():
            kids.setdefault(p, []).append(c)
        out, seen = [], set()
        def walk(pid):
            if pid in seen:
                return
            seen.add(pid)
            items = [(P['ts'] if P['ts'] is not None else float('inf'), 0, P) for P in self.phases.get(pid, [])]
            items += [(self.start.get(c) or 0.0, 1, c) for c in kids.get(pid, [])]
            for ts, kind, x in sorted(items, key=lambda i: (i[0], i[1])):
                if kind == 0:
                    if x['n'] is not None:
                        out.append(x)
                else:
                    walk(x)
        if self.root is not None:
            walk(self.root)
        out += [P for P in self.parts if P not in out]
        return out

    def rows(self):
        pipes = {}
        labels = {'0': 'input', '1': 'output', '2': 'errors'}
        def where(t, own):
            if not t:
                return '?'
            for fd in [own] + [f for f in ('1', '2', '0') if f != own]:
                if t == inherited.get(fd):
                    return labels[fd]
            if t.startswith('pipe:'):
                if t not in pipes:
                    k = len(pipes)
                    pipes[t] = 'pipe ' + chr(ord('A') + k % 26) + (str(k // 26) if k >= 26 else '')
                return pipes[t]
            return t
        def describe(P):
            if P['root_shell']:
                return f'({shell} builtins)'
            if P['argv'] is not None:
                return ' '.join(shlex.quote(a) for a in P['argv'])
            if P['failed']:
                return ' '.join(shlex.quote(a) for a in P['failed']) + '   (could not run)'
            return f"({P['prog'] or shell} builtins, in a subshell)"
        rows = []
        for P in self.ordered():
            fds = P['fds']
            status = P['exit'] or ('running' if P['alive'] else '-')
            rows.append([P['base'], status,
                         where(fds.get('0'), '0'), where(fds.get('1'), '1'), where(fds.get('2'), '2'),
                         f"{P['lout']}/{P['lerr']}", f"{P['nout']}/{P['nerr']}", str(P['pid']), describe(P)])
        return rows

    def table(self):
        head = ['part', 'exit', 'stdin', 'stdout', 'stderr', 'lines out/err', 'bytes out/err', 'pid', 'command']
        rows = self.rows()
        widths = [max(len(str(r[i])) for r in rows + [head]) for i in range(len(head) - 1)]
        fmt = lambda r: '  '.join(str(c).ljust(w) for c, w in zip(r, widths)) + '  ' + r[-1]
        return [fmt(head)] + [fmt(r) for r in rows]

    def write_index(self, final=False):
        self.dirty = False
        if not self.dir_ready:
            return
        lines = [f'command: {user_cmd}', f'pid: {self.root}', f"status: {'finished' if final else 'running'}", '']
        lines += self.table()
        if any(P['exit'] == 'detached' for P in self.parts):
            lines += ['', '"detached": still running when the command ended; later output isn\'t saved.']
        if self.run.dropped:
            lines += ['', saver.NOTE]
        with open(f'{out_dir}/0-index.txt.tmp', 'w') as f:
            f.write('\n'.join(lines) + '\n')
        os.replace(f'{out_dir}/0-index.txt.tmp', f'{out_dir}/0-index.txt')

    def hidden(self, parts):
        """One of these parts wrote more than reached the reader."""
        return not rl or max(P['nout'] + P['nerr'] for P in parts) > rl.shown

    def worth(self):
        """Output was hidden, and repeating the run isn't cheap."""
        return time.time() - began >= saver.SLOW and self.hidden(self.parts)

    def tell(self):
        """Every window, one line naming the parts whose output hasn't reached the reader."""
        global told, window, said
        if not rl or said >= saver.LINES or not self.dir_ready:
            return
        unseen = [P for P in self.parts if not P['named'] and P['nout'] + P['nerr'] > rl.shown]
        now = time.time()
        if unseen and window is None:
            window = now
        if window is None or now - window < saver.WINDOW:
            return
        window = None
        if not unseen:
            return
        said += 1
        for P in unseen:
            P['named'] = True
        text = saver.heads_up([(P['base'], P['last'] - began, P['nout'] + P['nerr'], P['lout'] + P['lerr']) for P in unseen],
                              None if told else saver.shown(out_dir), said == saver.LINES)
        told = True
        if not rl.first(text):
            rl.say(text)

    def saved(self):
        names = [os.path.basename((P['argv'] or P['failed'])[0])   # programs, not shell builtins
                 for P in self.ordered() if not P['root_shell'] and (P['argv'] or P['failed'])]
        if len(names) > 4:
            names = names[:2] + [f'... {len(names) - 3} more', names[-1]]
        return f"[bashful] Each part ({', '.join(names)}) saved to {saver.shown(out_dir)}"

    def finish(self):
        for ps in self.phases.values():
            for P in ps:
                for s in P['streams'].values():
                    s.finish()
        if not self.dir_ready:
            return
        order = self.ordered()
        if not said:   # renumber to index order, in two steps to avoid name clashes; named parts keep their names
            for i, P in enumerate(order, 1):
                self.rename(P, f"tmp{i}-{P['base']}")
            for i, P in enumerate(order, 1):
                P['n'] = i
                self.rename(P, self.part_name(P))
        self.write_index(final=True)
        bad = [P for P in order[:-1] if not P['root_shell'] and P['exit'] not in (None, '0', 'exec', 'detached', 'SIGPIPE')]
        failed = [f"{P['base']} exited {P['exit']}" for P in bad]
        # A failure whose error didn't reach the reader: repeating the run won't show it either.
        worth = self.worth() or bad and self.hidden(bad)
        if len(failed) > 3:
            failed[2:] = [f'... {len(failed) - 2} more']
        if told or not worth:
            line = f"[bashful] {', '.join(failed)}.\n" if failed else ''
        else:
            line = self.saved() + (f". {', '.join(failed)}." if failed else '') + '\n'
        if line and not (rl and rl.first(line)):
            note(line)


tracer = Tracer()
stopped = None
broken = None

def safely(fn):
    """A bug here must not change the command's output or exit code."""
    global broken
    if broken:
        return
    try:
        fn()
    except Stopped:
        raise
    except Exception as e:
        broken = e
        note(f'[bashful] could not save partial output: {e!r}\n')

detached = False
try:
    # Done when the shell exits, as without bashful. strace would wait for
    # background processes too; SIGKILL detaches them at once (SIGTERM waits
    # for each to wake), and they keep running untraced.
    while proc.poll() is None:
        safely(tracer.poll)
        safely(tracer.tell)
        if tracer.root_exit is not None:
            try:
                proc.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                detached = True
                proc.kill()
                proc.wait()
            break
        time.sleep(0.05)
    safely(tracer.poll)
    rc = tracer.root_exit
    if rc is None:
        rc = proc.returncode if proc.returncode >= 0 else 128 - proc.returncode
except Stopped as e:   # Ctrl-C or kill: save what was traced
    stopped = e.args[0]
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, signal.SIG_IGN)
    try:
        proc.wait(timeout=2)
    except Exception:
        pass
    rc = 128 + stopped

if rl:
    try:
        rl.stop()
    except Exception:
        pass

if broken is None and not tracer.execs:   # strace never started the shell: safe to run it again
    shutil.rmtree(tmp, ignore_errors=True)
    if stopped:
        sys.exit(rc)
    if os.environ.get('BASHFUL_DEBUG'):
        note(f'[bashful] strace failed (exit {rc}), using PATH shims\n')
    if rl:
        rl.handoff()
    os.execv(sys.executable, [sys.executable, '-I', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'shimrun.py'), root, label] + cmd)

if detached:
    for phases in tracer.phases.values():
        for P in phases:
            if P['alive']:
                P['exit'], P['alive'] = 'detached', False
try:
    safely(tracer.finish)
    if rl:
        rl.handoff()
finally:
    shutil.rmtree(tmp, ignore_errors=True)
    os._exit(rc)
