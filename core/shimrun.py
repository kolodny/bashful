"""Usage: shimrun.py <output root> <label> <shell> <shell args...>   (via boot.py; Python 3.6+)

Fallback without strace: a cached folder first on PATH links every program
name on PATH to shim-wrapper, which saves each program's output and exit.
Misses builtins, programs run by path, and folders added to PATH during the
command.
"""
import hashlib, os, re, select, shlex, shutil, signal, stat, subprocess, sys, tempfile, threading, time

root, label = sys.argv[1], sys.argv[2]
out_dir = None   # root/<n>, claimed once the run is shown
cmd = sys.argv[3:]
here = os.path.dirname(os.path.abspath(__file__))
wrapper = os.path.join(here, 'shim-wrapper')
PREFIX = '[bashful] '
WIN = os.name == 'nt'   # native Python under MSYS: no symlinks, signals or os.execv
sys.path.insert(0, here)
from relay import relay
import saver


def note(msg):
    try:
        sys.stderr.write(msg)
        sys.stderr.flush()
    except Exception:
        pass


def untraced(reason):
    if os.environ.get('BASHFUL_DEBUG'):
        note(PREFIX + 'not tracing: %s\n' % reason)
    if WIN:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        os._exit(subprocess.call(cmd))
    os.execvp(cmd[0], cmd)


if hasattr(os, 'uname') and os.uname().sysname.startswith('MSYS'):
    untraced('MSYS2 Python: its fifos can leave background jobs hanging')   # Git Bash with Windows Python works

tools = {}
for t in ('tee', 'mkfifo', 'rm'):
    p = shutil.which(t)
    if not p:
        untraced('%s not found' % t)
    tools[t] = os.path.realpath(p)

path_dirs = [d for d in os.environ.get('PATH', '').split(os.pathsep) if d]
tmp_root = tempfile.gettempdir()


def private_dir(path):
    """Create path, or accept it only if it's ours and private (it's in a shared temp folder)."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(path)   # Windows: the temp folder is per user; no uid or mode bits
    if not stat.S_ISDIR(st.st_mode) or not WIN and (st.st_uid != os.getuid() or st.st_mode & 0o077):
        raise RuntimeError('%s is not a private folder' % path)
    return path


def starts_with_shebang(path):
    try:
        with open(path, 'rb') as f:
            return f.read(2) == b'#!'
    except OSError:
        return False


def shim_dir():
    """Links for this PATH, cached by PATH and its folders' mtimes."""
    h = hashlib.sha1(os.path.realpath(wrapper).encode())
    for d in path_dirs:
        try:
            m = os.stat(d).st_mtime_ns
        except OSError:
            m = 0
        h.update(('%s\0%d\0' % (d, m)).encode())
    base = private_dir(os.path.join(tmp_root, 'bashful-shims' if WIN else 'bashful-shims-%d' % os.getuid()))
    final = os.path.join(base, h.hexdigest()[:16])
    if os.path.isdir(final):
        return final
    build = tempfile.mkdtemp(prefix='.build-', dir=base)
    names = set()
    for d in path_dirs:
        try:
            entries = os.listdir(d)
        except OSError:
            continue
        for n in entries:
            p = os.path.join(d, n)
            if WIN:   # MSYS runs foo.exe as foo, and files starting with #!
                if n.lower().endswith('.exe'):
                    n = n[:-4]
                elif not starts_with_shebang(p):
                    continue
            if os.path.normcase(n) in names:
                continue
            if os.access(p, os.X_OK) and not os.path.isdir(p):
                names.add(os.path.normcase(n))
                if WIN:   # symlinks need admin; NTFS allows 1023 hardlinks per file
                    shutil.copyfile(wrapper, os.path.join(build, n))
                else:
                    try:
                        os.symlink(wrapper, os.path.join(build, n))
                    except FileExistsError:   # Cygwin: hostname and HOSTNAME.EXE on a case-insensitive disk
                        pass
    try:
        os.rename(build, final)
    except OSError:                       # another run built it first
        shutil.rmtree(build, ignore_errors=True)
    return final


bell = None   # read end of the fifo wrappers write their id to
try:
    shims = shim_dir()
    tmp = tempfile.mkdtemp(prefix='bashful-run-%d-' % os.getpid())
    fifos = os.path.join(tmp, 'fifos')
    staged = os.path.join(tmp, 'staged')   # moved to out_dir at the end
    os.mkdir(fifos)
    os.mkdir(staged)
    if not WIN:
        os.mkfifo(os.path.join(fifos, 'bell'))
        bell = os.open(os.path.join(fifos, 'bell'), os.O_RDWR | os.O_NONBLOCK)   # RDWR: never EOF
except Exception as e:   # e.g. disk full
    untraced('could not set up: %s' % e)

sh_paths = [shims, staged, fifos, tools['tee'], tools['mkfifo'], tools['rm']]
if WIN:
    sh_paths = subprocess.check_output(['cygpath', '-u'] + sh_paths, universal_newlines=True).splitlines()
owner = int(os.environ.pop('BASHFUL_OWNER', 0) or 0)   # Windows pid of the shell Claude Code holds
env = dict(os.environ)
env.update(zip(['BASHFUL_SHIM_DIR', 'BASHFUL_SHIM_RUN', 'BASHFUL_SHIM_FIFOS', 'BASHFUL_SHIM_TEE',
                'BASHFUL_SHIM_MKFIFO', 'BASHFUL_SHIM_RM'], sh_paths), BASHFUL_SHIM_DEPTH='0')
if not WIN:   # native Python can't read MSYS fifos: there tee writes the files
    env['BASHFUL_SHIM_BELL'] = os.path.join(fifos, 'bell')

script_at = len(cmd) - 1 if len(cmd) > 2 and re.match(r'-\w*c$', cmd[-2]) else None
user_cmd = label or cmd[-1] if script_at else ' '.join(cmd)

# Login profiles can put their own folders ahead of the shims, so the script re-adds them.
argv = list(cmd)
if script_at:
    argv[script_at] = 'export PATH=%s:"$PATH"; %s' % (shlex.quote(env['BASHFUL_SHIM_DIR']), argv[script_at])
else:
    env['PATH'] = shims + os.pathsep + env.get('PATH', '')


class Stopped(BaseException):   # not caught by safely()
    pass


def on_signal(signum, frame):
    raise Stopped(signum)


def read(path, mode='r'):
    try:
        with open(path, mode) as f:
            return f.read()
    except OSError:
        return None


def lines(path):
    n = 0
    try:
        with open(path, 'rb') as f:
            for chunk in iter(lambda: f.read(1 << 20), b''):
                n += chunk.count(b'\n')
    except OSError:
        return 0
    return n


def size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


metas = {}   # .meta path -> (mtime_ns, name, args)


def parts(folder):
    """[(id, mtime_ns, name, args)] in start order."""
    found = []
    for n in os.listdir(folder):
        if not n.endswith('.meta'):
            continue
        pid = n[:-5]
        p = os.path.join(folder, n)
        m = metas.get(p)
        if m is None:
            try:
                t = os.stat(p).st_mtime_ns
            except OSError:
                continue
            raw = read(p, 'rb') or b''
            head, _, rest = raw.partition(b'\n')
            m = (t, head.decode('utf-8', 'replace'), [a.decode('utf-8', 'replace') for a in rest.split(b'\0')[:-1]])
            if os.path.exists(os.path.join(folder, pid + '.out')):   # made after the .meta was written
                metas[p] = m
        found.append((pid,) + m)
    # By pid: pipeline stages start at nearly the same moment, but are forked left to right.
    found.sort(key=lambda x: (int(re.match(r'\d+', x[0]).group()), x[1]))
    return found


def show(args):
    return ' '.join(shlex.quote(a) for a in args).replace('\n', '\\n')


def table(folder, pids=None):
    """Rows for the index; with pids ({part name: id}), files already carry their part names."""
    rows = [('part', 'exit', 'lines out/err', 'bytes out/err', 'pid', 'command')]
    ps = parts(folder)
    final = pids is not None
    for k, (pid, _, name, args) in enumerate(ps, 1):
        label = pid if final else '%d-%s' % (k, name)
        shown_pid = (pids[pid] if final else pid).rsplit('.', 1)[-1]   # env-file.sh's ids are <stage pid>.<pid>
        base = os.path.join(folder, pid)
        ex = read(base + '.exit')
        ex = ex.strip() if ex else ('?' if final else 'running')
        c = [count(folder, pid, e) for e in ('out', 'err')]
        rows.append((label, ex, '%d/%d' % (c[0][0], c[1][0]), '%d/%d' % (c[0][1], c[1][1]), shown_pid, show([name] + args)))
    w = [max(len(r[c]) for r in rows) for c in range(len(rows[0]) - 1)]
    return ''.join('  ' + '  '.join(c.ljust(n) for c, n in zip(r, w)) + '  ' + r[-1] + '\n' for r in rows)


def count(folder, name, ext):
    """(lines, bytes) written to name's stdout or stderr."""
    s = streams.get((name, ext))
    if s:
        return s.lines, s.total
    p = os.path.join(folder, '%s.%s' % (name, ext))
    return lines(p), size(p)


GAPS = 'no strace: builtins, programs run by path and PATH additions are not listed\n'
frozen = None     # {file: size} once the run passed saver.LIMIT


def cap(folder):
    """Windows: past the limit, cut each file back to its size then; tee can't be told to stop."""
    global frozen
    files = sorted((n for n in os.listdir(folder) if n.endswith(('.out', '.err'))),
                   key=lambda n: (int(re.match(r'\d+', n).group()), n))   # start order
    if frozen is None:
        if sum(size(os.path.join(folder, n)) for n in files) <= saver.LIMIT:
            return
        frozen, left = {}, saver.LIMIT
        for n in files:
            frozen[n] = min(size(os.path.join(folder, n)), left)
            left -= frozen[n]
    for n in files:
        if size(os.path.join(folder, n)) > frozen.get(n, 0):
            os.truncate(os.path.join(folder, n), frozen.get(n, 0))


def owners():
    """Windows: the shell Claude Code holds, plus its parent when that is Git's bash.exe launcher,
    which is what Claude kills; the shell below it stays as an exec stub."""
    import ctypes
    from ctypes import wintypes
    class Entry(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('usage', wintypes.DWORD), ('pid', wintypes.DWORD),
                    ('heap', ctypes.c_void_p), ('module', wintypes.DWORD), ('threads', wintypes.DWORD),
                    ('ppid', wintypes.DWORD), ('priority', wintypes.LONG), ('flags', wintypes.DWORD),
                    ('exe', wintypes.WCHAR * 260)]
    k = ctypes.WinDLL('kernel32')
    k.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    snap = k.CreateToolhelp32Snapshot(2, 0)   # TH32CS_SNAPPROCESS
    found = {}
    e = Entry(); e.size = ctypes.sizeof(e)
    ok = k.Process32FirstW(ctypes.c_void_p(snap), ctypes.byref(e))
    while ok:
        found[e.pid] = (e.ppid, e.exe.lower())
        ok = k.Process32NextW(ctypes.c_void_p(snap), ctypes.byref(e))
    k.CloseHandle(snap)
    ppid, _ = found.get(owner, (0, ''))
    return [owner] + [ppid] * (found.get(ppid, (0, ''))[1] in ('bash.exe', 'sh.exe'))


def job_for(pid):
    """Windows: a Job Object holding the child, so killing it reaches every process it started,
    including orphans whose MSYS exec stub died (taskkill /T can't find them)."""
    import ctypes
    k = ctypes.WinDLL('kernel32')
    k.CreateJobObjectW.restype = ctypes.c_void_p
    k.OpenProcess.restype = ctypes.c_void_p
    k.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    made = k.CreateJobObjectW(None, None)
    h = k.OpenProcess(0x0101, False, pid)   # PROCESS_TERMINATE | PROCESS_SET_QUOTA
    ok = made and h and k.AssignProcessToJobObject(made, h)
    if h:
        k.CloseHandle(h)
    return made if ok else None


def kill_all(pid):
    """Windows: not taskkill, which can't start (0xC0000142) once Claude has killed the shell
    that owned our console."""
    import ctypes
    k = ctypes.WinDLL('kernel32')
    k.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    k.OpenProcess.restype = ctypes.c_void_p
    k.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    if job and k.TerminateJobObject(job, 1):
        return
    h = k.OpenProcess(0x0001, False, pid)   # PROCESS_TERMINATE
    if h:
        k.TerminateProcess(h, 1)
        k.CloseHandle(h)


def owner_gone():
    import ctypes
    k = ctypes.WinDLL('kernel32')
    k.OpenProcess.restype = ctypes.c_void_p
    k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    for pid in watched:
        h = k.OpenProcess(0x100000, False, pid)   # SYNCHRONIZE
        if not h:
            return True
        gone = k.WaitForSingleObject(h, 0) == 0
        k.CloseHandle(h)
        if gone:
            return True
    return False


def write_index(folder, status, pids=None):
    text = table(folder, pids)
    body = 'status: %s\ncommand: %s\npid: %d\n%s\n%s' % (status, user_cmd, child.pid, GAPS, text)
    if frozen is not None:
        body += '\nSaving stopped at 1 GB; later output was not saved.\n'
    if run.dropped:
        body += '\n' + saver.NOTE + '\n'
    p = os.path.join(folder, '0-index.txt')
    t = p + '.tmp'
    with open(t, 'w', newline='\n') as f:   # not CRLF on Windows
        f.write(body)
    os.replace(t, p)


live = False if WIN else None   # out_dir once linked there; False if it can't be
told = False   # the line went before any output
rl = relay()


def saved(ps, f):
    names = [p[2] for p in ps]
    if len(names) > 4:
        names = names[:2] + ['... %d more' % (len(names) - 3), names[-1]]
    return PREFIX + "Each part (%s) saved to %s" % (', '.join(names), saver.shown(f))


def promote():
    """Show the run at out_dir once there are two parts (one isn't worth a folder). A symlink:
    moving the folder would lose what a wrapper writes during the move."""
    global live, out_dir
    try:
        out_dir = saver.claim(root, lambda p: os.symlink(staged, p))
    except OSError:
        live = False
        return
    live = out_dir


def hidden(f, ids):
    """One of these parts wrote more than reached the reader."""
    return not rl or max(count(f, i, 'out')[1] + count(f, i, 'err')[1] for i in ids) > rl.shown


def worth(f, ids):
    """Output was hidden, and repeating the run isn't cheap."""
    return time.time() - began >= saver.SLOW and hidden(f, ids)


def written(f, pid):
    """Bytes the part wrote, and when it last did."""
    n, last = 0, 0
    for e in ('out', 'err'):
        s = streams.get((pid, e))
        for p in (os.path.join(f, '%s.%s' % (pid, e)), os.path.join(f, '%s.tail.%s' % (pid, e))):
            try:
                st = os.stat(p)
            except OSError:
                continue
            last = max(last, st.st_mtime)
            n += 0 if s else st.st_size
        n += s.total if s else 0
    return n, last


named = set()   # parts named in a line
quiet = set()   # parts that ended with nothing unseen: shown only grows, so they never will
window = None   # when unseen output began waiting for a line
said = 0        # lines


def tell():
    """Every window, one line naming the parts whose output hasn't reached the reader."""
    global told, out_dir, window, said
    if not rl or said >= saver.LINES:
        return
    f = folder()
    ps = parts(f)
    if len(ps) < 2:
        return
    unseen = []
    for k, (pid, _, name, _) in enumerate(ps, 1):
        if pid in named or pid in quiet:
            continue
        n, last = written(f, pid)
        if n > rl.shown:
            unseen.append((pid, '%d-%s' % (k, name), last - began, n))
        elif os.path.exists(os.path.join(f, pid + '.exit')):
            quiet.add(pid)
    now = time.time()
    if unseen and window is None:
        window = now
    if window is None or now - window < saver.WINDOW:
        return
    window = None
    if not unseen:
        return
    if not out_dir:   # Windows (symlinks need admin): reserve the number, files stay in staged until the end
        out_dir = saver.claim(root)
    said += 1
    named.update(u[0] for u in unseen)
    text = saver.heads_up([(label, t, n, count(f, pid, 'out')[0] + count(f, pid, 'err')[0])
                           for pid, label, t, n in unseen],
                          None if told else saver.shown(out_dir), said == saver.LINES)
    told = True
    if not rl.first(text):
        rl.say(text)


def folder():
    return live or staged


def finish(rc):
    f = folder()
    if WIN:
        cap(f)
    ps = parts(f)
    if len(ps) < 2:
        return
    global out_dir, live
    if live:
        os.remove(out_dir)   # the symlink
        try:
            os.mkdir(out_dir)
        except FileExistsError:   # a starting run took the number in between
            out_dir = None
    if not out_dir:
        out_dir = saver.claim(root)
    saver.move_into(staged, out_dir)
    live = live and out_dir   # background jobs' late parts go here, not to a reused number
    f = out_dir
    names = {}
    for k, (pid, _, name, _) in enumerate(ps, 1):
        names[pid] = '%d-%s' % (k, name)
    pids = {label: pid for pid, label in names.items()}
    for pid, label in names.items():
        for e in ('out', 'err'):
            if (pid, e) in streams:
                streams[label, e] = streams.pop((pid, e))
        for ext in ('.out', '.err', '.tail.out', '.tail.err', '.exit'):
            src = os.path.join(f, pid + ext)
            if os.path.exists(src):
                if ext == '.err' and os.path.getsize(src) == 0:
                    os.remove(src)
                    continue
                os.rename(src, os.path.join(f, label + ext))
        os.rename(os.path.join(f, pid + '.meta'), os.path.join(f, label + '.meta'))
    write_index(f, 'finished (exit %s)' % rc, pids)
    failed, bad = [], []
    for label in list(names.values())[:-1]:
        code = (read(os.path.join(f, label + '.exit')) or '').strip()
        if code not in ('', '0', '141'):   # 141: SIGPIPE, as in `yes | head`
            failed.append('%s exited %s' % (label, code))
            bad.append(label)
    # A failure whose error didn't reach the reader: repeating the run won't show it either.
    show = not told and (worth(f, list(names.values())) or bad and hidden(f, bad))
    if len(failed) > 3:
        failed[2:] = ['... %d more' % (len(failed) - 2)]
    for label in names.values():
        for ext in ('.meta', '.exit'):
            try:
                os.remove(os.path.join(f, label + ext))
            except OSError:
                pass
    if show:
        line = saved(ps, f) + ('. %s.' % ', '.join(failed) if failed else '') + '\n'
    else:
        line = PREFIX + '%s.\n' % ', '.join(failed) if failed else ''
    if line and not (rl and rl.first(line)):
        note(line)


run = saver.Run()
streams = {}   # (part id, 'out' or 'err') -> saver.Stream
pipes = {}     # read fd of a fifo tee writes its copy to -> [stream, our write fd or None, part id]
saving = True
checked = 0


def ring():
    """Open the fifos of the parts named on the bell. Our own write end keeps them from
    reading as ended before tee opens them."""
    try:
        ids = os.read(bell, 1 << 16).split()
    except BlockingIOError:
        return
    for pid in ids:
        listen(pid.decode())


def listen(pid):
    if (pid, 'out') in streams:
        return
    for e in ('out', 'err'):
        p = os.path.join(fifos, '%s.%s' % (pid, e))
        try:
            r = os.open(p, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            continue
        w = os.open(p, os.O_WRONLY | os.O_NONBLOCK)
        s = streams[pid, e] = saver.Stream(run, lambda pid=pid: os.path.join(folder(), pid), e)
        if e == 'out':
            open(s.path('head'), 'ab').close()
        pipes[r] = [s, w, pid]


def ended(pid):
    """Its wrapper is gone, so both tees are. Not .exit: that comes before the stderr tee may have opened its fifo."""
    try:
        os.kill(int(pid.rsplit('.', 1)[-1]), 0)   # env-file.sh's ids are <stage pid>.<pid>
    except ProcessLookupError:
        return True
    except OSError:
        pass
    return False


def pump(timeout):
    """Save what tee sent; a fifo ends once its wrapper did (its tees are done)."""
    global checked
    ready = select.select(list(pipes) + ([bell] if bell is not None else []), [], [], timeout)[0]
    for fd in ready:
        if fd == bell:
            ring()
            continue
        data = os.read(fd, 1 << 16)
        s = pipes[fd][0]
        if data:
            if saving:
                s.write(data)
            continue
        os.close(fd)
        del pipes[fd]
        s.close()
    if time.time() - checked > 0.05:
        checked = time.time()
        for p in pipes.values():
            if p[1] is not None and ended(p[2]):
                os.close(p[1])
                p[1] = None


def close_bell():
    """Later programs run plainly; open the fifos of those already set up."""
    global fifos, bell
    os.rename(fifos, fifos + '.closed')
    fifos += '.closed'
    ring()
    for n in os.listdir(fifos):
        if n.endswith('.out'):
            listen(n[:-4])
    os.close(bell)
    bell = None
    end = time.time() + 1
    while time.time() < end and any(ended(p[2]) for p in pipes.values()):
        pump(0.05)
    pump(0)
    for s in streams.values():
        s.finish()


def handoff():
    """Background jobs' tees keep writing: a child reads their fifos (not saved) and the relay until they end."""
    if not pipes:
        if rl:
            rl.handoff()
        return
    if os.fork():
        return
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, signal.SIG_DFL)
    global saving
    saving = False
    t = rl and rl.open and threading.Thread(target=rl.copy, args=(False,))
    if t:
        t.start()
    while pipes:
        pump(0.2)
    if t:
        t.join()
    os._exit(0)


def safely(fn, *a):
    try:
        return fn(*a)
    except Exception as e:
        note(PREFIX + 'error saving partial output: %s\n' % e)


rc = 1
try:
    for s in (signal.SIGTERM, signal.SIGINT, getattr(signal, 'SIGHUP', signal.SIGTERM)):
        signal.signal(s, on_signal)
    # The child gets default handlers and SIGPIPE (restore_signals) and our fds, as after fork.
    began = time.time()
    watched = WIN and owner and safely(owners) or [owner]
    child = subprocess.Popen(argv, env=env, close_fds=False,
                             stdout=rl and rl.out, stderr=rl and rl.err)
    job = WIN and owner and safely(job_for, child.pid) or None
    if rl:
        rl.started()
    try:
        last = capped = time.time()   # the first check: after the bell had a chance
        while child.poll() is None:
            if WIN:
                time.sleep(0.05)
            else:
                pump(0.05)
            if time.time() - last < 0.2:
                continue
            last = time.time()
            if WIN and owner and owner_gone():
                kill_all(child.pid)
            if WIN and time.time() - capped >= 2:   # listing the folder costs more as it fills
                capped = time.time()
                safely(cap, folder())
            if live is None and len(parts(staged)) >= 2:
                safely(promote)
            if live:
                safely(write_index, live, 'running')
            safely(tell)
    except Stopped as e:
        if not WIN:   # on Windows, Ctrl-C reached the child through the console
            try:
                os.kill(child.pid, e.args[0])
            except OSError:
                pass
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        child.wait()
    rc = child.returncode if child.returncode >= 0 else 128 - child.returncode
    if WIN and rc > 255:   # MSYS reports death by signal N as N << 8
        rc = 128 + (rc >> 8)
    if not WIN:
        safely(close_bell)
    if rl:
        safely(rl.stop)
    safely(finish, rc)
    if not WIN:
        safely(handoff)
    elif rl:
        safely(rl.handoff)
finally:
    shutil.rmtree(tmp, ignore_errors=True)
    os._exit(rc)
