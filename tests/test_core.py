"""Core tests: python3 -m unittest  (from the repo root)

Runs commands through core/run (strace when it works here) and through shimrun.py
directly (the backend used without strace), checking what each saves.
"""
import os, re, shutil, signal, subprocess, sys, tempfile, time, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.join(ROOT, 'core')
SHELLS = [s for s in (shutil.which('zsh'), shutil.which('bash')) if s]
STRACE = sys.platform.startswith('linux') and subprocess.call(
    ['strace', '-f', '-o', os.devnull, 'true'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0 \
    if shutil.which('strace') else False
BACKENDS = (['strace'] if STRACE else []) + ['shims']
WIN = os.name == 'nt'
unix_only = unittest.skipIf(WIN, 'needs a POSIX feature of Python or runs core/run directly')


FAST = None   # a copy of core that names the folder however quick the run


def setUpModule():
    global FAST
    FAST = os.path.join(tempfile.mkdtemp(prefix='bashful-fast-'), 'core')
    shutil.copytree(CORE, FAST)
    p = os.path.join(FAST, 'saver.py')
    text = read(p)
    assert '\nSLOW = 2 ' in text
    with open(p, 'w') as f:
        f.write(text.replace('\nSLOW = 2 ', '\nSLOW = 0 '))


def tearDownModule():
    shutil.rmtree(os.path.dirname(FAST), True)


def read(path):
    with open(path) as f:
        return f.read()


def env(**extra):
    e = {k: v for k, v in os.environ.items() if k != 'BASHFUL_ACTIVE'}
    e.update(extra)
    return e


class Run:
    def __init__(self, root, proc, seconds):
        self.rc, self.out, self.err, self.seconds = proc.returncode, proc.stdout, proc.stderr, seconds
        runs = [os.path.join(root, d) for d in os.listdir(root)] if os.path.isdir(root) else []
        self.dir = runs[0] if len(runs) == 1 else None
        self.index = read(os.path.join(self.dir, '0-index.txt')) if self.dir else ''

    def parts(self):
        """{program name: (stdout, stderr)} of each saved part; names of two parts are left out
        (read those by part name)."""
        found, twice = {}, set()
        for f in sorted(os.listdir(self.dir)):
            m = re.match(r'\d+-(.+)\.out$', f)
            if m:
                if m.group(1) in found:
                    twice.add(m.group(1))
                err = os.path.join(self.dir, f[:-4] + '.err')
                found[m.group(1)] = (read(os.path.join(self.dir, f)), read(err) if os.path.exists(err) else '')
        return {k: v for k, v in found.items() if k not in twice}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='bashful-test-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.tmp)   # not this repo's .bashful

    def run_cmd(self, backend, shell, cmd, label='', stdin=None, timeout=30, merged=False, core=None, **extra):
        """Runs cmd the way a harness would; returns what was saved."""
        core = core or FAST
        root = os.path.join(self.tmp, 'runs-%d' % len(os.listdir(self.tmp)))
        if backend == 'strace':
            argv = [os.path.join(core, 'run'), root] + (['--label', label] if label else []) + [shell, '-c', cmd]
        else:
            argv = [sys.executable, '-I', os.path.join(core, 'shimrun.py'), root, label, shell, '-c', cmd]
        # Output goes to files: a background job holds a pipe open after the command ends.
        with open(os.path.join(self.tmp, 'out'), 'w+') as o, open(os.path.join(self.tmp, 'err'), 'w+') as e:
            start = time.time()
            p = subprocess.run(argv, input=stdin, stdout=o, stderr=o if merged else e, text=True,
                               timeout=timeout, env=env(**extra))
            seconds = time.time() - start
            o.seek(0); e.seek(0)
            p.stdout, p.stderr = o.read(), e.read()
        return Run(root, p, seconds)

    def pause(self):
        """A shell-only wait (no program, so no part): output so far reaches the reader first."""
        f = os.path.join(self.tmp, 'pause')
        if WIN:   # no os.mkfifo: MSYS's mkfifo, and the shell's form of the path
            f = subprocess.check_output(['cygpath', '-u', f], universal_newlines=True).strip()
            if subprocess.call(['test', '-p', f]):
                subprocess.check_call(['mkfifo', f])
        elif not os.path.exists(f):
            os.mkfifo(f)
        return 'read -t 1 x <> %s' % f

    def each(self):
        return [(b, sh) for b in BACKENDS for sh in SHELLS]


class Capture(Base):
    def test_pipeline(self):
        cmd = 'printf "q\\nw\\n" | sort -r | head -1; exit 3'
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, cmd)
                self.assertEqual((r.rc, r.out), (3, 'w\n'))
                self.assertIn('command: ' + cmd, r.index)
                parts = r.parts()
                self.assertEqual(parts['sort'][0], 'w\nq\n')
                self.assertEqual(parts['head'][0], 'w\n')
                self.assertRegex(r.index, r'  2/0 +4/0 +\d+ +sort -r\n')
                self.assertRegex(r.err, r"Each part \(sort, head(, \.\.\.)?\) saved to ")

    def test_folder_named_by_bashful_root(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                root = os.path.join(self.tmp, 'runs-%d' % len(os.listdir(self.tmp)))   # as run_cmd picks it
                r = self.run_cmd(b, sh, 'printf "a\\nb\\n" | cat | head -1', BASHFUL_ROOT=root)
                self.assertRegex(r.err, r'saved to \$BASHFUL_ROOT/%s/' % re.escape(os.path.basename(r.dir)))

    @unix_only
    def test_root_value_shown_once_per_session_start(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                root = os.path.join(self.tmp, 's-%s-%s' % (b, os.path.basename(sh)))
                argv = ([os.path.join(FAST, 'run'), root] if b == 'strace' else
                        [sys.executable, '-I', os.path.join(FAST, 'shimrun.py'), root, ''])
                shown = [('(BASHFUL_ROOT=%s)' % root) in subprocess.run(
                             argv + [sh, '-c', 'printf "a\\nb\\n" | cat | head -1'], env=env(BASHFUL_ROOT=root, BASHFUL_STARTED=s),
                             timeout=30, capture_output=True, text=True).stderr
                         for s in ('a', 'a', 'b')]
                self.assertEqual(shown, [True, False, True])

    def test_saved_in_a_bashful_folder_above(self):
        repo = os.path.join(self.tmp, 'repo')
        for d in ('.git', '.bashful', 'sub'):
            os.makedirs(os.path.join(repo, d))
        for sh in SHELLS:
            with self.subTest(shell=os.path.basename(sh)):
                p = subprocess.run([sys.executable, '-I', os.path.join(FAST, 'boot.py'), os.path.join(FAST, 'tracer.py'),
                                    os.path.join(self.tmp, 'elsewhere'), '', sh, '-c', 'printf "a\\nb\\n" | cat | head -1'],
                                   cwd=os.path.join(repo, 'sub'), env=env(), timeout=30, capture_output=True, text=True)
                self.assertEqual(p.stdout, 'a\n')
                self.assertRegex(p.stderr, r' saved to \.\./\.bashful/\d+/\n')
        self.assertEqual(len(os.listdir(os.path.join(repo, '.bashful'))), len(SHELLS))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'elsewhere')))

    @unix_only
    def test_runs_numbered(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                root = os.path.join(self.tmp, 'n-%s-%s' % (b, os.path.basename(sh)))
                argv = ([os.path.join(CORE, 'run'), root] if b == 'strace' else
                        [sys.executable, '-I', os.path.join(CORE, 'shimrun.py'), root, ''])
                for cmd in ('cat < /dev/null | cat', 'cat < /dev/null', 'cat < /dev/null | cat'):   # one program saves nothing
                    subprocess.run(argv + [sh, '-c', cmd], env=env(), timeout=30, capture_output=True)
                self.assertEqual(sorted(os.listdir(root)), ['1', '2'])

    def test_failed_stage_named_on_stderr(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, 'echo a | sh -c "cat; exit 3" | cat', core=CORE)   # quick, nothing hidden: no folder
                self.assertRegex(r.err, r'^\[bashful\] \d+-sh exited 3\.\n$')
                self.assertNotRegex(self.run_cmd(b, sh, 'yes | head -1').err, 'exited')
                r = self.run_cmd(b, sh, 'sh -c "echo why >&2; exit 3" 2>&1 | grep -c x', core=CORE)   # its error was hidden
                self.assertRegex(r.err, r'^\[bashful\] Each part \(sh, grep\) saved to .*/\. 1-sh exited 3\.\n$')

    def test_line_only_when_slow_and_output_hidden(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, 'seq 2 | cat | head -1', core=CORE, merged=True)   # quick
                self.assertEqual(r.out, '1\n')
                r = self.run_cmd(b, sh, 'sleep 2.2 | cat; seq 2 | cat', core=CORE, merged=True)   # all shown
                self.assertEqual(r.out, '1\n2\n')
                r = self.run_cmd(b, sh, 'sleep 1.5; seq 2 | head -1; sleep 1', core=CORE, merged=True)   # ended before seq's window
                self.assertRegex(r.out, r"^1\n\[bashful\] Each part \(.*\) saved to .*/\n$")

    def test_parts_named_after_a_window(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, 'seq 2 | (sleep 2.5; head -1); sh -c "exit 3" | cat', core=CORE, merged=True)
                self.assertRegex(r.out, r"^\[bashful\] [\d.]+s: \d+-seq wrote 4 bytes \(2 lines\); saved to .*/\n1\n"
                                        r"\[bashful\] \d+-sh exited 3\.\n$")
                r = self.run_cmd(b, sh, 'for i in 1 2 3 4; do seq 1; sleep 1.2; done > /dev/null', core=CORE, merged=True)
                seq = r"\d+-seq wrote 2 bytes \(1 line\)"
                self.assertRegex(r.out, r"^\[bashful\] [\d.]+s: %s(, [\d.]+s: %s)*; saved to .*/\n"
                                        r"\[bashful\] [\d.]+s: %s(, [\d.]+s: %s)*\n$" % ((seq,) * 4))   # the folder once

    @unittest.skipUnless(WIN, 'Windows relay: threads, no live folder')
    def test_line_goes_first_on_windows(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, 'seq 3 | cat | head -1; echo e >&2')   # stderr stays stderr
                self.assertEqual(r.out, '1\n')
                self.assertRegex(r.err, r"\[bashful\] Each part .* saved to .*/%s/\n" % os.path.basename(r.dir))   # not os.sep: the shell reads the path
                self.assertIn('e\n', r.err)
                r = self.run_cmd(b, sh, 'seq 2 | (sleep 2.5; head -1)', core=CORE, merged=True)   # the folder is reserved first
                self.assertRegex(r.out, r"^\[bashful\] [\d.]+s: \d+-seq wrote 4 bytes \(2 lines\); saved to .*/\n1\n$")
                self.assertTrue(os.path.exists(os.path.join(r.dir, '0-index.txt')))   # files moved into the reserved folder
                r = self.run_cmd(b, sh, 'echo only')   # one program: no line, output still comes
                self.assertEqual((r.out, r.err), ('only\n', ''))

    @unittest.skipUnless(WIN, 'Windows keeps the command running when the shell Claude holds is killed')
    def test_command_stops_when_its_owner_dies_on_windows(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                owner = subprocess.Popen(['sleep', '2'])
                self.addCleanup(owner.kill)
                r = self.run_cmd(b, sh, 'echo a | cat; sleep 30', BASHFUL_OWNER=str(owner.pid))
                self.assertLess(r.seconds, 15)

    @unittest.skipUnless(WIN, 'Windows relay hands pipes to a copier process')
    def test_background_job_output_after_exit_on_windows(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                out = os.path.join(self.tmp, 'bg.out')
                with open(out, 'w+') as o:
                    p = subprocess.run([sys.executable, '-I', os.path.join(CORE, 'shimrun.py'),
                                        os.path.join(self.tmp, 'bg'), '', sh, '-c',
                                        'echo a | cat | cat; (sleep 1; echo late) &'],
                                       stdout=o, stderr=o, env=env(), timeout=30)
                    start = time.time()
                    while 'late' not in read(out) and time.time() - start < 5:
                        time.sleep(0.1)
                self.assertEqual(p.returncode, 0)
                self.assertEqual(read(out), 'a\nlate\n')

    def test_long_failure_list_elided(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, 'for i in 1 2 3 4 5; do echo a | grep -q b; done; true | cat')
                self.assertRegex(r.err, r' \d+-grep exited 1, \d+-grep exited 1, \.\.\. 3 more\.\n')

    def test_long_program_list_elided(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, 'echo first; %s; printf "%%s\\n" a a a a a a a a a a b | cat | tr a b | sort | uniq | wc -l' % self.pause())
                self.assertIn("part (cat, tr, ... 2 more, wc) saved", r.err)

    def test_late_background_output_still_arrives(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, '(sleep 1; echo late) | cat & echo now | cat')
                for _ in range(50):
                    if 'late' in read(os.path.join(self.tmp, 'out')):
                        break
                    time.sleep(0.2)
                self.assertEqual(read(os.path.join(self.tmp, 'out')), 'now\nlate\n')
                time.sleep(0.5)   # the copier cuts saved files every 0.2 s
                saved = ''.join(read(os.path.join(r.dir, f)) for f in os.listdir(r.dir) if f != '0-index.txt')
                self.assertNotIn('late', saved)   # written after the command ended

    @unittest.skipUnless(shutil.which('node'), 'needs node, whose empty write strace logs as NULL')
    def test_empty_write(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, "node -e \"process.stdout.write(Buffer.alloc(0)); console.log('a')\" | cat")
                self.assertEqual((r.out, r.err), ('a\n', ''))
                self.assertEqual(r.parts()['node'][0], 'a\n')

    def test_stderr_saved(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, 'ls /nonexistent-bashful | cat')
                self.assertIn('nonexistent-bashful', r.parts()['ls'][1])
                self.assertIn('nonexistent-bashful', r.err)   # still reaches the real stderr

    def test_stdin_passes_through(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, 'cat | tr a b', stdin='aaa\n')
                self.assertEqual(r.out, 'bbb\n')
                self.assertEqual(r.parts()['cat'][0], 'aaa\n')

    def test_subshell_and_command_substitution(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, 'echo "x=$(echo hi | tr h H)" | cat')
                self.assertEqual(r.out, 'x=Hi\n')
                self.assertEqual(r.parts()['tr'][0], 'Hi\n')

    def test_label(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, 'echo a | cat | tr a b', label='the label')
                self.assertIn('command: the label', r.index)

    def test_single_process_leaves_nothing(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, 'echo a')
                self.assertEqual((r.rc, r.out, r.dir), (0, 'a\n', None))


class Limit(Base):
    """One run can't fill the disk: the 1 GB sweep only runs when the next run starts."""
    @unittest.skipIf(WIN, 'Windows keeps the first 1 GB, no tail')
    def test_head_tail_and_run_limit(self):
        core = os.path.join(self.tmp, 'core')   # a copy with 100 KB head and tail, 250 KB per run
        shutil.copytree(CORE, core)
        p = os.path.join(core, 'saver.py')
        text = read(p)
        for old, new in (('\nLIMIT = 1 << 30', '\nLIMIT = 250000'), ('\nHEAD = TAIL = 100 << 20', '\nHEAD = TAIL = 100000')):
            self.assertIn(old, text)
            text = text.replace(old, new)
        with open(p, 'w') as o:
            o.write(text)
        full = ''.join('%d\n' % i for i in range(1, 1000000))
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, 'seq 999999 | wc -l', core=core)
                self.assertEqual(int(r.out), 999999)
                self.assertEqual(read(os.path.join(r.dir, '1-seq.out')), full[:100000])
                self.assertEqual(read(os.path.join(r.dir, '1-seq.tail.out')), full[-100000:])
                self.assertIn('Some output was not saved', r.index)
                self.assertRegex(r.index, r' 999999/0 +%d/0 +\d+ +seq 999999\n' % len(full))
                r = self.run_cmd(b, sh, 'seq 999999 | cat | wc -l', core=core)
                self.assertEqual(int(r.out), 999999)   # the command still got everything
                saved = sum(os.path.getsize(os.path.join(r.dir, f)) for f in os.listdir(r.dir) if f != '0-index.txt')
                self.assertEqual(saved, 250000)


class Wrapper(Base):
    """env-file.sh wraps functions that run a program by path (Claude's grep, find, rg)."""
    def test_function_running_by_path_is_saved_in_order(self):
        env_file = os.path.join(ROOT, 'harnesses', 'claude', 'env-file.sh')
        grep = shutil.which('grep')
        cmd = ('mygrep() { ARGV0=x %s "$@"; }; BASHFUL_ACTIVE=1; . %s; '
               'seq 5 | mygrep -v 3 | wc -l; echo a | mygrep -q b' % (grep, env_file))
        for sh in SHELLS:
            for _ in range(3):   # ordering was a race
                with self.subTest(shell=os.path.basename(sh)):
                    r = self.run_cmd('shims', sh, cmd)
                    self.assertEqual(r.rc, 1)   # the function's exit
                    self.assertEqual(re.findall(r'^  \d+-(\w+)\s+(\d+)', r.index, re.M),
                                     [('seq', '0'), ('mygrep', '0'), ('wc', '0'), ('mygrep', '1')])
                    self.assertEqual(read(os.path.join(r.dir, '2-mygrep.out')), '1\n2\n4\n5\n')
                    err = os.path.join(r.dir, '2-mygrep.err')
                    self.assertEqual(read(err) if os.path.exists(err) else '', '')


class Harness(Base):
    """Claude Code 2.1.336 on Windows can hand a command to a Git Bash it started ahead, running this."""
    WAITING = ("(( BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1] >= 404 )) && \\builtin printf . >> \"$__CLAUDE_MARK_PATH\" && "
               "IFS= \\builtin read -r -d '' __claude_bytes && [[ $__claude_bytes == [0-9][0-9][0-9][0-9][0-9] ]] && "
               "LC_ALL=C IFS= \\builtin read -r -N \"$__claude_bytes\" __claude_line && \\builtin printf . >> \"$__CLAUDE_MARK_PATH\" || "
               "{ \\builtin echo 'This command did not run. The shell stopped waiting. Run it again.'; \\builtin exit 126; }; "
               "SECONDS=0; eval \"\\builtin unset -v __CLAUDE_MARK_PATH __claude_bytes __claude_line; $__claude_line\"")

    def test_command_handed_to_a_shell_started_ahead(self):
        bash = shutil.which('bash')
        if subprocess.call([bash, '-c', '(( BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1] >= 404 ))']):
            self.skipTest('needs bash 4.4')
        env_file = os.path.join(self.tmp, 'env')
        subprocess.run(['sh', os.path.join(ROOT, 'harnesses', 'claude', 'session-start.sh')], input='{}', text=True,
                       env=env(CLAUDE_ENV_FILE=env_file, CLAUDE_PLUGIN_ROOT=ROOT), check=True, timeout=30)
        script = (read(env_file) + 'eval \'printf "a\\nb\\n" | head -1\'\n').encode()
        self.assertIn(b'BASH_EXECUTION_STRING', script)   # Claude then starts a shell for it instead
        mark = os.path.join(self.tmp, 'mark')
        open(mark, 'w').close()
        p = subprocess.run([bash, '-c', self.WAITING], input=b'%05d\0' % len(script) + script,
                           env=env(__CLAUDE_MARK_PATH=mark), capture_output=True, timeout=30)
        self.assertEqual((p.returncode, p.stdout), (0, b'a\n'), p.stderr)


class Exits(Base):
    def test_exit_code(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                self.assertEqual(self.run_cmd(b, sh, 'echo a | cat; exit 7').rc, 7)

    def test_killed_by_signal(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, 'sleep 0.1 | cat; kill -TERM $$')
                self.assertEqual(r.rc, 128 + signal.SIGTERM)

    def test_sigpipe_ends_pipeline(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, 'yes | head -2', timeout=20)
                self.assertEqual((r.rc, r.out), (0, 'y\ny\n'))

    def test_background_job_does_not_hold_the_command(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                r = self.run_cmd(b, sh, '(sleep 3; echo late) & echo now | cat')
                self.assertEqual(r.out, 'now\n')
                self.assertLess(r.seconds, 2.5)

    @unix_only
    def test_interrupt(self):
        for b, sh in self.each():
            with self.subTest(backend=b, shell=os.path.basename(sh)):
                root = os.path.join(self.tmp, 'int-%s-%s' % (b, os.path.basename(sh)))
                argv = ([os.path.join(CORE, 'run'), root] if b == 'strace' else
                        [sys.executable, '-I', os.path.join(CORE, 'shimrun.py'), root, ''])
                p = subprocess.Popen(argv + [sh, '-c', 'sleep 30 | cat'], env=env(), start_new_session=True,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(1.5)
                os.killpg(p.pid, signal.SIGINT)
                self.assertEqual(p.wait(timeout=10), 128 + signal.SIGINT)
                names = os.listdir(os.path.join(root, os.listdir(root)[0]))
                self.assertIn('0-index.txt', names)


@unix_only
class Untraced(Base):
    def run_plain(self, cmd, **extra):
        root = os.path.join(self.tmp, 'runs')
        p = subprocess.run([os.path.join(CORE, 'run'), root, SHELLS[0], '-c', cmd],
                           capture_output=True, text=True, timeout=30, env=env(**extra))
        return p, os.path.isdir(root) and os.listdir(root)

    def test_nested_run_is_plain(self):
        p, saved = self.run_plain('echo a | cat; exit 5', BASHFUL_ACTIVE='1')
        self.assertEqual((p.returncode, p.stdout, saved), (5, 'a\n', False))

    def test_without_python(self):
        bin_dir = os.path.join(self.tmp, 'bin')   # just what core/run itself needs
        os.mkdir(bin_dir)
        for tool in ('readlink',):
            os.symlink(shutil.which(tool), os.path.join(bin_dir, tool))
        p, saved = self.run_plain('echo a; exit 4', PATH=bin_dir)
        self.assertEqual((p.returncode, p.stdout, saved), (4, 'a\n', False))


@unix_only
class Sweep(Base):
    def test_oldest_finished_runs_deleted_past_1gb(self):
        root = os.path.join(self.tmp, 'runs')
        dead = 2 ** 22 + 12345   # above any real pid limit
        runs = [('running', os.getpid()), ('running', dead), ('finished', dead), ('finished', dead), ('finished', dead)]
        for i, (status, pid) in enumerate(runs, 1):
            d = os.path.join(root, str(i))
            os.makedirs(d)
            with open(os.path.join(d, '0-index.txt'), 'w') as f:
                f.write('status: %s\ncommand: x\npid: %d\n' % (status, pid))
            with open(os.path.join(d, '1-x.out'), 'wb') as f:
                f.truncate(300 << 20)   # sparse
            os.utime(os.path.join(d, '1-x.out'), (1000 + i, 1000 + i))
        subprocess.run([os.path.join(CORE, 'run'), root, SHELLS[0], '-c', 'true'], env=env(), timeout=30)
        # Oldest first until under 1 GB: killed and finished runs go, a running one stays.
        self.assertEqual(sorted(os.listdir(root)), ['1', '4', '5'])


if __name__ == '__main__':
    unittest.main()
