"""Usage: boot.py <tracer.py> <output root> <label> <shell> <shell args...>

Picks a backend, or runs the shell untraced if none can work. Kept to syntax
any python3 parses, so an old python reaches the fallback instead of a
SyntaxError in tracer.py.
"""
import os, re, shutil, signal, subprocess, sys, tempfile

tracer, root, shell = sys.argv[1], sys.argv[2], sys.argv[4:]
LIMIT = 1 << 30   # bytes of runs to keep in a folder
WIN = os.name == "nt"
if WIN:
    os.environ.pop("MSYS2_ARG_CONV_EXCL", None)   # core/run set it for this process only


def untraced(reason):
    if os.environ.get("BASHFUL_DEBUG"):
        sys.stderr.write("[bashful] not tracing: %s\n" % reason)
    if WIN:   # os.execv returns at once there
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        os._exit(subprocess.call(shell))
    os.execv(shell[0], shell)


def alive(pid):
    if not WIN:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            pass
        return True
    import ctypes   # os.kill(pid, 0) sends Ctrl-C on Windows
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    h = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() != 87   # ERROR_INVALID_PARAMETER: no such pid
    code = ctypes.c_ulong()
    k.GetExitCodeProcess(h, ctypes.byref(code))
    k.CloseHandle(h)
    return code.value == 259   # STILL_ACTIVE


def done(run):
    """Finished, or its shell is gone (killed outright). No index yet: just moved in, running."""
    try:
        with open(os.path.join(run, "0-index.txt")) as f:
            head = f.read(1 << 20)   # the command comes first, in full
    except OSError:
        return False
    pid = re.search(r"^pid: (\d+)$", head, re.M)
    return re.search(r"^status: finished", head, re.M) is not None or pid is not None and not alive(int(pid.group(1)))


def sweep(root):
    """Delete the oldest finished runs while root holds more than LIMIT."""
    runs, total = [], 0
    for e in os.scandir(root):
        if not e.name.isdigit() or not e.is_dir(follow_symlinks=False):   # a live shim run is a symlink
            continue
        stats = [f.stat(follow_symlinks=False) for f in os.scandir(e.path)]
        size = sum(s.st_size for s in stats)
        total += size
        if done(e.path):
            runs.append((max([s.st_mtime for s in stats] or [0]), size, e.path))
    for _, size, path in sorted(runs):
        if total <= LIMIT:
            break
        shutil.rmtree(path, ignore_errors=True)
        total -= size


def local(d):
    """A .bashful folder here or above, up to the repository's top."""
    while True:
        p = os.path.join(d, ".bashful")
        if os.path.isdir(p):
            return p.replace(os.sep, "/")   # the shell reads the path
        if os.path.exists(os.path.join(d, ".git")) or os.path.dirname(d) == d:
            return None
        d = os.path.dirname(d)


try:
    root = sys.argv[2] = local(os.getcwd()) or root
except OSError:
    pass

try:
    sweep(root)
except OSError:
    pass

try:  # a read-only sandbox has no writable temp folder
    shutil.rmtree(tempfile.mkdtemp(prefix="bashful-probe-"))
except Exception as e:
    untraced("no writable temp folder (%s)" % e)

# Remove temp folders of tracers and shimruns that were killed outright.
for n in os.listdir(tempfile.gettempdir()):
    m = re.match(r"bashful-(?:run|trace)-(\d+)-", n)
    if m and not alive(int(m.group(1))):
        shutil.rmtree(os.path.join(tempfile.gettempdir(), n), ignore_errors=True)

strace = False
if sys.platform.startswith("linux"):  # Cygwin's strace is a different tool
    try:  # sandboxes often forbid ptrace
        strace = subprocess.call(["strace", "-f", "-o", os.devnull, "true"], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0
    except OSError:
        pass
if not strace:
    tracer = os.path.join(os.path.dirname(tracer), "shimrun.py")

try:
    with open(tracer) as f:
        code = compile(f.read(), tracer, "exec")
except Exception as e:
    untraced(e)
del sys.argv[0]
exec(code, {"__name__": "__main__", "__file__": tracer})
