"""Usage: shimrun.py <output dir> <label> <shell> <shell args...>   (via boot.py; Python 3.6+)

Fallback without strace: a cached folder first on PATH links every program
name on PATH to shim-wrapper, which saves each program's output and exit.
Misses builtins, programs run by path, and folders added to PATH during the
command.
"""
import hashlib, os, re, shlex, shutil, signal, stat, subprocess, sys, tempfile, time

out_dir, label = sys.argv[1], sys.argv[2]
cmd = sys.argv[3:]
here = os.path.dirname(os.path.abspath(__file__))
wrapper = os.path.join(here, 'shim-wrapper')
PREFIX = '[bashful] '
WIN = os.name == 'nt'   # native Python under MSYS: no symlinks, signals or os.execv
sys.path.insert(0, here)
from relay import relay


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
    os.execv(cmd[0], cmd)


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
                    os.symlink(wrapper, os.path.join(build, n))
    try:
        os.rename(build, final)
    except OSError:                       # another run built it first
        shutil.rmtree(build, ignore_errors=True)
    return final


try:
    shims = shim_dir()
except Exception as e:
    untraced('could not set up PATH shims: %s' % e)

tmp = tempfile.mkdtemp(prefix='bashful-run-%d-' % os.getpid())
fifos = os.path.join(tmp, 'fifos')
staged = os.path.join(tmp, 'staged')
run_link = os.path.join(tmp, 'run')
os.mkdir(fifos)
os.mkdir(staged)
if WIN:   # no symlink to switch, so output stays staged until the end
    run_link = staged
else:
    os.symlink(staged, run_link)

sh_paths = [shims, run_link, fifos, tools['tee'], tools['mkfifo'], tools['rm']]
if WIN:
    sh_paths = subprocess.check_output(['cygpath', '-u'] + sh_paths, universal_newlines=True).splitlines()
env = dict(os.environ)
env.update(zip(['BASHFUL_SHIM_DIR', 'BASHFUL_SHIM_RUN', 'BASHFUL_SHIM_FIFOS', 'BASHFUL_SHIM_TEE',
                'BASHFUL_SHIM_MKFIFO', 'BASHFUL_SHIM_RM'], sh_paths), BASHFUL_SHIM_DEPTH='0')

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


def parts(folder):
    """[(id, mtime_ns, name, args)] in start order."""
    found = []
    for n in os.listdir(folder):
        if not n.endswith('.meta'):
            continue
        pid = n[:-5]
        p = os.path.join(folder, n)
        try:
            t = os.stat(p).st_mtime_ns
        except OSError:
            continue
        raw = read(p, 'rb') or b''
        head, _, rest = raw.partition(b'\n')
        args = [a.decode('utf-8', 'replace') for a in rest.split(b'\0')[:-1]]
        found.append((pid, t, head.decode('utf-8', 'replace'), args))
    # By pid: pipeline stages start at nearly the same moment, but are forked left to right.
    found.sort(key=lambda x: (int(re.match(r'\d+', x[0]).group()), x[1]))
    return found


def show(args):
    return ' '.join(shlex.quote(a) for a in args).replace('\n', '\\n')


def table(folder, final=False):
    """Rows for the index; with final, files already carry their part names."""
    rows = [('part', 'exit', 'lines out/err', 'bytes out/err', 'command')]
    ps = parts(folder)
    for k, (pid, _, name, args) in enumerate(ps, 1):
        label = pid if final else '%d-%s' % (k, name)
        base = os.path.join(folder, pid)
        ex = read(base + '.exit')
        ex = ex.strip() if ex else ('?' if final else 'running')
        rows.append((label, ex, '%d/%d' % (lines(base + '.out'), lines(base + '.err')),
                     '%d/%d' % (size(base + '.out'), size(base + '.err')), show([name] + args)))
    w = [max(len(r[c]) for r in rows) for c in range(len(rows[0]) - 1)]
    return ''.join('  ' + '  '.join(c.ljust(n) for c, n in zip(r, w)) + '  ' + r[-1] + '\n' for r in rows)


GAPS = 'no strace: builtins, programs run by path and PATH additions are not listed\n'


def write_index(folder, status, final=False):
    text = table(folder, final)
    body = 'status: %s\ncommand: %s\n%s\n%s' % (status, user_cmd, GAPS, text)
    p = os.path.join(folder, '0-index.txt')
    t = p + '.tmp'
    with open(t, 'w') as f:
        f.write(body)
    os.replace(t, p)


live = False if WIN else None   # out_dir once moved there; False if it can't be
told = False   # the line went first
rl = None if WIN else relay()   # Windows: untested


def saved(ps, f, final):
    names = [p[2] for p in ps]
    if not final:   # more may come
        names = names[:2] + ['...']
    elif len(names) > 4:
        names = names[:2] + ['... %d more' % (len(names) - 3), names[-1]]
    return PREFIX + "Each program's output (%s) %s saved to %s/" % (', '.join(names), 'was' if final else 'is being', f)


def promote():
    """Move the staged folder to out_dir once there are two parts (one isn't worth a folder)."""
    global live
    os.makedirs(os.path.dirname(out_dir), exist_ok=True)
    try:
        os.rename(staged, out_dir)
    except OSError:
        live = False
        return
    nl = run_link + '.new'
    os.symlink(out_dir, nl)
    os.replace(nl, run_link)
    live = out_dir
    global told
    told = bool(rl) and rl.first(saved(parts(out_dir), out_dir, False) + '\n')


def folder():
    return live or staged


def finish(rc):
    f = folder()
    ps = parts(f)
    if len(ps) < 2:
        return
    if not live:   # ended before a poll saw two parts, another filesystem, or Windows
        os.makedirs(os.path.dirname(out_dir), exist_ok=True)
        try:
            os.rename(staged, out_dir)
        except OSError:
            shutil.copytree(staged, out_dir)
        f = out_dir
    names = {}
    for k, (pid, _, name, _) in enumerate(ps, 1):
        names[pid] = '%d-%s' % (k, name)
    for pid, label in names.items():
        for ext in ('.out', '.err', '.exit'):
            src = os.path.join(f, pid + ext)
            if os.path.exists(src):
                if ext == '.err' and os.path.getsize(src) == 0:
                    os.remove(src)
                    continue
                os.rename(src, os.path.join(f, label + ext))
        os.rename(os.path.join(f, pid + '.meta'), os.path.join(f, label + '.meta'))
    write_index(f, 'finished (exit %s)' % rc, True)
    failed = []
    for label in list(names.values())[:-1]:
        code = (read(os.path.join(f, label + '.exit')) or '').strip()
        if code not in ('', '0', '141'):   # 141: SIGPIPE, as in `yes | head`
            failed.append('%s exited %s' % (label, code))
    if len(failed) > 3:
        failed[2:] = ['... %d more' % (len(failed) - 2)]
    for label in names.values():
        for ext in ('.meta', '.exit'):
            try:
                os.remove(os.path.join(f, label + ext))
            except OSError:
                pass
    if not told:
        note(saved(ps, f, True) + ('. %s.' % ', '.join(failed) if failed else '') + '\n')
    elif failed:
        note(PREFIX + '%s.\n' % ', '.join(failed))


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
    child = subprocess.Popen(argv, env=env, close_fds=False,
                             stdout=rl and rl.out, stderr=rl and rl.err)
    if rl:
        rl.started()
    try:
        while child.poll() is None:
            if live is None and len(parts(staged)) >= 2:
                safely(promote)
            if live:
                safely(write_index, live, 'running')
            time.sleep(0.2)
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
    if rl:
        safely(rl.end)   # its output before our line
    safely(finish, rc)
finally:
    shutil.rmtree(tmp, ignore_errors=True)
    os._exit(rc)
