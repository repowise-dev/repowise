# Runtime evidence: architecture and internals

This page holds every rule behind runtime evidence: how each input format is
read, how an entry joins to a function, how a run's time is split, which rule
names a next step or a verdict, and where each answer is served. The user guide
is [`docs/layers/RUNTIME_EVIDENCE.md`](../layers/RUNTIME_EVIDENCE.md). Adding a
language to the frame join or to the test-timing recipe is covered in
[runtime-evidence-languages.md](runtime-evidence-languages.md).

- [`evidence setup` and the steps it prints](#evidence-setup-and-the-steps-it-prints)
- [`perf profile`](#perf-profile) and [`perf measure`](#perf-measure)
- [`evidence add`](#evidence-add), [several profiles of one run](#several-profiles-of-one-run) and [workload classes](#workload-classes)
- [Kinds and input formats](#kinds-and-input-formats) and [production files](#production-files)
- [The `repowise-evidence-v1` document](#the-repowise-evidence-v1-document)
- [How entries join to code](#how-entries-join-to-code), [joins per language](#joins-per-language) and [stale evidence](#stale-evidence)
- [Routes per framework](#routes-per-framework), [statement sites](#statement-sites) and [statement and route rows](#statement-and-route-rows)
- [Where each answer shows up](#where-each-answer-shows-up): [measured rows](#measured-rows), [verdicts](#verdict), [answers](#answers), [change risk](#change-risk)
- [`evidence status`](#evidence-status), [`evidence tests`](#evidence-tests) and [what is stored](#what-is-stored)
- [Measured accuracy](#measured-accuracy) and [extending it](#extending-runtime-evidence)

## `evidence setup` and the steps it prints

Four commands, run from the repository root. `add` needs an index. On a
repository with none, `setup` prints the coverage plan and a `next_call` of
`repowise init --yes --no-prose` (no API key) followed by `setup` again.

```bash
repowise evidence setup --format json      # 1. what to run here, per build unit
# 2. run the steps in next_call, each in its cwd, exactly as printed
repowise evidence add <file> --workload "<name>" --class <class> --commit <sha>   # 3. ingest
repowise evidence status                   # 4. what is stored and how fresh it is
```

`evidence setup` runs nothing and writes nothing unless asked (see `--write` below). For each build unit it prints
the stack, the coverage command and its ingest line, then the runtime targets
(entry points first, then benchmarks, then the unit-test suite), each with a
profiler command that needs no elevated privileges, its prerequisites, where the
profile lands (under `.repowise/`) and the exact `evidence add` line. `next_call`
is the sequence to run next: a coverage report already on disk, then the best
profile, then the tests with coverage. Only a run of the program (an entry
point, a load test or production) leads a speed answer, so until one is stored
an entry point waiting for its arguments comes first: its steps hold `<args>`
for the agent to fill, and `fallback` holds what to run instead when the
program cannot run here. For an entry point at the repository root, outside
uv, the steps are the unit's installs and one `repowise perf profile
--no-baseline --class entry_point --workload "app <args>" -- app <args>` line,
which profiles the run and stores it under that workload and command. With no entry point to profile, the purpose of a test
or benchmark profile says answers will not lead with it. The test step also writes the unit's test
timings (JUnit XML, or `go test -json` for Go) and ingests them, so one run gives
coverage and timings, and `evidence tests` has something to rank. A step that
needs environment variables carries them under `env` (name to value), never in
the command text, since sh and PowerShell spell an assignment differently; a
pytest run with per-test contexts sets `COVERAGE_CORE=ctrace`, because
coverage.py's default tracer from Python 3.14 records no contexts. Coverage
stored at HEAD without the unit's timings still runs the tests once more.
Workloads already measured at HEAD are
not asked for again, so rerunning `setup` after each step comes to an end:
`next_call` is `null` and `reason` says why. A target with no ingest line carries
a `reason` instead (no commit to stamp, a recipe whose output this build does not
read, a program with no profiler flag).

- Each unit lists up to three targets per class. A unit below the repository
  root prefixes its workload names with its root (`tools: go bench .`), so two
  units never share a workload.
- A Python profile is written when the program's own exit is clean; an
  uncaught exception or a nonzero exit writes nothing, and an older profile is
  removed first, so a crashed run is never stored. The unit-test suite runs the
  test paths the unit's coverage command runs (`tests/unit` when integration
  tests sit beside it, `tests` when test files elsewhere would be collected
  too); a path in its arguments (`tests/api`, a node id) replaces them. Its profile is kept when tests fail (pytest exit 1),
  with the failed count recorded on the run (`tests_failed`, shown by `evidence
  status`); a suite that could not run (exit 2 to 5) writes nothing. A run
  stopped with Ctrl-C still writes what it collected, so a subset of the suite
  is enough. SIGTERM, which a timeout sends, writes the profile and ends the
  process with exit code 143; a Windows kill sends no SIGTERM, so there a
  killed run leaves nothing.
- A Python entry file that builds a FastAPI or Starlette app at module level
  (`app = FastAPI()`) is served under uvicorn and the profiler (`serve
  app.main:app`). Its `reason` asks for representative requests while it runs,
  then Ctrl-C. While no run of the program is stored, `next_call` leads with
  the first such server (named once, not again under `next_call.optional`).
- A WSGI app, a Flask app built at module level (`app = Flask(__name__)`) or
  the `app` or `application` a `wsgi.py` builds with a call (Django's
  `get_wsgi_application()`, a factory's `create_app()`), is served by gunicorn
  under `repowise perf profile --duration 60 --profiler py-spy --workload
  "serve wsgi:app" -- gunicorn wsgi:app` (with `uv run`, and `--with gunicorn`
  when the unit does not declare it). py-spy samples the server and its
  workers. The command stores the run itself, as a load test whose rows are
  checked by sending the load again, so the target has no `ingest` line and
  no `profile`. Its `reason` asks for representative requests while it runs.
  gunicorn serves on Linux and macOS only, so Windows gets no WSGI target.
- A Python coverage command adds `-n auto` when the printed install brings
  pytest-xdist and the config sets no worker count. When two requirements
  files pin a package to different versions, each installs on its own, the
  test requirements last.
- A Python unit keeps out each Python unit below it that runs its own tests
  (a directory with its own `pyproject.toml`, say): a coverage command and
  unit-test profile that collect from the unit's root pass `--ignore=<dir>`
  for it, and `--cov` leaves its packages out. A uv workspace member the root
  runs stays the root's. A `setup.py` beside an `__init__.py` below the root
  that names no setuptools is a module named setup (CTFd's
  `CTFd/constants/setup.py`), not a unit.
- A JavaScript `bin` target prints a `node --cpu-prof` command and its ingest
  line; a TypeScript `bin` gets a reason only, with the recipe that does
  profile it (`repowise perf profile -- bun <script>.ts`, or `node <script>.ts`
  on Node 22.18 or later). The command writes into a
  directory of its own (`.repowise/node-bin-cli-js`), cleaned first, where
  every process and worker thread leaves its own `.cpuprofile`; the ingest line
  names that directory, so the run's files merge into one run. Its
  prerequisites start with the package's install (`npm ci`, `pnpm install
  --frozen-lockfile`, ...), whatever its test runner, since the program imports
  from `node_modules`. Node writes a
  profile even when the program throws or exits nonzero, so check the exit code
  before ingesting.
- A JavaScript test suite whose test script is the runner alone (Mocha, Jest
  or Vitest and plain arguments, past an exec wrapper such as `npx`) gets a
  `node tests` target (`unit_test`): `node --cpu-prof` runs the runner's own
  script from the unit's `node_modules` (`node_modules/mocha/bin/mocha.js`),
  so the profile holds the tests and not the package manager. A unit whose
  test files are mostly TypeScript gets a reason only: Vitest and Jest compile
  TypeScript before it runs, so their profile has positions in that output.
  The reason names what works instead: a script that calls the code under
  test, run by a runtime that runs TypeScript itself.
- A `package.json` whose `packageManager` names a tool Repowise does not know
  (not npm, pnpm, Yarn or Bun) gets one note saying so and no install step:
  install the dependencies with that tool. The test command runs the runner
  through `npx --no`, which stops at once when the runner is not installed.
- A .NET unit gets one `dotnet run` target for the agent to start, never a
  step: `dotnet-trace collect -p <pid> --duration 00:00:02:00 --format
  Speedscope -o .repowise/dotnet-run.nettrace`, attached to the program while
  it serves real requests, after `dotnet tool install --global dotnet-trace`.
  Its reason holds the ingest line (`--class load_test`), and for a program
  that runs and exits, `repowise perf profile -- dotnet <bin>/<app>.dll
  <args>` instead: `dotnet run` and `dotnet test` start the program in a child
  process the trace would miss.
- `repowise coverage setup` prints the same plan with the coverage part only.

### Python example

On a package whose `pyproject.toml` declares a console script `app =
"app.cli:main"` and a `test` extra with `pytest-benchmark`, `setup` lists three
targets: `app` (`entry_point`), `pytest bench` (`benchmark`) and `python tests`
(`unit_test`). An entry point waits for its arguments. Until a run of the
program is stored, `next_call` leads with `app`: the unit's installs, then
`repowise perf profile --no-baseline --class entry_point --workload "app <args>" -- app <args>`
(under uv, the recipe's command and its ingest line, both holding `<args>`),
and carries the benchmark profile below under `fallback`.
The ingest line stores the program without the profiler as
`--command "app <args>"` (`uv run app <args>` under uv), so the run's `verify`
reruns `app` with the same arguments.
Once one is stored, `next_call` profiles the benchmark and names the entry
point under `optional`:

```json
"next_call": {
  "purpose": "Profile pytest bench (benchmark), then ingest the profile.",
  "steps": [
    { "cwd": "/work/app", "run": "python -m pip install -e \".[test]\" pytest pytest-cov" },
    { "cwd": "/work/app", "run": "git clean -fqx -- .repowise/pytest-bench.json" },
    { "cwd": "/work/app", "run": "pytest --benchmark-only --benchmark-json=.repowise/pytest-bench.json" },
    { "cwd": "/work/app", "run": "repowise evidence add .repowise/pytest-bench.json --workload \"pytest bench\" --class benchmark --commit 3f9c2b7e8a41d06c5b19e2f7a0d4c8b6e1f53a92" },
    { "cwd": "/work/app", "run": "repowise evidence status" }
  ],
  "optional": {
    "purpose": "Fill <args> of these entry points (units[].runtime) with a representative run, then run each command and its ingest line.",
    "workloads": ["app"]
  }
}
```

The `app` target's command is `python -c "..." <args>`: pyinstrument in process,
sampling every 10 ms, written as a sampled Speedscope profile (one sample per
pyinstrument sample, weighted by the wall time it covered), so every run
carries its sample count and each share gets an interval. Its ingest line names
the workload `app <args>`: the agent fills both, so an `app build` run and an
`app serve` run keep separate histories. `app` counts as run once a profile
of the program (an `entry_point` or `load_test` run) named `app` or
`app <something>` is stored at this commit: a benchmark named `app bench` is
not a run of `app`. A unit that runs under `uv` gets `uv
run --with pyinstrument python -c ...` and no install step.

pyinstrument's in-process hook runs on every Python call and return, so a run
under the recipe takes longer than the program alone, and a function that makes
many small calls takes more of that extra time than the rest. Measured on
`repowise health` (8 to 10 s unprofiled, three runs of each), the recipe ran 1.3
to 1.9 times longer than the unprofiled program on an idle machine and 3.2
times longer in one paired run on a loaded one. As an inclusive share of the
run, `with_package_inits` (one call doing thousands of path operations) read
5.7% under the recipe against 3.4% of the unprofiled wall time, measured by
timing the call itself, and a function filling one dictionary read 1.9%
against 2.3%. When two rows sit close, or a share decides whether a change is
worth making, profile with py-spy, which samples from outside the process with
no per-call hook (3.3% and 2.5% on the same two functions):

```bash
py-spy record --format speedscope -o app.speedscope.json -- <command>
repowise evidence add app.speedscope.json --workload "app <args>" --command "<command>" --class entry_point --commit "$(git rev-parse HEAD)" --value-kind cpu
```

py-spy keeps samples only from the threads it judges busy, every such thread
counted, so its shares approximate on-CPU time and a wait shows only where a
thread stays busy. Add `--subprocesses` when the command starts Python through
a launcher, such as a uv virtual environment's `python` on Windows.

### Go example

On a module with a benchmark in `work/work_test.go` and a `package main` in
`cmd/fx`, `setup` lists `go run ./cmd/fx` (`entry_point`, with the reason "go run
takes no profiler flag; profile this program through a benchmark or test."),
`go bench ./work` and `go bench results ./work` (both `benchmark`) and
`go test ./work` (`unit_test`). Its `next_call` profiles the benchmark through
`go test -cpuprofile`:

```json
"next_call": {
  "purpose": "Profile go bench ./work (benchmark), then ingest the profile.",
  "steps": [
    { "cwd": "/work/fx", "run": "go test '-run=^$' -bench . -benchmem -count=1 -o .repowise/go-bench-work.test -cpuprofile .repowise/go-bench-work.pprof ./work" },
    { "cwd": "/work/fx", "run": "repowise evidence add .repowise/go-bench-work.pprof --workload \"go bench ./work\" --class benchmark --commit 3f9c2b7e8a41d06c5b19e2f7a0d4c8b6e1f53a92" },
    { "cwd": "/work/fx", "run": "repowise evidence status" }
  ]
}
```

When the module starts a server (`http.ListenAndServe`, an `http.Server`, a
`.Serve(` accept loop), `go run ./cmd/fx` instead records the server under load
through net/http/pprof: `go tool pprof -proto -seconds 120 -output
.repowise/go-run-cmd-fx.pprof http://localhost:6060/debug/pprof/profile`. When the
package does not import net/http/pprof, the reason says how to serve it for the run (a
file behind `//go:build pprof`, started with `go run -tags pprof ./cmd/fx`) and holds
the ingest line, so the target never leads `next_call`.

`go bench results ./work` runs the same benchmarks without the profiler and
saves what `go test` prints, so allocations per operation are stored as a
series:

```text
go test '-run=^$' -bench . -benchmem -count=1 ./work > .repowise/go-bench-results-work.txt
repowise evidence add .repowise/go-bench-results-work.txt --workload "go bench results ./work" --class benchmark --commit <sha>
```

### The connect prompt from Python

From Python, `repowise.core.agent_prompts.render_connect_evidence(flavor)`
returns the same text with the agent's role line before it. To keep evidence
fresh on every push, `repowise evidence setup --write` writes a CI file
([In CI](../layers/RUNTIME_EVIDENCE.md#in-ci)).

## `perf profile`

To profile one command you already run, without the plan, hand it to
`perf profile`. It picks the profiler (pyinstrument for `python script.py`,
`python -m`, the repository's console scripts (`pyproject.toml` or
`setup.cfg`) and an installed program whose shebang runs Python, py-spy for
other Python commands, `go test -cpuprofile`, `node --cpu-prof`, async-profiler or JDK Flight
Recorder for `java`, Linux `perf` for `cargo run`, `cargo test`, `cargo bench`
and a binary under `target/`, gperftools for a C or C++ binary the checkout
built on Linux), runs the command once,
stores the profile, prints the run's measured rows and saves a `perf measure`
baseline of the command, so the fix is checked with one more line:

```bash
repowise perf profile --check "pytest tests/test_build.py" -- mytool build
# fix what the first row names, then:
repowise perf measure --against before -- mytool build
```

A server runs until it is stopped: Ctrl-C (or SIGTERM) sends SIGINT to the
program, its profiler writes the profile, and the run is stored as it stands,
with no baseline, as a `load_test` unless `--class` says otherwise.
`--duration 60` stops it after 60 seconds (not on Windows), so an agent can
start it, send it requests, and read the rows when it ends:

```bash
repowise perf profile --duration 60 -- gunicorn app:app
```

A missing profiler is named with its install line, and nothing is installed.
A C or C++ binary (an ELF file in the checkout that no Go or Rust toolchain
built) runs with gperftools' `libprofiler.so` preloaded into the program, not
into a launcher before it (`env LD_PRELOAD=... CPUPROFILE=...
CPUPROFILE_FREQUENCY=100`); a program it starts inherits the profiler and
writes the same file, so profile the program that does the work. `pprof
-proto -symbolize=local` turns the recording into a pprof profile whose frames
carry file, line and inlined functions. It needs no `perf_event_open`, so it
samples in a container or sandbox that blocks Linux perf. Build with `-g` and
`-fno-omit-frame-pointer`. Without `libprofiler.so` (`libgoogle-perftools-dev`,
`gperftools-devel`) or `pprof` (`go install github.com/google/pprof@latest`) it
is refused with those install lines.
A `python -m pytest` run whose root config's `addopts` starts pytest-xdist
workers (`-n auto`) is profiled and timed with `-n0`, since the in-process
profile of pytest's own process holds none of the workers' tests (crewAI's suite read "waits 90%"
from the controller); a `-n` typed in the command is refused with the line to
run instead.
A Python command too short to rank at pyinstrument's 10 ms (a CLI's start, a
`--version`: under 600 samples) runs again sampled every 1 ms, and the runs are
stored as one average run with every sample behind its shares; the notes say
how many ran. A longer run keeps its 10 ms profile, since the 1 ms hook weighs
on functions that make many calls and reorders near-tied rows.
pyinstrument samples the main thread alone. A run it shows handing a tenth
of its time or more to other threads or processes (waiting in an event loop's
select, on a future's result, a join or a new thread's start: `asyncio.to_thread`,
an executor, a pool started per call; or starting and waiting on worker processes)
runs again under `py-spy record --idle --subprocesses`, which samples every
thread of every process at every tick on the same wall clock, and that profile
is stored with a note: py-spy's own wrapper process is left out, the threads
and processes fold into one run, a thread parked waiting for work counts as
idle, and a wait on work the run sampled on another thread or process counts
in no bucket (it is that work, seen twice); its times add up every thread's,
as any py-spy profile's do. A run too short to rank at 10 ms (its first profile
under 600 samples) is sampled every 1 ms without pausing the program
(`--nonblocking`): paused that often, a benchmark ran 4.7 times slower and its
imports took 17 times their share. When no thread but the
main one ran work (a loop awaiting its own I/O), py-spy is missing, or its run
fails, the main thread's profile is stored and the note says why. On crewAI's
`test_project.py` the main thread showed only `Flow::kickoff` waiting in the
event loop; the worker threads hold the provider token-count retries. On
ansible-playbook the main process showed only its forks (18% of its run); its
workers hold `iter_stack`'s `inspect.stack()`, which the stored run ranks first (11% to 16% of all threads' time).
When the run ranks more than the 5 rows printed, a last line says how many more and where.
Every flag: [CLI_REFERENCE.md](../reference/CLI_REFERENCE.md#repowise-perf-profile----command).

## `perf measure`

`repowise perf measure` times the workload before and after the fix and gives a
verdict: `faster`, `slower`, `noise`, or `too_cheap` when a run is under twice what
an empty shell takes to start. With `--base-dir <base checkout>` it runs paired
rounds of base, head and an A/A control that repeats one of them, changing the order each
round, and calls a change only when the 95% interval of the per-round head/base
ratio clears the band the control measured on this machine in the same session.
A result that looks like a change but does not clear the band runs up to twice
the rounds and is decided once more, held to a 97.5% interval. The base checkout
must sit beside the head (`../main`, one filesystem): where a checkout sits can move
its time by a few percent that the control cannot see, so a base placed apart reads
`noise` with the reason and where to put it.
`--save` then `--against` compares runs from two different sessions, unpaired: a short
CPU probe timed before every run is the same code in both, and the band a change
must clear is how far that probe moved between the sessions plus the runs' own
lean, never narrower than twice that lean and at least 5%. The probe sees CPU speed and load, not a slower disk or network,
so `--base-dir` is the stronger check when a base checkout is at hand.
CPU time, child processes included, sits next to wall time, and every saved run
records the machine it ran on. `--check "<tests>"` runs a behaviour check on each
side first: when the head fails it, the verdict is `behaviour_changed` and
nothing is timed. A measured row's `verify` names its tests as that check. Every flag:
[`perf measure`](../reference/CLI_REFERENCE.md#repowise-perf-measure----command).

### `perf measure` rules

- The verdict is `faster`, `slower`, `noise` or `too_cheap`, always printed with the ratio (head over
  base) and its 95% bootstrap interval. It is `faster` only when the whole interval sits below
  `1 - band` and `slower` only when it sits above `1 + band`; anything else is `noise`.
- `--base-dir` (paired): each round runs the base, the head and an A/A control. Each pair of rounds
  runs a random order, then the same order with head and base swapped, so whatever a slot does to a
  run lands on head and base equally and a load that recurs with the rounds cannot line up with the
  order. The control repeats the base in even rounds and the head in odd ones, so both checkouts run
  equally often and a cache one checkout warms run by run favours neither. The speed is the median
  of the per-round head/base ratios, shown with their Q1 and Q3; the interval resamples whole rounds and carries the run-to-run
  noise. The band is the A/A band: how far the median ratio of each control to the run it repeats
  sits from 1, at least 2%, the lean this machine gives the same code. More `--runs` narrow the
  interval, so a change that reads `noise` may clear it with more rounds. Machine drift during the
  session lands on all three runs of a round, so the per-round ratios cancel it.
- `--base-dir` needs base and head side by side: the two run directories at the same depth,
  differing in one path component (`/work/base` and `/work/head`, or `/w/a/pkg` and `/w/b/pkg`),
  on one filesystem. The A/A control repeats a checkout in its own directory, so it cannot see what
  the directory itself does to a run (another filesystem or image layer, a deeper path that module
  lookups walk). Measured on a Node CLI: an identical, unpatched copy made at run time in `/work`
  against its install in an image layer under `/usr/lib` ran about 2% apart (head/base 0.978,
  95% interval 0.959 to 0.981, over 40 rounds) while the control's median read 1.000; on another
  machine the same kind of comparison read `slower` (1.023, interval 1.022 to 1.046). Placed
  apart, the verdict is `noise` whatever the interval says (`too_cheap` still comes first), the
  result is never extended, a warning before the runs and a `placed` line after them (not under
  `too_cheap`) say where to put the base, and the JSON carries `placed_apart` (the reason).
  Siblings written differently (one in an image layer, one copied at run time) are taken as
  equal: give both sides the same history, such as two copies made the same way.
- A paired `noise` whose estimate sits past the band while its interval does not clear it runs more
  rounds by itself, in pairs, up to twice `--runs` or 300 seconds of extra runs, whichever comes
  first (a pair starts only when it fits at the pace so far), and is decided once more over every
  round. That second look uses a 97.5% interval, so it adds about one false verdict in 200 sessions
  of unchanged code. A noise whose estimate sits inside the band, and any clear verdict, stop at
  `--runs`. The output says how many rounds ran.
- `--save` then `--against` (unpaired): the two sides run in different sessions, and the output says
  so. The speed is the ratio of the two medians, each side resampled on its own. Before every timed
  run each session times a fixed pure-Python loop (about 20 ms), the same code in both sessions: how
  far its median moved between the sessions is the machine drift. The band is that drift plus the
  larger split-half lean (each side's later half of runs against its earlier half), never narrower
  than twice that split-half noise, at least 5%, so a steady probe never narrows it.
  On simulated sessions where the machine moves 11% between them, unchanged code read `faster` or
  `slower` in 2 of 200 (twice the split-half alone: about 1 in 4). The probe sees CPU speed and
  load; a command slowed by something it does not share (disk, network) can still drift past the
  band, which `--base-dir` avoids.
- An unpaired `noise` with a band of 10% or more prints a hint saying the two sessions cannot call a
  smaller change and pointing to `--base-dir`; `--save` warns when its own runs moved 10% or more
  between their first and second half. A baseline saved before the probe existed, or under another
  Python version (the probe is Python bytecode), falls back to twice the larger split-half noise, at
  least 5%, and the hint says why.
- A baseline whose OS, architecture, logical CPU count or CPU model differs from this machine is
  refused; another host with the same hardware, or a baseline that does not record its machine,
  prints a warning.
- Too cheap to time: each session times an empty shell (`exit 0`) 5 times. When a base run takes
  under twice that, the run is mostly process start-up and its noise, so there is no speed verdict:
  the verdict is `too_cheap` and the output asks for a larger workload. This is checked before
  `slower` or `faster`. `--save` says so too.
- CPU time (user plus system, every child process included) is shown next to wall time per side,
  with the head/base CPU ratio. When runs use 1.5 CPU seconds or more per wall second the output
  says they run in parallel, where CPU time can drop while wall time holds. The verdict is on wall
  time. POSIX counts children once they are waited for; Windows counts the whole process tree
  through a Job Object.
- Wall time runs from spawn until the process is reaped, on a monotonic clock. On POSIX the run
  blocks in `wait()` and a watchdog thread enforces `--timeout`, so the end of a run is seen when
  it happens rather than at the next poll (`Popen.wait(timeout=)` polls in steps of up to 50 ms).
  A baseline in format version 1 is refused with "save it again": its POSIX run times ended at a
  poll and would read as a speedup next to a run timed this way.
- Every run must exit 0. A failing or timed-out run stops the measurement with that run's last
  output lines; it is never reported as a timing.
- Exits `0` when saved, faster, noise or too cheap, `1` when slower or behaviour changed, `2` when
  nothing could be measured (a run failed, a missing or unreadable baseline, a baseline from other
  hardware, a base that fails its check, a usage error). With `--format json`, stdout is one document either way: `mode`, `verdict`, `paired`,
  `base`, `control` (paired only) and `head` (runs, `median_s`, `samples_s`, `noise`,
  `cpu_median_s`, `commit`, `dirty`, `cwd`), `ratio` (`estimate`, `low`, `high`,
  `q1`, `q3`, `confidence`, `method`), `control_ratio` (`median`, `q1`, `q3`), `rounds` (`used`,
  `planned`, `extended`; paired only), `placed_apart` (paired, only when base and head are not side
  by side), `threshold`, `threshold_rule`
  (`aa_band`, `machine_drift` or `split_noise`), `too_cheap`, `spawn_s`, `cpu` (`base_median_s`, `head_median_s`,
  `ratio`, `cpu_per_wall`, `parallel`), `command`, `baseline`, `machine`, `measured_at`,
  `baseline_machine` and `baseline_measured_at`; unpaired only, `machine_drift` (`base_probe_s`,
  `head_probe_s`, `ratio`, or `null` without a probe on both sides) and `hint` (a string or `null`);
  an error is `{"error", "message"}`.
- Wall time is noisy evidence. The exit code is informational, for an agent to branch on; do not
  gate CI on it.

### `evidence add` flag details

- `--command` holds one program and its arguments on one line of up to 1,000 characters. Shell syntax (`;`, `&`, `|`, `$`, backticks, `<`, `>`, brackets, `!`) is refused outside quotes. A single-quoted argument holds any of them (`jq -c '.[] | select(.a)' data.json`), while inside double quotes `$`, backticks and `!` are still refused. The verify line that prints it assumes sh, bash or PowerShell quoting, not cmd.exe's. Without `--command`, a workload name that does not read as a command gets `<command that runs NAME>`.
- `--measured-at` wins over the time the file records. The file's own time comes from pprof `time_nanos`, `go test -json` event times, a JUnit `timestamp` with its offset, pytest-benchmark `datetime`, Google Benchmark `context.date` with its offset, or a v1 window's end.
- `--window` is stored with the run as a v1 file's `window` is, and its end dates a run whose file records no time. It is refused for a file that states its own window. Adding the same run again with another window corrects it.
- Evidence measured at another commit joins only functions whose body is unchanged since, and such a row's freshness is `body_unchanged` (`get_context` reads `earlier commit, same body`). A run at the indexed commit reads `stale` for a function an uncommitted change has removed since.

## `evidence add`

```bash
repowise evidence add .repowise/app.speedscope.json --workload "app" --class entry_point --commit $(git rev-parse HEAD)
repowise evidence add stacks.txt --workload "api" --class load_test --value-kind cpu --commit $(git rev-parse HEAD)
repowise evidence add .repowise/pytest-bench.json --workload "pytest bench" --class benchmark --commit $(git rev-parse HEAD)
repowise evidence add run.json --workload "nightly tests" --class unit_test --environment ci   # a v1 file with commit_sha
repowise evidence add parent.json worker-1.json worker-2.json --workload "build" --class entry_point --commit $(git rev-parse HEAD)
```

| Flag | What it does |
|---|---|
| `--workload` | What ran, e.g. `cli build`. Required. Runs of one workload and environment form its history. |
| `--class` | The workload class (below). Required, except for a test report (JUnit XML, `go test -json`), which is `unit_test` unless named, and a production file. |
| `--commit` | The full 40- or 64-character SHA measured. Required for a converted file. For a v1 file it defaults to `commit_sha`, must agree with it, and is required when the file has none. |
| `--checkout-root` | The checkout the run used. Default: the repository root. |
| `--runtime-root` | The directory a profile's code ran from, as the runtime saw it, when not the checkout: a container's `/app`, a deploy's `/srv/api`. An absolute path, never read. Frames are read under it and placed on the checkout's files. Default: the checkout. Part of the run's identity (the converted document carries `runtime_root`), so the same profile under another root is another run. A file that names its files already (v1, benchmark results, a test report) refuses it. |
| `--dirty` / `--clean` | Whether the tree had uncommitted changes. Default: the file's `dirty`, else the working tree when `--commit` is HEAD. |
| `--environment` | Where it ran, one word of up to 32 characters. Default: the OS and whether this is a CI job (`linux-ci`, `macos-local`, `windows-local`). |
| `--input-format` | Read the file as this format instead of detecting it from the content. |
| `--value-kind` | `cpu` or `wall`: the clock a converted profile sampled, when its format does not say. For a v1 file, leave it out or pass the file's own `value_kind`. |
| `--allow-partial` | Store a profile or query-count run even when more than half its entries did not map (flagged partial). |
| `--measured-at` | When the run was measured: an ISO 8601 time with its UTC offset (`2026-12-05T09:00:00Z`), which wins over the file's, or `now` for a run that just finished, used when the file records no time. Default: the time the file records, below. |
| `--format json` | The full result as JSON. |

**When the run was measured.** A stored run keeps the time it ran, which its
age (`age_days`, "Nd old") is read from. A time `--measured-at` names wins;
else the time the file itself records as an instant is read:

| Format | Time read |
|---|---|
| pprof | `time_nanos`, when the profile started (Go writes it; pprof-rs and `perf_to_profile` leave it out) |
| `go test -json` (tests or benchmarks) | the earliest event's `Time` |
| JUnit XML | the earliest suite's `timestamp`, only with its UTC offset (pytest 9, Vitest); a timestamp without one (older pytest, Ant, jest-junit, Gradle) names no instant |
| pytest-benchmark | `datetime`, written in UTC when the session ends |
| Google Benchmark | `context.date`, only with its UTC offset |
| `pg_stat_statements`, any v1 file with a `window` | the window's end (`captured_at`) |

Speedscope, `.cpuprofile` (its `startTime` counts from boot), collapsed
stacks, pstats, `jfr print` text (local time without a zone), hyperfine,
Vitest benchmarks, Criterion, BenchmarkDotNet and JMH record none, and a file's modification time
is never read (a copied profile carries the copy's), so such a run's age reads
as unknown. Profiles merged into one run take the earliest start, and only
when every one records it. Re-adding a run stored without a time fills it in;
a time given with `--measured-at` is kept until another is given. A file that
records no time takes the time `repowise perf profile` started its run, or
`--measured-at now`, which the `evidence setup` loop's ingest step passes
since it runs right after the profile.

It exits 1 when nothing was stored and 2 on a usage error. A run that reads
but does not store has `stored: false` and a `reason` (`no_index`,
`mostly_unmapped`, `nothing_matched`). A profile with no frame in repo code is
stored with no rows when its time is outside repo code (under 10% in repo code
itself, every frame left out ran outside the checkout or in generated or
vendored code, every frame names its file, and no frame names a file of this
repository from outside the checkout), so "the time is outside your code" is kept as its split; a profile
whose repo frames did not resolve is still `nothing_matched`. When a refused
profile's Python frames name repo files by a shorter relative path (`mypkg/x.py`
for the indexed `src/mypkg/x.py`: py-spy without `--full-filenames`, in a src
layout or run from a subdirectory), the result carries a `remedy` that says to
re-record with `py-spy --full-filenames`, and the text output prints it. A stored profile
run that ranks no function says why in `unranked` (JSON) and a "Ranks no
function" line: most time outside repo code, with the split and where the time
is, or `N samples, too few to rank any function (the costliest holds M, ranking needs >= 30)`
when no function reached `evidence.rank_min_samples`; `repowise health` prints
the same reason, and its `--format json` carries it as `measured_costs`
(`{status, note}`). A Python frame whose file is a relative path (py-spy without
`--full-filenames` writes each file relative to the `sys.path` entry it was
imported from, `app\work.py` on Windows) is read from the checkout root, with
`/` for `\` and without case on Windows, only when that path is an indexed
file; any other relative path (the standard library's `json\__init__.py`, a
repo file named from a subdirectory, a path that climbs out with `..`) stays
outside the checkout, and a short standard-library wait (`multiprocessing\pool.py`,
`threading.py`) reads as a wait as its full path does. The profile does not record its working directory, so
`--full-filenames` remains the exact way. A file refused before it is read
(`file_too_large`, `invalid_evidence`) prints an `error`, `message` and
`remedy` instead; for `file_too_large` the remedy is the `repowise config set
evidence.max_file_mb <n>` line that admits the file. The text output names what was
stored, what was skipped by reason and whether the run reads as stale. An
`entry_point` profile too short to rank anything is stored with a warning: a
program that deferred its work or printed its usage measured little. A profile
that counted its samples is too short when the whole run holds fewer than
`evidence.rank_min_samples` of them and ranks no function. One that counted
none is too short when its wall-clock time is under 3 seconds. A CLI's cold start of a
second or two that holds more samples is the workload, and gets no warning. The JSON
result carries `stored`, `kind`, `workload`, `class`, `commit_sha`, `environment`,
`index_commit`, `stale`, `dirty`, `entries`, `matched`, `skipped`, `unlinked`,
`mapping_partial`, `unmatched_sample`, `tests_failed`, `input_format`, `profiles`,
`conversion` (for a converted profile: `total`, `unit`, `repo_self_share`,
`wait_share`, `library_share`, `child_process_share`, `idle_share` when a
thread idled, `managed_share` for a `dotnet-trace` run, `explained_share`,
`skip_rate`, `skipped_share_by_reason`, `self_unattributed`, `symbols`,
`samples`: the run's sample count, null when its stacks did not count them),
`warnings` when there is one, and once stored `run_id`, `restamped`,
`rows_written`, `truncated` and `runs_pruned`. Every flag:
[CLI_REFERENCE.md](../reference/CLI_REFERENCE.md#repowise-evidence).

### Several profiles of one run

A profile of one process misses the work of the processes it starts. When a
run has workers, profile each process and pass every file to one `evidence
add` (several FILE arguments, or a directory holding them): they merge into
one run before the join, so the run is stored, ranked and superseded as one,
and its shares are over every process's samples. The files share the run's
flags (workload, class, commit, clock) and must share a format, a unit and a
tool; mixed ones, the same file twice, and v1 files or benchmark results given
together are refused with the reason. The merged run does not depend on the
order the files are named in.

`perf profile -- node ...` passes `--cpu-prof` through `NODE_OPTIONS` as well,
so a `node` child the program starts (a `child_process` fork, spawn or
`execFileSync`) writes its profile into the same directory and merges with the
rest. A child that is not `node` is not profiled.

A `.cpuprofile` records when each sample was taken on the machine's monotonic
clock, which every Node process and worker thread shares. In a merged run of
them, a sample of a thread that waits (`(idle)`, which is all a main thread
waiting on its worker shows) or is blocked in a synchronous spawn
(`spawnSync`, `execFileSync`, `execSync`) while another of the files was busy
counts in no bucket and charges no self time: that work is on the other file's
own stacks, as a Python pool's wait on its workers is. A wait before another
file started, after it ended, or while every other file waited too stays a
wait. Which file a thread waited on is not recorded, so a wait on something
else (a socket) in that window is left out too.

A single profile that spent at least 1% of its time starting or waiting on
other processes is stored with a warning (`warnings`, `code:
unprofiled_child_processes`, with the share). The signal is the parent's own
frames below its innermost repo frame, so what it sees depends on the format:

| Format | Seen | Not seen |
|---|---|---|
| Speedscope, collapsed stacks (Python) | `multiprocessing` and process pools, `subprocess`, `os.fork` and `os.posix_spawn` frames | Workers the parent never waited on while sampled; `py-spy --subprocesses`, which already holds the children, still warns |
| Go pprof | `os/exec` and `os.(*Process)` frames | Goroutines are in the profile already, so only other processes count |
| `.cpuprofile` | `child_process`, `cluster` and worker-thread frames | Which file belongs to which process |

With several profiles no warning is given: which process each file sampled is
not recorded, so a missing worker cannot be told apart.

A run in which no sampled frame is in the checkout (nothing matched, every
frame outside the repository) gets the same warning however many files it
came in, with a message of its own: it profiled a process that runs none of
the repo's code, such as a prefork server's master (gunicorn's arbiter forks
its workers with no frame a profiler shows, then sleeps) or a launcher. Its
"Ranks no function" note says to re-record with `py-spy record --subprocesses`
or profile the worker processes, instead of "libraries hold 100%: calling
them less moves it", since no repo code called those libraries. A master
that imported the app before forking (gunicorn `--preload`) sampled the
app's module bodies, so it reads as a run of repo code.

Every run carries an environment tag, the OS and whether it ran in a CI job
(`linux-ci`, `macos-local`), unless `--environment` names another. Runs of
one workload in different environments keep separate histories. The tag does
not catch everything that slows one machine (antivirus scanning on file open,
for one); two agreeing runs are the guard.

A server that receives the same file calls
`repowise.core.evidence.add.ingest_evidence(session, repo, data, repo_path=..., workload=..., workload_class=...)`
with the file's bytes (or `(name, bytes)` pairs for the profiles of one run),
an open session, the repository row and the checkout the index was built from,
plus the other options above as keywords. Its environment defaults to
`unknown`: only the machine that ran the profile can tag it. It runs the
same checks, stores the same run and returns the same result; a file or option
it will not take raises `EvidenceRefusedError` with a `code`, the `option` at
fault and a `hint`.

### Workload classes

The class says what kind of run produced the numbers, so a reader knows how far
they reach.

| Class | The run | What its numbers stand for |
|---|---|---|
| `unit_test` | The test suite, profiled or timed | Where time goes while tests run; test-shaped, not production-shaped |
| `benchmark` | A benchmark run | One series per benchmark, named by the benchmark; never the cost of the production functions it calls. A benchmark profile ranks no function and never leads: each benchmark gets about the same time, so a function's share tracks how many benchmarks target it. Benchmark results list per benchmark, with the function it measures (a function it calls directly whose name its own name carries) and its time and allocations per operation |
| `entry_point` | A real command or a request replay, profiled | Where time goes on that path |
| `load_test` | A load test, profiled | Where time goes under that load |
| `production` | Production traffic, from a [production file](#production-files) or a verified source | Where time goes for real users over a window; `--class production` is refused |

`setup` ranks its targets `entry_point`, then `benchmark`, then `unit_test`, so
the first profile it asks for is the one closest to real use.

## Kinds and input formats

One file holds one run of one kind; the profiles of one run's processes may come in
several files (see [Several profiles of one run](#several-profiles-of-one-run)).

| Kind | Entries | Input formats read |
|---|---|---|
| `profile` | Per function: self and inclusive value | Speedscope JSON, pprof, V8 `.cpuprofile`, `jfr print` text, collapsed stacks, Python pstats / cProfile, or a v1 document |
| `benchmark` | Per benchmark: one series value | pytest-benchmark JSON, Google Benchmark JSON, `go test -bench` output, hyperfine JSON, Vitest benchmark JSON, Criterion estimates, BenchmarkDotNet full JSON, JMH JSON, or a v1 document |
| `test_timing` | Per test: duration and outcome | JUnit XML, `go test -json`, or a v1 document |
| `query_count` | Per test or request and call site: statements issued | A v1 document |
| `route_latency` | Per method and route template: requests, p50, p95, total time, errors | A Prometheus scrape of Micrometer's or OpenTelemetry's HTTP server timer, or a v1 document |
| `statement_stats` | Per normalized statement: calls, total and mean time, rows | A `pg_stat_statements` CSV, or a v1 document |
| `error_event` | Per error group: events and users over the window, and one sample event's stack, release and route | A Sentry event's JSON, a `repowise-sentry` export, OTLP/JSON traces or logs, any other tracker's `errors-export`, or a v1 document |

The format is detected from the content, never the file name;
`--input-format` names it instead (`repowise-evidence-v1`, `speedscope`,
`pprof`, `cpuprofile`, `pstats`, `pytest-benchmark`, `google-benchmark`, `go-test-json`, `jest-json`, `go-bench`, `hyperfine`, `vitest-bench`, `criterion`, `benchmarkdotnet`, `jmh`,
`junit`, `pg-stat-statements`, `micrometer-prometheus`, `jfr`, `collapsed`, `errors-export`, `sentry-issues`, `sentry-event`, `otlp-json`, or one a plugin registers).

Every kind is one entry of the kind registry (`repowise.core.evidence.kinds`):
its entry validator, the join it needs, the table its rows go to, its
retention and the workload classes it takes. One more name is reserved,
with a shape and no reader yet, so a document of that kind is refused:
`executed_set` (production coverage: the `symbols` or `files` executed at
least once over the run's `window`). A plugin kind stores into one of the
built-in row tables; a kind with a table of its own waits for a core
migration.

### Profiles as the profiler wrote them

| Format | Written by | What a frame carries |
|---|---|---|
| `speedscope` | pyinstrument through its API, as `setup` prints (sampled), `pyinstrument -r speedscope` (evented, no sample count), `py-spy record --format speedscope`, any Speedscope exporter | name, file, line (and column for JavaScript); sampled and evented profiles, every thread merged |
| `pprof` | `go test -cpuprofile cpu.pprof`, `go tool pprof -proto`, `perf record -e cpu-clock -g` converted with `perf_to_profile` and given its files and lines by `pprof -proto` with the binary (Free Pascal built with `-gw3`), any `profile.proto` CPU profile, gzipped or not | function, file, executing line and the function's start line; a call the compiler inlined is a frame of its own. The weight is the `cpu` (or `wall`) sample value, nanoseconds for Go, with the sample count beside it, or the `cpu-clock` / `task-clock` event value of a `perf_to_profile` profile; memory, block, mutex and hardware-counter profiles are refused |
| `cpuprofile` | `node --cpu-prof`, as `setup` prints, `bun --cpu-prof` (`perf profile -- bun <script>.ts`), or a CPU profile saved from a browser's developer tools (plain JavaScript) | function name, `file://` URL or path, and the function's start line and column. Frames join by file, line and column only, never by name: V8 names a function by its own name. Bun's `(module)` frame is a file's top level, as V8's unnamed one is. `node:` modules and the runtime (`(program)`, `(garbage collector)`) sit outside the checkout, `node_modules` is a library, and both are charged to the calling repo function; `(idle)` is a wait. The weight is the time to the next sample, in microseconds, with one sample each; the clock is `wall` |
| `speedscope` from `dotnet-trace` | `perf profile -- dotnet <app>.dll` (launched under `dotnet-trace collect --format Speedscope`), or `dotnet-trace collect -p <pid> --duration 00:00:02:00 --format Speedscope -o run.nettrace` attached to a server under load, as `setup` prints | `Module!Namespace.Type+Nested.Method(params)` per frame, no file or line; the clock is `wall` (thread time: the sampler stops every managed thread once a millisecond, waiting ones too). Each frame goes on the indexed `.cs` file that declares its type, by namespace and type, not by directory. A thread's intervals are runs of 1 ms samples, so it counts one sample per millisecond of its time (the sampler's default rate; a rate changed with `DOTNET_EventPipeThreadSamplingRate` would count wrong). A thread blocked in a monitor, wait handle, semaphore, sleep, blocking task wait or the socket engine's poll is a wait; with no repo frame on it, blocked in native code below the wait, it is an idle thread, out of the run's total (see Idle threads below). Frames of an assembly none of the checkout's frames joined from (`System.Private.CoreLib`, `Microsoft.EntityFrameworkCore`) are libraries. The share of the run on the export's `CPU_TIME` leaves is printed as `managed code running` (its other leaf, `UNMANAGED_CODE_TIME`, is native code, computing or blocked) |
| `jfr` | `perf profile -- java ...` without async-profiler, or `jfr print --events jdk.ExecutionSample --stack-depth 64 run.jfr > run.txt` of a JDK Flight Recorder run (`-XX:StartFlightRecording=filename=run.jfr,settings=profile`, through `JAVA_TOOL_OPTIONS` when the build pins surefire's `argLine`) | class, method, parameter types and executing line per frame, one sample per event; the clock is `cpu`. Frames name no file: each goes on its class's indexed `.java` or `.kt` file by package directories and class name. `jfr print --json` is not read (about 1 KB per frame) |
| `collapsed` | `py-spy record --format raw --full-filenames`, async-profiler `-o collapsed` (with `lines` or `sig` for overloads; `perf profile -- java ...` uses `sig`), jfrconv, `perf script \| stackcollapse-perf.pl` for C and C++, `perf profile` for Rust (`perf script` with source lines, each frame `name (path:line)`), or any folded file whose frames read `name (path:line)` | one `frame;frame;frame count` line per stack. A frame with a path but no line (`py::name:path` from the Python perf trampoline) has nothing to check its name against and is skipped as `bad_line`. A JVM frame with no line joins by class and method when one method has the name, by parameter count and types from a `sig` descriptor among overloads, else `ambiguous` |
| `pstats` | `python -m cProfile -o app.prof`, or any `pstats.Stats.dump_stats()` marshal file | function, file, line, and exact call count. Deterministic tracer: provides an ordering of functions only, never a share of the run (tracer overhead scales with call count). |

- **Clock.** A profile needs `cpu` or `wall`. pyinstrument, cProfile and `.cpuprofile`
  output is wall clock and pprof says its own sample type; for py-spy,
  collapsed stacks and other Speedscope exporters pass `--value-kind`.
- **TypeScript and bundled code.** A profile whose frames name TypeScript files
  of the checkout directly joins only when its positions are the source's. Bun
  and Node 22.18 and later (type stripping) run a `.ts` file as it is and
  report where each function starts in it; Vitest, Jest and ts-node compile it
  first and report positions in their output, under the same file name. The
  run decides which: each frame whose name the index holds in its file must
  start on the line a function of that name starts on. A function the index
  does not hold at that line (a `const` arrow nested in a function) agrees
  when its source line binds the frame's own name (`const setState = ...`)
  with the function starting at the frame's column; that position singles it
  out even when a type member or another function elsewhere in the file has
  the same name. At least two agree, or one bound under a type annotation
  (`const setState: Setter = (...) =>`, which a compiler strips, so its
  output cannot put the function at that column), and none lies outside
  every function of its name (a multi-line signature, where
  the runtime reports the parameter list's line, decides nothing), or the
  whole profile is refused with the recipe that works (unless those frames
  are charged under 10% of the run, counting the stacks on which one is the
  innermost frame of code maintained here, so a dependency's time goes to it
  and checkout modules it imports keep their own; under that share repo code
  moves a run little, so a config file a JavaScript CLI loads through its
  TypeScript loader is skipped as `unsupported_language`, its time left
  unattributed, and the rest joins): `repowise perf profile
  -- bun <script>.ts`, or `node <script>.ts` on Node 22.18 or later, with a
  script that calls the code. Files that differ from the index and
  dependencies are not read for the check, and a format without columns
  never qualifies. Or profile the emitted JavaScript with a
  `//# sourceMappingURL=` comment and a local Source Map v3 file. Before joining, the shared converter maps
  positions to the original checkout source (JavaScript or TypeScript), then
  applies the usual position, dirty-file and code-origin checks. Map sources
  are checkout-relative paths or webpack's `webpack://<namespace>/<path>`
  form (Next.js writes `webpack://_N_E/./src/page.tsx`), read from the
  deepest directory above the map where the file exists; a webpack module
  that names no file (`webpack://_N_E/?3f2a`) stays unjoined, as does a
  Turbopack source (`turbopack:///[turbopack]/...`, its runtime and Next's
  internals; Turbopack names the project's own files by relative path). An
  indexed map (`sections`, which Next 16's default Turbopack build writes) is
  read as one map, each section at its offset and running until the next
  begins (the last to the bundle's end); a line two sections share is left
  unmapped, and sections out of order, overlapping or starting outside the
  bundle refuse the map. A frame whose original position in a script is one
  no function can start at (a minifier can put an inlined function or a
  module wrapper on a call or the statement before it: `return
  hash(getAppSecret())`) stays unjoined, since the profile names where its
  function starts. Generated bundles
  with usable maps can resolve to maintained sources; vendored files remain
  libraries. A map whose source is itself JavaScript naming its own map (a
  facade package that re-bundles another package's `dist/*.mjs`) is followed
  into that map, up to 8 maps after the bundle's own; a link that does not
  hold there (a missing or unusable map, a position it leaves unmapped or
  does not reach, an edited file, a cycle) leaves that frame `not_indexed`
  instead of refusing the profile. A bundle with no `sourceMappingURL` comment joins at its own
  positions. When a bundle's comment points at a map that cannot be used
  (missing, inline `data:`, remote, an indexed map whose section names
  another map by `url`, or with sources outside the
  checkout or in another scheme), a generated bundle stays a library frame,
  and any other bundle refuses the whole profile with an error naming that
  bundle. A frame at a position the map leaves unmapped (tsc's shebang line,
  a helper the compiler wrote) is skipped as `not_indexed` and the rest of the
  profile joins; a frame past the map's last line still refuses it, since that
  map was built from another bundle. Generate
  external maps for every bundle the profile runs. Collapsed frames without
  columns need exactly one mapping segment starting at column zero on their
  generated line.
- **Wrapped JavaScript handlers.** `const createUser = catchAsync(async (req,
  res) => ...)` and `export const GET = withWorkspace(async (...) => ...)`
  bind a wrapper's result, so the index holds a variable, not a function. A
  frame outside every indexed function joins that binding when it starts at
  the first argument of the call by a plain name that opens the binding's
  value (or of calls nested there, each the first argument of the one
  before), with a function
  starting at that column: nothing but the binding, the callees' names and
  opening parentheses stands before it, so no other function can start
  there. A function a curried arrow returns on its own first line
  (`const catchAsync = (fn) => (req, res, next) => ...`) folds into it. A
  callback written inside the handler, a handler passed as a later argument
  (`withAuth(options, async (req) => ...)`) or inside an options object, a
  method's or a timer's callback (`users.map(...)`, `setTimeout(...)`), an
  awaited or constructed call, and a binding inside a function (which folds
  into that function) are left as before.
- **Go `-trimpath`.** A binary built with `-trimpath` names its files by import
  path (`example.com/api/users/handler.go`). A file of a module a `go.mod` of
  the checkout declares (or a local `replace` binds) is placed in that
  module's directory, the longest module path deciding; a module path two
  directories declare places nothing; the standard library, dependencies and this module at
  a released version (`example.com/api@v1.2.0/...`) stay outside. A profile
  with no Go file of the repository's modules is refused. A build made in
  another directory (CI, a container) joins with that directory as
  `--runtime-root`.

### Benchmark results as the runner wrote them

| Format | Written by | What a benchmark carries |
|---|---|---|
| `pytest-benchmark` | `pytest --benchmark-only --benchmark-json=PATH` | `fullname` (the pytest node id, parameters included) names the series; `min`, `max`, `mean`, `median`, `stddev` in seconds, `rounds`, `iterations` |
| `go-bench` | `go test -bench . -benchmem` saved to a file, as text or `-json` | the package import path and benchmark name (`example.com/m/strs.BenchmarkJoin/n=5`) name the series; time per op in `ns`, `allocs_per_op`, `bytes_per_op`, `iterations`; `-count=N` repeats fold into one value with `rounds` |
| `hyperfine` | `hyperfine --export-json PATH` | one series per result, named `command 1`, `command 2`, ... (the command line is never stored); `min`, `max`, `mean`, `median`, `stddev` in seconds, `rounds` (the number of timed runs) |
| `google-benchmark` | a C++ binary built with Google Benchmark, run with `--benchmark_format=json` | `name` (``BM_Sort/1024``) names the series; a plain run carries `mean` and `median` from its one `real_time` with its `iterations`; a run with `--benchmark_repetitions` folds its `mean`, `median` and `stddev` aggregate rows into the entry, and `iterations` is the repetition count. A row marked `error_occurred` or `skipped` ran no timing and is counted under `skipped` (`failed`, `skipped`), not stored. The row's `time_unit` is the unit; the file carries no source path, so no entry claims a function |
| `vitest-bench` | `vitest bench --outputJson=PATH` | `fullName > name` names the series, with a numeric suffix on repeated names; `min`, `max`, `mean`, `median` in milliseconds, lower is better, and `rounds` from `sampleCount` |
| `criterion` | Cargo Criterion, `target/criterion/<group>/<id>/new/estimates.json` | one series, named by the sibling `benchmark.json`'s `full_id` (`criterion benchmark` when that file is missing); `mean`, `median`, `stddev` from the point estimates, in nanoseconds |
| `benchmarkdotnet` | BenchmarkDotNet's `JsonExporter.Full` (`*-report-full.json`) | `FullName` (`Shop.CartBench.Total`, parameters included as `(Size: 10)`) names the series, one per case; `Median`, `Mean`, `Min`, `Max`, `StandardDeviation` in nanoseconds, lower is better, `rounds` from `N`; `bytes_per_op` from `Memory.BytesAllocatedPerOperation` with `[MemoryDiagnoser]` |
| `jmh` | JMH, `java -jar benchmarks.jar -rf json -rff PATH` | one series per benchmark, mode and `params`, named `com.acme.CartBench.total (avgt)` with any parameters after it (`[size=10]`); `mean` from `score`, `min`, `median`, `max` from the 0th, 50th and 100th `scorePercentiles`; `thrpt` in `ops/s`, higher is better, `avgt`, `sample` and `ss` in `ns` per op, lower is better; `rounds` (measurement iterations times forks), `bytes_per_op` from `-prof gc`'s `gc.alloc.rate.norm` |

- The node id without its parameters is the benchmark function's symbol id, so
  `benchmarks/test_io.py::TestCache::test_get[small]` links to
  `TestCache::test_get` in `benchmarks/test_io.py`, and only that exact symbol.
  A benchmark whose function is not indexed keeps its series, counted under
  `unlinked`. Node ids are relative to pytest's rootdir, so run pytest from the
  repository root; from a subdirectory every benchmark is `unlinked` as
  `unknown_file`.
- `--commit` is required. The commit pytest-benchmark recorded is a
  cross-check only: a file that recorded another commit is refused. Its `dirty`
  flag is kept unless `--dirty` or `--clean` says otherwise.
- Machine details, parameters and `extra_info` are not read.
- **Go.** The package's directory comes from the `go.mod` files under
  `--checkout-root`, and the benchmark links to the `BenchmarkX` function in
  that directory's `_test.go` file. The `-P` GOMAXPROCS suffix is dropped
  when every result of the package ends in the same one and a top-level
  result or a `=== RUN` line (`-v`, `-json`) shows it is GOMAXPROCS;
  otherwise (`-cpu 1,4`, GOMAXPROCS 1 where Go prints none, or only
  sub-benchmarks in plain output) names stay whole. Over repeats the
  fewest allocations and bytes are kept: a stray allocation only ever adds.
  Allocations and bytes per operation are exact; time per operation is not.
  `repowise perf check` gates a change on allocations per operation.
  A failed top-level benchmark is counted under `skipped` as `failed`; output with no
  result line is refused. Text that PowerShell 5 redirected (UTF-16) reads
  the same. Custom metrics (`MB/s`, `b.ReportMetric`) are not read. A
  result that a benchmark's own printing split over two lines is joined
  back.
- **BenchmarkDotNet.** The benchmark links to its method in the one `.cs` file
  under `--checkout-root` (`bin`, `obj` and `.git` skipped) that declares its
  namespace, its type (and every type a nested `Outer+Inner` names) and the
  method exactly once; overloads, a method declared in two files or a type
  in nested `namespace` blocks keep the series without a function. Bytes per
  operation are exact; time per operation is not, and BenchmarkDotNet records
  no allocation count. A benchmark with no `Statistics` (it failed) is counted
  under `skipped` as `failed`. Cases that share a `FullName` (one benchmark
  under several jobs) keep the first and count the rest as `duplicate`.
  Host details, `Measurements` and `Metrics` are not read.
- **JMH.** The benchmark's class names its file: `com.acme.CartBench.total` links to
  the method `CartBench::total` in the one `.java` or `.kt` file under `--checkout-root`
  whose path ends in `com/acme/CartBench`. A nested class's method,
  `com.acme.CartBench$Inner.run`, links to `Inner::run` in its outer class's file, the
  id the index gives a nested class's method. The method is joined exactly, never by its
  bare name. A class no file or two files match, or a name with an empty `$` part
  (`CartBench$.total`), keeps its series, `unlinked`. Scores in
  another time unit are converted; a unit JMH does not use stays as written. `scoreError`,
  the JVM and its arguments, and other secondary metrics are not read.
- A Criterion estimate links to no function either: the confidence intervals and a null `slope` are not read, and the entry is named `criterion benchmark` when the sibling `benchmark.json` is missing.
- A hyperfine result links to no function: it times a command line, not a symbol, so every entry is a series on its own. `user`, `system`, `parameters` and the exit codes are not read.
- Vitest's labels include nested suites. Each result stays a standalone series.

### Test reports as the runner wrote them

| Format | Written by | What a test carries |
|---|---|---|
| `junit` | `pytest --junitxml=junit.xml`, Maven Surefire (`target/surefire-reports`) and Gradle (`build/test-results/test`) by default, Vitest `--reporter=junit`, jest with `jest-junit`, Mocha `--reporter xunit`, RSpec with `rspec_junit_formatter`, PHPUnit or Pest `--log-junit junit.xml` | `classname`, `name`, `time` in seconds, and the outcome from a `failure`, `error` or `skipped` child; `file` when the runner writes it |

| `go-test-json` | `go test -json` saved to a file (`> go-test.json`) | each top-level test's `pass`, `fail` or `skip` event with its `Elapsed` seconds. A test run more than once is one entry, failed when any attempt failed, with the median duration of the attempts that ran; subtests are inside their parent's time and are not stored |
| `jest-json` | `jest --json --outputFile=jest.json`, `vitest run --reporter=json --outputFile=vitest.json` | each test's `ancestorTitles` and `title`, its `duration` in milliseconds and its `status`; a `pending`, `todo` or `skipped` test is stored as skipped with no duration |

- A Maven or Gradle report directory, one file per test class, is one run:
  pass the directory (or several report files) as FILE. A multi-module build
  writes one directory per module; a quoted glob
  (`'**/target/surefire-reports/*.xml'`) names them all, and `evidence add`
  expands it from the current directory itself.
- A run in which every test errored (a collection or session error) is
  refused: it timed no test.
- **Jest and Vitest JSON.** A test is stored under `path::describe > title`
  with its file, and is never linked to a function: an `it()` callback has no
  name, so a title that matches a helper in the file would be a wrong link. It
  keeps its timing and is counted under `unlinked`. A file outside the checkout
  keeps its timings with no path.
- **Go.** A test links to the `TestX` function in its package's `_test.go`
  file, found as for benchmarks; one outside the checkout keeps its timing
  under `<package>::<name>`. A `go test -json` file holding benchmark results
  is read as benchmarks (`go-bench`). UTF-16 output from PowerShell 5 reads
  the same.
- Mocha 11.6 and later write each test's file relative to where Mocha runs
  (`showRelativePaths`); older releases write it absolute, and those tests keep
  their timing without a file. The files in it that
  are not JUnit XML (Surefire's `.txt` summaries, `failsafe-summary.xml`, a
  file that declares a document type) are left out.
- A test is stored under its `path::qualname` id, the id coverage contexts
  use, and linked to its indexed test function, parameters cut
  (`test_adds[1]` and `addsItem()` link to `test_adds` and `addsItem`).
  A JavaScript or TypeScript case (Vitest, Jest, Mocha) is a callback passed
  to `it(...)` with no symbol of its own, and its name (`cart > adds an item`)
  is a string, so it links to its test file's module symbol
  (`test/cart.test.ts::__module__`), the case a runner takes, and never to a
  function of the file that shares its name.
- A test report is stored as `unit_test` unless `--class` names another
  class. `repowise evidence tests` reads the stored timings: the slowest
  tests and the groups of tests that make the suite slow.
- A runner that does not write the file (pytest's default report, Surefire,
  Gradle) names the test by its dotted `classname`; the test is placed on the
  one indexed file that name leads to (`com.acme.CartTest` to
  `src/test/java/com/acme/CartTest.java`) among the files the health index
  holds. A name that leads to no file, or to two, keeps its timing under the
  runner's name, counted under `unlinked` as `unplaced`. jest-junit names files
  only through its options, so `setup` gives a jest unit the environment
  `JEST_JUNIT_CLASSNAME={filepath}` (plus `JEST_JUNIT_FILE_PATH_PREFIX` with the
  unit's directory below the root), which makes each classname the test's
  repo-relative file. A path outside the repository (an absolute `file`) is not stored: the
  test is placed by its classname, or keeps only its own name when the
  classname is that path.
- A single report that declares a document type is refused.
- Timing is not exact evidence: a test's time includes its fixtures. A fixture
  shared by a class or module runs inside the first test that needs it, so the
  first test of each `classname` that ran is stored with `first_in_class`. A test run
  again in one report (a rerun plugin) keeps its first attempt; the rest are
  counted as `duplicate`.
- `--commit` is required; the report records none. Captured output,
  properties and failure messages are not read.

### Production files

`route_latency` and `statement_stats` are production kinds: every run of them
is stored as `production`, so `evidence add` takes no `--class` for them (a
typed class, `production` included, is refused). `--commit` is optional: a
production window spans deploys. A file that names the window (`window`) and
the commits deployed in it (`commit_sha` the newest, `base_commit_sha` the
oldest) keeps them on the run; one that names no commit is stored with a
"deployed commit unknown" warning, and its rows never rank against code
changed since. Every run listing names a production run's window and deploy
as its rows' claim, `window`: "in production over 2026-10-30 to 2026-11-26,
deployed commit unknown" (`evidence status`, the REST `status`, `runs` and
`measured` routes, and `get_health`'s measured `runs`). A run of any other
class has no `window` key.

#### Production errors

`error_event` is a production kind too. One run is one workload (a Sentry
project, an OpenTelemetry service), one environment and one window, never one
per release, so the newest run of a workload holds every release the window
saw. An entry is one error group: `count` and `users` are its totals over the
window, and its stack, release and route come from one sample event. Only that
sample's frames are joined, and only at that sample's commit
(`evidence/error_groups.py`, the `stack` join):

- **Each sample is checked at its own commit**, once per distinct commit
  (`_code_state`, as a clean run of that commit). A sample with no commit
  joins no frame (`release_unknown`), nor one git cannot read here
  (`release_unreadable`), nor any sample against an index with no commit
  (`index_commit_unknown`), nor a SHA that names a tree or blob instead of a
  commit. A file that differs between the sample's commit and the indexed
  commit joins nothing (`changed_since_release`), nor a file the index read
  with uncommitted edits (`dirty_file`). The run's own `commit_sha`
  is never read for the join, so no "deployed commit unknown" warning is
  given. An `error_release_unchecked` warning counts the groups that placed no
  frame for their release. What each sample's check found is part of the run
  key, so the same file added again after a commit is fetched, or a file is
  edited or restored, joins afresh.
- **A host with the index and no clone** (hosted Repowise) passes the indexed
  commit's first-parent chain instead (`evidence/commit_chain.py`:
  `read_commit_chain(root, head)` where the clone is, `CommitChain` as
  `history=` to `ingest_evidence`, `ingest_batch` or `store_evidence`). The
  files between two commits on it are the union of the files each commit
  between them changed against its first parent: never fewer than
  `git diff --name-only` names, sometimes more (a change undone), so a frame
  that joins through the chain joins through git too. A commit off the chain
  or past its end (1,000 commits, 100,000 file names) reads
  `release_unreadable`, as does every sample of an error file stored with
  neither a checkout nor a chain. A profile's commit is checked through the
  chain the same way, and frames in a changed file are skipped whole
  (`changed_since_profile`).
- **Source for such a host.** With no checkout, frames that need source
  (JavaScript, a Python decorator line, a collapsed C++ stack placed by name)
  join only when the host also passes `read_text=`: a callable from a
  repo-relative `/`-separated path to that file's text as git holds it at
  the indexed commit (looked up by its exact name), None for no such file.
  A profile goes through `store_evidence`; with no checkout,
  `ingest_evidence` and `ingest_batch` take error files only. Each path is
  put under the repository root before the callable sees it: an absolute
  path, a drive, a NUL or a `..` that climbs out reads as no file and is
  never asked for. It is read only for a run whose code reads the same as
  the indexed code: at the indexed commit, or at a commit no file differs
  from. A file changed or deleted since, read as indexed or as missing,
  could decide where an unchanged file's frames land (which definitions a
  name has, which of two copies a source map names), so a release or
  profile with any changed file, uncommitted edits, or a commit that was not
  compared reads nothing and its frames that need source do not join. A
  profile that does not say it was dirty is read as clean. Left out, the
  checkout's files are read as before.
- **Frames** join by the exact lookup every location kind uses, by `path`,
  `function` and `start_line`, and a `start_line` that names another function
  than the one the name joins reads `line_mismatch`. A library frame (`in_app`
  false) never joins.
- **Raised in** is the innermost frame of the exception reported (`chain` 0)
  that is under the root and not library, vendored or generated code. When
  that frame does not join, `raised_symbol_id` is empty with the frame's
  reason (counted under `unlinked`). The frame above it is never named
  instead. A group whose reported exception has no such frame reads
  `no_app_frame`.
- **Route**: the sample's `method` and `route` join their handler exactly as a
  `route_latency` row does, only for a sample whose commit was checked and
  whose handler's file did not change since. When the stored routes name
  services (several in one repository), the handler's service must hold one
  of the sample's joined frames: two services may serve one template, and the
  one the index read need not be the one that failed. The route table's
  fingerprint is part of the run key.
- **Caps before the join**: 30 frames per sample (cut frames are counted in
  the add result's `frames_truncated`), 500 groups per run, most users then
  most events first (unknown users last, the rest counted as truncated), and
  `evidence.errors.max_workloads` (default 20) error workloads per repository.
  A run of one more is not stored (`reason: max_workloads`), since every
  workload keeps its newest run.
- **Empty windows are stored**: a run with no group is a fact ("no errors over
  12-05..12-06"), not a gap. A run must state its window (`window` or
  `--window`). A file whose every entry was refused is not stored.
- **Kept, not dropped**: a group that names no function keeps its row, with
  its reason.

`evidence status` gives an error run one line, `sentry:sentry.io/acme/api (errors,
production): 41 groups over 11-29..12-06, 33 placed on a function.`, with a
second line naming the groups whose release could not be checked and how to
set it. Its JSON carries `errors: {groups, placed, unplaced}` (unplaced by
reason) on that run only.

#### Native and .NET frames in error stacks

For C and C++ crashes from sentry-native, upload the build's debug files before
it ships (`sentry-cli debug-files upload ./build`), set
`SENTRY_RELEASE=$(git rev-parse HEAD)` (or
`sentry_options_set_release(options, "<sha>")`), and pass the source root the
build compiled from as `--runtime-root` (such as `/src/game`). For C#, ship the
portable `.pdb` files with the app, pass the directory it was built in as
`--runtime-root` and set `SENTRY_RELEASE` to the commit SHA.

A sentry-native crash's signal (`SIGSEGV`, `SIGABRT`) is its type. Frames in
the C and C++ runtimes and in system headers (libc, libstdc++, `ntdll.dll`,
`/usr/include`) are passed over, so a crash inside `strlen` or
`std::vector::at` names the repository function that called it. A lambda
reads as the function it is written in, an inlined template as itself. Two
kinds of frame place nothing: a frame with no file in any other module, and
every frame Sentry recovered by scanning the stack. Sentry marks native
frames in-app only through the project's stack trace rules. With no rules,
each frame's file decides. A crash Sentry could not symbolicate places
nothing.

A C# frame is placed by the file and line its portable PDB gives it. With no
release set, the .NET SDK reports `<assembly>@<version>`, which places
nothing. A handler written inline in top-level statements and a property
getter place nothing.

These rules were measured on real apps with planted faults, reported by the
real SDKs: 0 wrong functions and 0 wrong frames, and no frame placed when the
release was unset, another commit, or not a SHA.

| Language | Sources measured |
|---|---|
| Python (Flask, FastAPI, Django) | Sentry, OpenTelemetry traces and logs |
| Java (Spring MVC), Kotlin (Spring Boot) | Sentry, OpenTelemetry traces and logs |
| C# (ASP.NET Core) | Sentry, OpenTelemetry traces and logs |
| Go (gin) | OpenTelemetry traces |
| C and C++ | sentry-native |

#### New error groups

A group is **new** when the newest run of its workload and environment holds
it and no earlier stored run of that workload and environment does. Only an
unhandled group at error or fatal level, with at least 5 events or 2 users,
and placed on the function it was raised in counts. The first run of a
workload and environment is a baseline, so nothing in it is new. A
fingerprint version change re-keys every fingerprint group, so the first run
at a new version is a baseline for those groups too. A group is remembered as
far back as stored runs go (`history_runs`), and a group the tracker says it
first saw before the oldest stored run is never new. When an earlier run kept
only its first 500 groups, a group is new only if the tracker says it first
saw it after that run started. Alerts read this one rule
(`crud.new_error_groups`).

#### When setup offers an error tracker

`evidence setup` (under `errors`) and `repowise next` (rule
`plugin_suggested`, `plugin: "sentry"`) offer the tracker connection when
production code declares a Sentry SDK or an OpenTelemetry SDK and no error run
is stored, whether or not profiles are on disk. A manifest counts only when
its folder holds production code, so a test fixture's or an example's does
not, and neither does a dev dependency or a `requirements-test.txt`. Manifests
read: `pyproject.toml` and `requirements*.txt`, `package.json`, `go.mod`,
Maven and Gradle builds, `.csproj`, `Cargo.toml`, `Gemfile`, `composer.json`
and CMake's `find_package(sentry)`. OpenTelemetry's API-only packages
(`opentelemetry-api`, `@opentelemetry/api`, `go.opentelemetry.io/otel`) do not
count, since a library declares them and they send nothing by themselves.

Both list the steps from the first one left, and the offer goes once an error
run is stored. An agent running this step from `evidence setup` asks you once
for the organization and project slugs and to save the token yourself with
`repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN` in your own
terminal. It never asks for the token in the chat and never makes one up, and
it checks that the SDK's release is set to the deployed commit.

#### Error files as the tracker wrote them

```bash
repowise evidence add event.json --workload "api" --runtime-root /srv/app        # one Sentry event
repowise evidence add traces.jsonl --runtime-root /app                            # the collector's file exporter, stored as otel:<service.name>
```

| Format | Written by | What a group carries |
|---|---|---|
| `sentry-event` | One Sentry event's JSON (the event page's JSON link, or `GET /api/0/organizations/{org}/issues/{id}/events/latest/`), an array of them, or JSON Lines; detected by `event_id` (or `eventID`) and a field every event has, or by the `exception.values` interface an SDK's own payload writes first | One group per event (an event id seen twice is read once; grouped by fingerprint at conversion); the type and `mechanism.handled` of the exception reported, `level`, `release`, `environment`, `transaction` and the request method |
| `sentry-issues` | What the `repowise-sentry` plugin writes: one project, environment and window, each issue with its window counts and one sample event; detected by its `"repowise_sentry_export": 1` marker | The issue as one group (`sentry:<host>/<org>/<project>:<id>`, the workload `sentry:<host>/<org>/<project>`), `count`, `users`, `first_seen`, `last_seen`, `status`, `level`, its `type` when the sample could not be fetched, and the sample event as above |
| `errors-export` | A plugin for any other error tracker: one tracker scope, environment and window, each issue with its window counts and one sample; detected by its `"repowise_errors_export": 1` marker. Spec below | The issue as one group (`<provider>:<instance>/<scope>:<id>`, the workload `<provider>:<instance>/<scope>`), `count`, `users`, `first_seen`, `last_seen`, `status`, `level`, `type`, `handled`, and the sample's frames (structured, or a printed stack read as `otlp-json` reads one), release, commit, method and route |
| `otlp-json` | OTLP/JSON traces (`resourceSpans`) or logs (`resourceLogs`), one request per line as the OpenTelemetry Collector's `file` exporter writes them, or one object; also Grafana Tempo's trace-by-id responses, one per line: `/api/traces/<id>` (`{"batches": [...]}`, base64 ids, enums by name) and `/api/v2/traces/<id>` (`{"trace": {"resourceSpans": [...]}, "status": ...}`; a body with no trace adds nothing, and a `PARTIAL` one is counted as `partial_trace`); ids read as hex whichever way they are written, so a span in both counts once | Each span event named `exception` and each log record with `exception.type` or `exception.stacktrace`, once even when the file holds it twice: the type and the frames of `exception.stacktrace`; the workload `otel:<service.name>`, `deployment.environment.name`, `service.version` and `vcs.ref.head.revision` |

Traces already stored in Grafana Tempo read the same way. Find the failing
traces with a TraceQL search, save each one's trace-by-id response on its own
line, and add the file:

```bash
curl -sG "$TEMPO_URL/api/search" --data-urlencode 'q={ status = error }' --data-urlencode 'limit=50' \
  | jq -r '.traces[].traceID' \
  | while read -r id; do curl -sf "$TEMPO_URL/api/traces/$id" && echo; done > traces.json
repowise evidence add traces.json --runtime-root /app
```

Both `/api/traces/<id>` and `/api/v2/traces/<id>` responses are read. A group's
count is the sampled events in the file, not every request that failed.

A reader only reads the file; the conversion (`evidence/error_convert.py`)
joins it, the same way for every format:

- **One run is one series.** A file holding errors of several workloads or
  environments is refused unless `--workload` or `--environment` names one of
  them; the others are counted (`other_workload`, `other_environment`). A file's
  one environment is the run's.
- **Groups.** A Sentry issue stays one group. Events with no provider group are
  grouped by their fingerprint (the exception type and the in-app frames' file
  and function, no line), computed before any join; an event with no in-app
  frame stays its own, or, with no event id (OpenTelemetry), is counted as
  `no_group` and not stored.
- **Frames** go through the profile resolver only (`frame_resolver`), under
  the runtime root: an absolute path under `--runtime-root` (default the
  checkout; an absolute path outside it is never re-read by its name), an
  in-app Python frame's relative `filename`, when it has no absolute path and
  the index holds that file, JVM classes and .NET types by name, Go files by the module path a
  `go.mod` declares, JavaScript through the checkout's build-matched source map
  (from the event's `raw_stacktrace` when Sentry symbolicated it). A frame the
  tracker marks not in-app is a library's and never joins. A frame with no
  in-app flag (OpenTelemetry) is a library's only at a runtime or
  installed-package location (a standard library root, `site-packages`,
  `node_modules`, the Go module cache, a JDK or .NET class); any other frame
  that does not join, such as a container path when `--runtime-root` is not
  given, stops the search for the raising function rather than being passed
  over. An in-app frame in an installed copy (`site-packages`) stops it too
  (`installed_copy`). Every error frame is read as the line that ran
  (`resolve_frames(..., executing=True)`), not where its function starts: a
  JavaScript frame joins the innermost function holding that line whose name
  agrees, a Go frame the one whose qualified name agrees, and a C# frame
  with a file (from the portable PDB) the one whose type and method its name
  gives, in Sentry's spelling (`async Task<int> Stock.CheckAsync(string sku)`)
  or the runtime's (`Shop.Stock.<CheckAsync>d__3.MoveNext`). A lambda, local
  function or state machine folds into the method it is written in, and
  top-level statements' `<Main>$` places nothing. A JVM frame whose class has
  no file of its name in its package directories is placed on the file of the
  name its frame gives there (a Kotlin `TaxRules` in `Rules.kt`).
- **Go stacks.** Frames above the runtime's `panic` frame ran the recovery
  that recorded the error and are passed over. With two panics on one stack,
  the first repository frame stops the search (`nested_panic`). A Go error
  carries no stack, so a stack with no `panic` frame is where the error was
  recorded (`span.RecordError`, `CaptureException`), and its innermost
  repository frame stops the search (`capture_site`). That includes sentry-go's
  recovered panics, whose runtime frames it drops, so the deferred function
  that recovered can read as the leaf. A `go.mod` changed since the sample's
  commit stops `-trimpath` frames from being placed.
- **Source maps** read from disk (a build's bundle and map, which git does not
  hold) are used only for a sample at the checkout's own commit.
- **Commit.** A sample joins only at a full commit SHA: OpenTelemetry's
  `vcs.ref.head.revision`, else a `release` or `service.version` that is one.
  `1.4.2`, an abbreviated SHA or `api@<sha>` read as unknown.
- **Route.** OpenTelemetry's `http.route` with its method (`http.request.method`,
  or `http.method` from conventions before 1.21), on the span or on the nearest
  span above it in the same trace and service anywhere in the file, never past
  the request's own server span. A Sentry transaction is a route only when it
  is a path template whose dynamic segments are all parameters (`/users/{id}`,
  `GET /users/:id`, `/users/<int:id>`) and a stored route has that template, or
  is exactly a stored route with no parameter, as stored; a view name, a URL,
  or a static path in another case is no route. An `errors-export` sample's
  `route` is held to the same rule.
- **Never read**: exception messages, URLs, query strings, users, request
  bodies, locals, breadcrumbs, log bodies.
- **Caps**: 100,000 events (or issues) and 256 raw frames per sample are
  read; then the caps above apply before the join. Every cut is counted in
  the run's `skipped` (`events_dropped`, `frames_dropped`, `groups_truncated`,
  `duplicate_event`).

#### Any other error tracker: the `errors-export` format

`errors-export` is the contract a plugin for an error tracker other than
Sentry or OpenTelemetry writes (Datadog Error Tracking, Rollbar, New Relic,
Honeybadger, Bugsnag, Application Insights, Google Cloud Error Reporting).
The plugin fetches the tracker's grouped errors for a window and maps fields
onto this document. It never resolves paths, parses stack text or joins
anything: paths stay as the runtime wrote them, a printed stack stays text,
and core reads and places both as it does for Sentry and OpenTelemetry. A
plugin's `EvidenceSource` returns it as
`SourceBatch(kind="error_event", data=<the JSON bytes>, format="errors-export")`;
the same file works offline with `repowise evidence add errors.json --runtime-root /srv/app`.

```json
{
  "repowise_errors_export": 1,
  "provider": "rollbar",
  "instance": "api.rollbar.com",
  "scope": "acme-api",
  "environment": "production",
  "window": {"start": "2026-12-05T00:00:00Z", "end": "2026-12-06T00:00:00Z"},
  "issues": [
    {
      "id": "4211", "type": "KeyError", "handled": false, "level": "error", "status": "active",
      "count": 812, "users": 97,
      "first_seen": "2026-12-05T01:00:00Z", "last_seen": "2026-12-05T11:00:00Z", "seen_scope": "window",
      "sample": {
        "event": "occ-9001", "at": "2026-12-05T11:00:00Z",
        "release": "2.4.0", "commit": "<full commit sha>",
        "method": "GET", "route": "/api/users/{id}", "platform": "python",
        "frames_order": "caller_first",
        "frames": [
          {"filename": "/srv/app/app/users.py", "function": "get_user", "lineno": 5},
          {"filename": "/srv/app/app/db.py", "function": "load", "lineno": 2}
        ]
      }
    }
  ]
}
```

| Field | Required | Meaning |
|---|---|---|
| `repowise_errors_export` | yes, the first key | The integer `1`. Another value is refused, not misread. Only a document that opens with it is read as this format |
| `provider` | yes | The tracker, lowercase letters, digits, `-` and `_` (`datadog`, `rollbar`, `newrelic`). Names the workload, the group key and the run's tool. `sentry`, `otel` and `opentelemetry` are refused: those trackers have their own formats |
| `instance` | yes | The tracker's host or account, one segment of letters, digits and `._~-` (a port allowed): `api.rollbar.com`, `datadoghq.eu`. Lowercased |
| `scope` | yes | The project, service or app the issues belong to, one or two `/`-separated segments of letters, digits and `._~-` |
| `environment` | no | The environment every issue was filtered to; the run's environment |
| `window.start`, `window.end` | yes | ISO 8601 with a UTC offset; the window the counts cover |
| `issues` | yes | A list, `[]` for a window with no errors (stored as an empty run) |
| `issues[].id` | yes | The tracker's group id, a string or integer of letters, digits and `._:~-`, up to 128. Unique in the file |
| `issues[].type` | yes | The exception class (`KeyError`, `java.lang.IllegalStateException`), one token with no space or `@` |
| `issues[].count` | yes | The group's events in the window, a whole number up to 2^53 |
| `issues[].users` | no | Users affected in the window; `null` when the tracker does not say |
| `issues[].handled`, `level`, `status` | no | As the tracker reports them |
| `issues[].first_seen`, `last_seen` | no | ISO 8601 with a UTC offset; when either is given, `seen_scope` says whether they are the `window`'s or the group's `lifetime` |
| `issues[].sample` | no | One event of the group: its stack, release and route. `null` when none was fetched |
| `sample.event`, `sample.at` | no | The event's id (letters, digits and `-`, up to 64; any other is not kept) and time |
| `sample.release`, `sample.commit` | no | The release as the SDK set it and an explicit commit; a frame joins only when one of them is a full commit SHA |
| `sample.method`, `sample.route` | no | The request's method and the route it matched, as a path (`/users/{id}`, `GET /users/:id`). A route holding anything but path characters and parameter brackets (a query, a space, an `@`) is not kept, and the rest are held to the Sentry transaction rule above: kept only when it is a parameter template a stored route has, or exactly a stored parameterless route |
| `sample.platform` | with `stacktrace` | The runtime: `python`, `node`, `javascript`, `java`, `csharp`, `go`, ... |
| `sample.frames` | one of these two | Structured frames in Sentry's frame shape: `filename`, `abs_path`, `module`, `function`, `lineno`, `colno`, `in_app`, and `chain` (0 for the exception reported, 1 its cause, ...; default 0, below 64). A frame's own `platform` overrides the sample's |
| `sample.frames_order` | with `frames` | `leaf_first` or `caller_first`: which end of the list raised. No default, so a reversed stack is never read |
| `sample.stacktrace` | one of these two | The stack as the runtime printed it (a Python traceback, a JVM or .NET trace with `Caused by:`, a Node or Go trace), read by `stack_trace.parse_frames` as an OpenTelemetry `exception.stacktrace` is |

- **Refused, with what to fix**: a missing or malformed required field, an
  issue id repeated, `frames` with no `frames_order` (or an unknown one), a
  `stacktrace` with no `platform`, a sample with both `frames` and `stacktrace`. A file is stored
  whole or not at all.
- **Ignored**: every other field, so a newer plugin's field never breaks an
  older repowise. A window with no issue still stores an empty run under the
  document's workload and environment. Messages, user ids and emails, request data, URLs, tags and
  locals are never read, even when the file holds them.
- **Placement** is the rule above for every reader: frames through
  `frame_resolver` under `--runtime-root` (the plugin's `runtime_root`
  setting), a provider's `in_app: false` is a library, a frame with no flag is
  judged by where it is, and a sample with no full commit SHA joins no frame.

#### Route latency from a Prometheus scrape

A Spring Boot service with Actuator and Micrometer's Prometheus registry
already times every request by the route template Spring matched. One scrape
is the file:

```bash
curl -s http://localhost:8080/actuator/prometheus > routes.prom
repowise evidence add routes.prom --workload "prod api" --commit <deployed sha>
```

| Format | Written by | What a route carries |
|---|---|---|
| `micrometer-prometheus` | A Prometheus text scrape holding Micrometer's `http_server_requests_seconds` (`/actuator/prometheus`), or OpenTelemetry's `http_server_request_duration_seconds` (or without the unit suffix) or, before semantic conventions 1.21, `http_server_duration` (milliseconds; `_milliseconds` or `_ms` suffixed), the dotted names Prometheus 3 keeps included; detected by its opening `# HELP` or `# TYPE` line. The first of the three the scrape holds is read | The method and route labels (`method` and `uri`; `http_request_method` and `http_route`; `http_method` and `http_route`); `count` and `total_ms` from the `_count` and `_sum` series of every status (a series missing either, or with no request, is not read), `errors` the 5xx ones; `p50_ms` and `p95_ms` from the cumulative `_bucket` series when a route's buckets are complete |

- A `uri` Spring writes for a request no handler matched (`NOT_FOUND`,
  `REDIRECTION`, `UNKNOWN`, `root`) is skipped as `unmatched_request`, and a
  `**` pattern as `static_resource_pattern`: Spring's static resource handler
  serves `/**` as often as a controller does.
- The counters run since the service started, so the window is unknown and a
  scrape covers everything the process served: scrape right after the load,
  or from a fresh process. p50 and p95 are interpolated inside the bucket
  that holds the rank, as Prometheus' `histogram_quantile`; client-side
  percentile gauges are not read.
- OpenTelemetry names a route only in `http_route`; a series without it (a
  request no route matched) is skipped as `no_route`, and `http_target` and
  `url_*` are never read. A route that reads as a URL is refused as
  `not_a_route_template`.
- A scrape whose series name more than one service (`job` or
  `service_name`, under any of the three timers) is refused, since their
  routes would add up into one. A `_count` and a `_sum` pair only under one
  metric name, and a route whose series do not share one set of bucket bounds
  gets no p50 or p95.
- A Spring route's template carries the controller's class-level
  `@RequestMapping` prefix, as the stored route does, so a row joins the
  annotated method.

#### Statement statistics from `pg_stat_statements`

A Postgres database's statement statistics are one SELECT away, run by whoever
may read the database, with no connector:

```bash
psql "$DATABASE_URL" --csv -c "select now() as captured_at, queryid, query, calls,
  total_exec_time, mean_exec_time, rows, stats_since from pg_stat_statements" > statements.csv
repowise evidence add statements.csv --workload "prod db" --commit <deployed sha>
```

Pass `--commit` with the full SHA deployed while the counters ran: the export
names no commit, so without it the run is stored with "deployed commit unknown"
and its rows never rank against code changed since.

| Format | Written by | What a statement carries |
|---|---|---|
| `pg-stat-statements` | `psql --csv` over `pg_stat_statements` (any column order, extra columns ignored, `select *` works) | `calls` and `total_exec_time` (`total_time` before PostgreSQL 13), plus `queryid` or `query`; `mean_exec_time` (`mean_time`), `rows`, `stats_since` (PostgreSQL 17) and `captured_at` when present |

- The statement's id is `queryid` as 16 hex digits, or a digest of the text
  when the export leaves `queryid` out. Rows of one statement for several
  users or databases add up to one entry; their mean is the summed time over
  the summed calls, and `rows` is unknown when any of them has no readable
  count. Planning time is not read.
- The window starts at the earliest `stats_since` and ends at `captured_at`;
  without them it is unknown, as the counters run since their last reset.
- The text is stored up to 4 KB (4,096 characters, enough to read a
  subquery-eager load's subquery past an ORM's long column list; longer text
  is cut, the statement id stays whole) with comments dropped and every
  quoted string (a backslash escapes only in `E'...'`) and number outside a `$n` parameter replaced by `?`, so no
  value reaches the index, whatever wrote the file.

The counters run since their last reset, so one export covers that whole
span. To store a window at a time instead, install the
[`repowise-postgres`](../../plugins/repowise-postgres/) plugin and give it a
read-only role's URL:

```bash
repowise plugins add postgres
repowise config set-secret REPOWISE_PLUGIN_POSTGRES_URL   # paste the URL when asked
repowise sources sync --source postgres
```

It runs the same read in a read-only transaction and masks the text the same
way. The first sync stores the counters since their reset as a baseline and
says so; each later sync (by hand, from cron, or at the end of `repowise
update`) stores what ran since the one before, at least
`plugins.postgres.min_window_hours` (12) apart, as a run whose `window` is
those two reads. Its README has the role to create and every setting.

## The `repowise-evidence-v1` document

Any tool can write this shape directly; converted formats become it before
they are joined.

```json
{ "format": "repowise-evidence-v1", "kind": "profile",
  "commit_sha": "<40 or 64 hex>", "dirty": false,
  "tool": { "name": "pyinstrument", "version": "4.6.2" },
  "value_kind": "wall", "unit": "samples", "total": 5300, "explained": 580,
  "skipped": { "outside_repo": 812 },
  "symbols": [ { "path": "src/app/cli.py", "function": "build", "line": 40,
                 "self": 12, "total": 410 } ] }
```

| Field | Required | Meaning |
|---|---|---|
| `format` | yes | `repowise-evidence-v1` |
| `kind` | yes | `profile`, `benchmark`, `test_timing`, `query_count`, `route_latency`, `statement_stats` or `error_event` |
| entry list | yes | `symbols`, `benchmarks`, `tests`, `queries`, `routes`, `statements` or `errors`, by kind |
| `value_kind` | profile | `cpu` or `wall` |
| `unit` | profile | One word naming what every value counts: `samples`, `ns`, `ms`, `s` |
| `total`, `explained` | no | The whole run's value, and the part with a production frame anywhere on the stack |
| `repo_self`, `waits`, `libraries` | no | Where the run's value went: production repo code itself, blocked waiting, in libraries: dependencies and the standard library (see below) |
| `commit_sha` | no | The full commit measured, from `git rev-parse HEAD` at measurement; for a production window, the newest commit deployed in it |
| `base_commit_sha` | no | The oldest commit deployed in a production window |
| `window` | no | `{"start", "end"}`, ISO 8601 times with their offset: what a production run's counters cover |
| `dirty` | no | Uncommitted changes at measurement |
| `tool` | no | `name` and `version`, one word each |
| `skipped` | no | Entries the writer dropped, by reason (lowercase words; anything else counts as `other`) |

| Kind | Entry fields |
|---|---|
| `profile` | location (`function` `<module>` with no `line` is the file's import time; `<template>` with `line` is a template line, joined only from a converted profile); `self` (what the function costs, waits excluded) and `total` (inclusive) in `unit` (one required); `self_samples`, `total_samples`; `calls` from deterministic tracers only; optional `inside` (up to 3 of `{name, kind, share}`, each with an optional `leaf` of the same shape; a `<module>` entry's `library` item may carry `called: false`) and `drivers` (up to 3 of `{function, share}`, plus `path` and `line` for a repo caller), shares of `total` |
| `benchmark` | `name` (one per run, parameters included); optional location; `unit`, `lower_is_better`, `median`, `mean`, `min`, `max`, `stddev`, `rounds`, `iterations`, `allocs_per_op`, `bytes_per_op` (one value required) |
| `test_timing` | `id` (`path::qualname`); optional location; `duration_s` and `outcome` (`passed`, `failed`, `skipped`, `error`; one required); optional `classname` (a dotted name, placed on its file at ingest, when there is no `path`) and `first_in_class` |
| `query_count` | `scope` (`{"kind": "test" or "request", "id"}`, optional `items`: how many items the test or request ran over); `site` location, or no `site` and the statement's `query` text, which joins to the one function the statement sites name (else the entry is skipped as `ambiguous_statement` or `no_statement_site`, or as `sites_not_read` when the index has not read the sites); `statement_fp` (a lowercase hex digest of the normalized statement, 8 to 32 characters); `count`; optional `identical_max`, `total_ms` |
| `route_latency` | `method` (one word, stored upper case); `route` (the template the framework routes by, starting with `/`; one with a query string, a fragment or a segment that reads as a value (a number, an `@` handle, a long hex id or UUID) is skipped as `not_a_route_template`, so name such a segment `:id`); `count`; optional `p50_ms`, `p95_ms`, `total_ms`, `errors` |
| `statement_stats` | `statement_fp` (a hex id or digest, 8 to 32 characters); `calls`; optional `query` (stored short and with every value masked, as above), `total_ms`, `mean_ms`, `rows` |
| `error_event` | `type` (the exception type); `count` (events in the window); optional `group` (the provider's group id scoped by instance and project, `sentry:<host>/<org>/<project>:<id>`), `fingerprint` (64 hex), `users`, `handled`, `level` (`fatal`, `error`, `warning`, `info`, `debug`), `status`, `first_seen` and `last_seen` (ISO 8601), `seen_scope` (`window`, `lifetime` or `events`: what the counts and times cover); `sample`: `event` (its id), `commit_sha` (the full commit it ran; anything else reads as unknown), `method` and `route` (a template, as for `route_latency`, kept only together), `frames` (see below). No message, user, request, URL or local is read |

- A **location** is `path` (repo-relative, forward slashes), `function` (the
  qualified name, or the symbol's id after its file as a test runner names it,
  `TestCache::test_get`) and `line` (where the function starts). `"exact": true`
  says `function` is the symbol's own name, so a bare name never links to a
  method that shares it.
- An **error frame** is `{path, function, line, start_line, in_app, chain,
  depth}`: `line` the line that ran, `start_line` where its function starts
  (it narrows an ambiguous name), `chain` 0 for the exception reported and 1, 2
  for its causes, `depth` its place in the original stack. Frames are listed
  chain 0 first, innermost first. At most 30 are read, repository frames
  before library ones. A frame with no `path` carries a `reason` (`library`,
  `outside_repo`, or the frame resolver's reason a converter could not place
  it; any other word reads `unplaced`) and says `in_app`. `in_app` left out
  reads true whenever a path is given, valid or not. A frame that is not an
  object, or a `chain` that is not a count, never lets the search for the
  raising function pass it (`bad_frame`, or the entry is skipped as
  `bad_frames`). `type` and `group` are one token with no whitespace or `@`
  (`bad_type`, `bad_group`), so a message cannot stand in for either.
- An **error group** is keyed by `group`, else `fp:<fingerprint>` (sha256 of
  the type and the in-app frames' `path`, `function` and `chain`, never lines;
  `ERROR_FINGERPRINT_VERSION`), else, with no in-app frame, `event:<id>` of its
  sample, so it is never merged with another.
- **Units.** A test timing is in seconds (`wall`) and a query count in
  statements, route and statement times in milliseconds (`wall`), whatever the
  document says. Benchmarks carry a `unit` per entry.
- **Values** are finite and non-negative. A missing value is unknown, never
  zero.
- **Refused whole:** not a JSON object, another `format`, an unknown `kind`, a
  missing entry list, a malformed `commit_sha`, a profile with no `value_kind`
  or `unit`. The error says what to fix.
- **Skipped and counted:** a bad entry (an absolute path or one outside the
  repository, no value, statement text instead of a digest, a repeat). An
  optional location that breaks the path rules is dropped and the entry kept.
- Fields the format does not name are never read.

## How entries join to code

A profile or query-count entry ends as a row for exactly one indexed function,
or as a count under a reason. Nothing is matched by path suffix.

**v1 entries** name their function. The join is an exact lookup: the qualified
name or the id after the file first, a bare name only when the file declares
nothing else under it (never with `"exact": true`), the start line to settle
two candidates, so overloads that share one name (a JVM profile names every
overload `JsonWriter.value`) each keep their row. Skip reasons: `unknown_file`, `unknown_symbol`,
`ambiguous_symbol`, `generated`, `compiler_made`, `vendored`, `dirty_file` (the file differs
from the commit measured, checked when that commit is HEAD) and `duplicate`. A
benchmark or test keeps its row without its function and is counted under
`unlinked` instead; a test whose dotted name leads to no single indexed file
is counted there as `unplaced`.

A profile or query-count run where more than half the entries did not map is
refused unless `--allow-partial`; stored that way it is flagged
`mapping_partial`.

**Profile frames** go through one resolver:

### Runtime root required

A frame joins only when its path sits under the
runtime root: the directory the code ran from, as the runtime saw it
(`--runtime-root`, default the checkout root, `--checkout-root`, default the
repository). Its source is always read from the checkout. A profile can load
the package from another checkout, so a path that only ends like a repo file
never joins. JVM and .NET frames name a class, not a file, and are placed by
class name under any root.

### Two signals

The line must fall in an indexed function, and a second
signal from the frame must agree: the qualified name for Python, the start
line for Go, the start line and column for JavaScript, the name in any case
for Object Pascal, the demangled name and class for C and C++.

### Uncommitted edits

When `--commit` is HEAD and a file differs from it,
the file is parsed as it is on disk and at HEAD, and a frame joins only a
function whose source reads the same in both, wherever its lines moved. A
frame in an edited, new or twice-declared function counts as `edited`; the
file's module body, a JavaScript frame (joined by position alone) and a file
that cannot be parsed count as `dirty`. The command says to commit, run
`repowise update` and add the profile again.

### Another commit than the indexed one

When `--commit` is not the indexed
commit, every file whose text differs between the two (the profiled commit
read from git, or the files on disk when it is HEAD and the tree is not
`--clean`) is parsed as the
profiled code had it and at the indexed commit, and a frame joins only a
function whose body reads the same at both: the same lines, or the same
normalized body (comments and layout aside). The frame's line is read in the
profiled code, so a function that moved still joins. Anything else in such
a file counts as `changed_since_profile`. Files that read the same at both
commits join as usual, their source lines read at the profiled commit. A
profile whose commit git cannot read in the checkout, or one with no commit
against an index that has one, joins without this check and the add result carries
the warning `profile_commit_unchecked`; the result says `commit_checked`
(true or false) whenever the commits differ. A source map placed from a
file git does not hold at the profiled commit (a bundle rebuilt since)
leaves the run unchecked too. A v1 profile's entries in a file that differs
count as `changed_since_profile` whole. Other kinds (benchmarks, tests,
statements) are not checked this way.

### Skip reasons, counted

`outside_root` (stored as `outside_repo`),
`unsupported_language`, `bad_line`, `dirty`, `edited`, `changed_since_profile`,
`generated`, `compiler_made`, `vendored`,
`not_indexed`, `no_span`, `ambiguous`, `no_second_signal`, `no_source`,
`second_signal_mismatch`, `inlined_line` (a Kotlin frame whose line lies past
its file's end and whose method no name singles out), `nested_def` (below),
`unmapped_template` (below).

### Closures that run outside their function

A closure, lambda or nested
function the index has no symbol for is charged to the function whose span
holds it. When it runs while that function is not running (a callback a
library calls later, a decorator's wrapper, a returned handler, an async
continuation, a goroutine, work handed to a thread pool), the function's
own frame is nowhere on its stacks, so its time is not that
function's work. In JavaScript, Python and Go (where only nested functions
fold), each `inside` item then carries `closure`: the share of the
function's time that reached it from such a closure, with the closure's
start `line` (JavaScript, Go) and its own `name` when one closure holds it
and they are known, or `several` when more than one does. When those shares
hold more than half of the function's time, surfaces name the row after
the closure (`src/vanilla.ts setState, a closure defined in createStoreImpl
(line 66)`, or `closures defined in createStoreImpl`; `label` and `closure`
in JSON, `label` in MCP) and add the line `closure: 99% of its time runs in
the closure while the function that defines it is not running ...`. A
closure that runs while its function is still
on the stack (`items.map(x => ...)`) stays that function's own time.

### Template lines are rows

A Python profiler names a compiled Jinja
template's code by the template's file and the compiled function's name
(`root`, `block_content`, `macro`), at a line of the Python Jinja generated.
In a run that holds Jinja's own frames, such a frame under the checkout
root joins the template line it ran: the template is read from the
checkout (or the profiled commit), compiled here, and the line mapped back
through Jinja's own `debug_info`. Two checks: the compiled function holding
the line must be the frame's, and the template line must be written in it.
The run's Jinja frames say whether the app rendered with the sync or the
async API (they compile to different lines); a run that shows neither or
both joins only where the two agree. `trim_blocks` and `lstrip_blocks`
move compiled lines too, so `evidence add` reads how the repo's own Python
sets them: an `Environment(...)` built in a file the run ran, Flask's (and
Quart's) `jinja_options` and `app.jinja_env.trim_blocks = ...` when the run
shows Flask rendering, a `Jinja2Templates(...)` when it shows Starlette.
The template then compiles with exactly those settings. An option the code
does not spell as a literal (a `**` splat, a config value), a setting that
may not hold (under an `if` or `try`, in a function that does not build the
app, in a test fixture, in a repo with two Flask apps), one the reader
cannot tie to an environment, and a run that shows none of those renderers
keep the line mapping the same under every setting it may have. Every
environment production code builds counts for such a run too, since a
frame in one file does not say which environment rendered. Anything else counts as `unmapped_template`: a
template that does not compile here, a function that disagrees, a line
whose mapping moves with settings the code does not say (often one next to
a block tag). A template has no indexed symbols, so it is ranked
as the row `<path>::<template>:<line>`, shown as "template line 27": its self
time is what that line costs and counts as repo code (a `department.incidents | length` that
lazy-loads every incident holds the load), and its `drivers` skip the
templates around it (a base layout, an include) to the code that rendered
it, which surfaces then list as its caller (`driven by: views.py::list_officer
100%`). A repo function a template line calls is driven by that line
(`list.html:303`); two or more lines of one template that call it are one
driver at their summed share (`list.html:30,41,57`, at its heaviest line), so
the template is not cut from the 3 drivers by a lighter function. A line
whose time is mostly in Jinja's attribute access
(`Environment.getattr`) reads through to the relationship it loads when a
production statement window holds that relationship's lazy loads and the
line, as it was at the run's commit, reads one attribute, `receiver.attr`
(outside a comment), with `attr` the relationship's attribute and `receiver` its owner
class in snake case (`department` for `Department`): its verdict names the
load (`investigate: 100% of its time is in Environment.getattr reading
`department.incidents`: the lazy load of relationship `Department.incidents`
(199 loads, 7% of `production database` statement time; 36% with the
subquery-eager loads of `Incident.officers`, `Incident.links`,
`Incident.license_plates` they set off)`) and `via` the relationship. A
subquery-eager load counts toward the lazy load that set it off when its
subquery is that load's own text (`FROM incidents WHERE $1 =
incidents.department_id`, the parameter first, as only SQLAlchemy's lazy
loader writes it), exactly one relationship's lazy load is that text, and
both sit in one window. Ceiling: a parent that is a many-to-many's lazy
load, or a subquery with an `ORDER BY`, is not read. Each function the run measured rendering the line must render
that template itself, passing `receiver=` a name every assignment in it sets
from a query on the owner (`Department.query...`, `session.get(Department,
...)`), and the template must not rebind the name (`{% for %}`, `{% set %}`,
`{% with %}`, a macro argument, an import). Only a relationship that loads
on access counts (`lazy="select"`, no `subqueryload` option in production
code that names it or may name any), in one statement window. The statement
rows sit under a route only when its handler serves no route the question
does not write, in one route window beside one statement window.
A line whose time is mostly a call Jinja runs (`Context.call`,
`SandboxedEnvironment.call`) with a database leaf gets a next step
(`count_per_item`) when the line, as it was at the run's commit, holds
exactly one count of a `{% for %}` loop item's relationship,
`item.attr.all()|length` (it loads every row to count them) or
`item.attr.count()`, outside any `if` in its expression, with no other call
on the line but URL building or translation (`url_for`, `_`, `gettext`),
and no `{% set %}`, `{% with %}`, macro or import in the template binding
the item's name: "N+1: count every item's attr in one grouped query for
the page". No statement window is needed (a SQLite app has none).
Ceiling: a line of an included template, or a receiver a helper builds, is
not read through. A template entry joins only through a profile's frames: a
hand-written v1 document's `<template>` entry is `unknown_file`. Ceiling: the
template is compiled with the Jinja installed here and its built-in
extensions; another Jinja version that lays out compiled code differently,
custom delimiters, an app filter Jinja folds into a constant, or a form
feed or Unicode line separator in the template map to another line inside
the same function (the function check catches a shift across functions);
so does an environment an installed plugin or extension builds or changes,
which the repo's code does not show, in a run that also renders through one
it does. Django templates do not
compile to Python, so their frames are Django's own and stay
`outside_root`.

### Nested code

Lambdas, generator expressions and nested functions with no
symbol of their own are charged to the enclosing function when the frame's
qualified name shows it, and a Pascal nested routine when the enclosing
function's source declares it above the sampled line. A Python frame that
carries only its own name (pyinstrument's Speedscope output writes `_do`, not
`load.<locals>._do`) gets no row: it counts as `nested_def` when its line lies
in an indexed function's body and that body holds a `def` of that name at or
above the line (or below it, when the line is one of the def's decorators),
or when it is a bare `<lambda>` or comprehension there. Its time stays
unattributed, but a function it calls is driven by the function it is
written in, when that function is above it on the stack (`drivers`).

### Import time is a row

Import-time code (Python `<module>`, Go package
`init`, a Pascal program, `initialization` or `finalization` block) resolves
to its file. A Python module body is ranked with the functions as the row `<path>::<module>` (no lines), shown as "import time":
like a function, its self time is its own import (its top-level code, the
libraries and standard-library modules it loads, and the machinery finding
them) and its `total` is the whole import, the repo modules it imports in
turn included. Each of those repo modules is a row of its own, so a module
that only imports others never leads on their cost: deferring it saves only
the modules nothing else in the run needs, which a profile cannot tell.
`inside` names a library or standard-library module by package (`sqlalchemy`,
`json`) and a repo module it imports by path (kind `import`). A module a
function imports is driven by that function; a library a function imports
stays that function's cost. So does a repo module a production function
imports, through every repo module that import runs in turn: when the stack
shows the function, then only import machinery and repo module bodies down
to the time, that time is the function's self time, and its `inside` names
the repo module it imports by path (kind `import`). A lazy loader that pulls
in half the program ranks with what it cost, read as an import with no step
(the cost may only move). The module rows keep their
inclusive time. When anything else sits on that path (a library's plugin
loader, a test function, a module's top level with no function above it),
the profile does not show which function asked for the import, and the
module rows keep the time. An installed library's item
(`site-packages`; never the standard library) of an imported module (not
the entry script) carries `called: false` when no sample of the run entered
that package from code: the run paid to load it and never ran it. The row's
next step says to import that library inside the functions that call it,
only when it is the row's heaviest item, holds at least a quarter of the
import, every production call site the index proved is in a function or
method body, and every production file importing it at its top level holds
one of those functions. A package called at import time (a module-level
logger, a decorator, a class body, a default value), read by an importer
outside its functions (`Client = dep.Client`, `__all__`, a bare
decorator), reached from import-time code through a repo function
(`setup()` at the top level), imported by a file that never calls it, or
with no proven call site stays silent. So does one whose calling function
ran in the same run (a C extension's call has no frame of the package's),
or whose run was cut by the row cap, a standard-library module whatever the
document says, and every other import row. A call too short to take a sample reads as
never run. Fix first lists an import row only when it has that step. Go
package `init`, the CommonJS wrapper and Pascal blocks have no row; their self time is reported under
`self_unattributed` as `module_body`, never dropped. An import row measured
at another commit than the indexed one reads stale, as a module's top level
has no stored body to compare.

### Self is the cost

A function's self time is the stacks where it is the
innermost repo frame somebody here maintains. Built-ins, the standard
library and dependencies below it (outside the checkout, or vendored and
generated files inside it) count as its own, so I/O, a C extension or a
library call stays with the code that made it. An installed Python
environment inside the checkout (the app's `.venv` or `venv`, a tox or nox
environment, `site-packages`) is outside the repo's code like one anywhere
else, so its frames count as libraries and never as repo frame time skipped. A **wait** does not: a stack
blocked below it in an event loop's select or turn, a thread or process join,
a queue get, a future's result, a subprocess wait or a sleep charges it
nothing. Functions are ranked by self time.

### Idle threads

A Python stack with no repo frame whose innermost frame parks a
thread waiting for work is idle, not a wait: a prefork server's master
(gunicorn's arbiter asleep), a thread pool's workers waiting on their queue,
a thread blocked in a lock, queue or sleep with no repo frame on it. A .NET
stack from `dotnet-trace` with no repo frame, blocked in native code under a
wait (a thread-pool worker on its semaphore, the socket engine's poll, a
timer or logging thread on its monitor, a file watcher's read, the finalizer
between finalizations) is idle too, unless it waits on a contended lock or a
frame of the checkout's own assemblies is on it: an ASP.NET Core request
awaits its I/O without holding a thread. An idle stack is left out of the
run's total, so it dilutes no function's share, and counts in none of its
buckets (repo code, waits, libraries); `evidence add` names it as a share of
all the time recorded (`idle threads left out: 49% of the time recorded`). A
stack that waits on another process or for a result in flight (a future's
result, a join, a blocking wait on a .NET task, pytest-xdist's controller
waiting on its workers) stays a wait, and so does an event loop's select,
where a coroutine may be awaiting its query with no repo frame on the stack.
Except when the run sampled that work: in a py-spy profile (every thread of
a process) a wait on another thread's result (a future's result, a join,
`Thread.start`), and in a profile of several processes (py-spy
`--subprocesses`, or several files) a wait on a Python worker process
(multiprocessing's pools, queues and pipes, a process pool, pytest-xdist),
counts in no bucket, since the other thread's or process's stacks hold the
same time as work. A wait on a `subprocess` (any program, which py-spy does
not sample), I/O, a lock, a thread's `queue.Queue` or a sleep stays a wait. Such a file also
gets no warning about processes it did not profile.
Counted in the run, the idle gunicorn master of a Dify profile would read as
49% libraries, and Open WebUI's idle pool threads as 52% waits. A thread's
own loop parked the same way is idle too: a stack whose one repo frame is
the function a thread or gevent greenlet start runs (`Thread.run`,
`_bootstrap_inner`, `Greenlet.run` directly above it), waiting for work
below it through wait frames only (a queue `get`, an event or condition
wait; never a `put`), or the leaf on a line of that function calling
`time.sleep(` (below). Such a stack adds to no row and is left out of the
run's total like any idle thread. Work the loop runs has a frame below it
and counts as usual. On a Jellyfin load window (dotnet-trace, 23 threads)
idle threads were 75% of the time recorded: with them in the total
`UserManager::GetUserById` would read as 5% of the run, and left out it
reads 19%, its share of the request threads' time.

### A C sleep under a repo frame (py-spy)

Py-spy without native frames shows no
frame for a C call, so a thread asleep in `time.sleep` called from a repo
function shows that function as the stack's leaf, on the line of the call. In
a py-spy profile, a repo frame that ends a stack on a line calling
`time.sleep(` (or a `sleep(` imported bare; never an awaited one) is a wait,
named `time.sleep` in its `inside`, not the function's own time. calibre-web's
`WorkerThread::run` poll loop (`queue.get(timeout=1)` then `time.sleep(1)`)
would rank as a 10% self row with the sleep as its own time; it counts as an
idle thread. Other C calls
that block (a socket read) stay with the function, as any I/O does.

### An installed copy of the repo's own package

When a quarter or more of a
run that spent under 10% in the checkout's code ran two or more of this
repository's production modules (by `code_origin`: never a vendored copy or
an example) from `site-packages` (a non-editable install), `evidence add`
says so
and how to fix it: install the package editable, or run it from the
checkout.

**Inclusive** time (every stack a function is on, once per stack even when
it recurses) is kept as context. It never ranks: an entry function or a
dispatcher is on every stack and costs nothing itself.

A stack whose innermost repo frame was skipped charges no function; its self
time is reported under `self_unattributed` by that skip reason.

### Inside and drivers

Each function keeps up to three callees by share of
its inclusive time (`inside`), read like `go tool pprof -peek`: the frame
directly below its innermost occurrence on each stack, with a `kind`: `own`
(its own code), `repo`, `wait` (the frames down to the next repo frame
block, an event loop or a subprocess wait included), `import`, `native` (a
built-in, the Go runtime, assembly) or `library` (the standard library or a
dependency). A callee also names its heaviest `leaf`, the frame its stacks
end in, when that is not the callee itself (`existsSync` under a template
render, `runtime.cgocall` under an ORM call). A stack that runs a deep copy
below the callee (`deepClone`, `cloneDeep`, `cloneDeepWith`,
`structuredClone`, Python's `copy.deepcopy`) ends, for its leaf, in the
outermost copy, since its last frame is only the copy's own recursion
(arktype's `_clone`). It also keeps up to three
callers (`drivers`): the nearest repo frame above its outermost occurrence,
through any library in between, else the frame directly above. A
`nested_def` frame drives as the function it is written in when that
function's own frame is above it on the stack (a decorator's wrapper, or a
closure the function returned, runs after it returned and keeps its own
name). The `functions` route returns both;
a run stored before they were recorded has none: add the profile again. A
run stored before `nested_def` keeps the nested frame's name as the driver
until the profile is added again.

### Next step

For an entry point, load test or production run, the
`functions` route also gives each function a `next_step`: what its time is
(`why`), what to do (`next`) and how to check a change for that workload
(`verify`), read from the callee family holding at least half of its time and
that callee's leaf (a stat per entry in a directory walk, a file type check
then a stat per path, templates read and compiled per render, an ETag hash
per response, an ORM read the run shows repeating, and so on). It is null when the profile
does not say: no dominant callee, its own code, a wait, the framework spine,
a module import inside the function (moving it saves time only when nothing
later in the run loads the same modules, which a profile cannot show), a
response write (a bare `end` or `write`
counts only when its time ends in a socket write, since file and archive
writers share the names), a template engine statting template files on
disk at each render (an include's path or a cached template's freshness), a database write per request,
`runtime.cgocall` time with no database call above it, or a database read
that nothing shows repeating. A profile has no call counts, so a page query a
request runs once and a read it runs per row look the same: a read gets a step
only from a loop or lazy load below, or a middleware driver (it runs on every
request: cache the row by key, or carry what the handlers need in the session
or token). A database step says "N+1" only when a static
`io_in_loop` finding in production code loops over the function, its main
driver, or a function past its drivers that drove at least half its time in
the same run (two thin wrappers, each driving half, called from one per-item
function), and the loop's function has a row in every run the rows come from (a
loop that never ran in the window repeats nothing there, and one run never
vouches for another), or, in Django, when a `lazy_load_in_loop` finding types a loop of the
function itself over model rows and the measured database time matches its
access kind (a forward foreign key read for `select_related`, a related
manager frame for `prefetch_related`): the step then names
that eager load; a lone foreign key read with no such loop stays silent. So
does one grouped or `IN` read that no loop repeats: the run sampled its
GROUP BY or `IN` builder, or, in Go, the function's source at the indexed
commit (read from the checkout's git, so later edits never shift its lines)
builds it (a `GROUP BY <column>` or `<column> IN ?` string passed to the
function's one query or builder call). A JVM regular expression
step whose time is mostly `Pattern.matcher` (a Matcher built per call) says
to keep one Matcher with its input, never a shared static, and move it with
`region`; every other regex row keeps the matching step. A
static finding on the function itself becomes the `why` when its boundary
agrees with the callee. In Python, a value built as a `setdefault`
default (`d.setdefault(key, Tracker())` builds one on every call, even when
the key is there) gets "build it only when the key is missing" when that
build holds at least half of the function's time, or, on the constructor's
own row, when the function building it drives at least half of its time; the
index reads that shape per function, so an index built before it read the
shape learns it on its next update. In Python, a cache lookup that asks the cache server on
every call (a Flask-Caching `memoize` or `cached` wrapper, or a Redis or
memcached backend's `get`, whose heaviest leaf is a socket read or write)
gets "read each value once per request and reuse it" (`cache_round_trip`)
when it holds at least half of the function's time and the run measured at
least two callers each driving at least 10% of it (its why says "two or
more callers each drive 10% or more of it", with no count: `driven by` lists only
the callers the call graph also holds); with one caller it stays silent,
since that caller may read it once per request already. A library
call whose leaf is one of those deep copies, holding at least half of the
call's time and a quarter of the function's, gets "it spends most of its time
deep-copying its input: find the option or default that makes it copy"
(`library_copy`); a copy that calls back into other code (a customizer,
`__deepcopy__`) keeps that code as the leaf. On Prisma 8's
contract load, arktype's `deepClone` held 53% of `validateSqlContractStructure`
because one schema default queued a transform. A template
line's step is described under template lines above.

### Where the time went

Each stack counts once: `waits` (blocked as above),
`libraries` (a library frame runs below the innermost repo frame, or on a
stack with no repo frame: a dependency, including Go's module cache, or the
standard library: GOROOT, CPython's `Lib`, the JDK (by name in a stack with
no files), Node's `node:` modules;
the frames `inside` calls `library`; in a pprof profile, an address in a
shared library that has no symbols, such as `libz.so` or libc's `malloc`,
is that library's), `repo_self` (neither, and that frame is
a production function by `code_origin`: time in production repo code itself,
the built-ins and runtime it called included; an import a production
function's call started counts here too, the libraries it loads included,
since that import is the function's own time on its row and moving it is a
change to repo code), or none of them (test or
tooling code, module bodies no function's import owns, unjoined frames, stacks with no repo frame that
run only the runtime). A library such a Python module body imports itself
(the import machinery right below it) is in none of them either, not
`libraries`: that time loads the library, so calling it less moves none of
it. The same holds for a class body (it runs while its module is imported)
and for a library package's module `__getattr__` in its `__init__.py` that
imports on first use (`lib.x` loading `lib.x`): reached from a module or
class body, the library it loads is import time; reached from a production
function's call, it is that function's `repo_self`, like a library the
function imports itself. A library the module body calls (`re.compile` at
its top level) stays in `libraries`. On aws-cli v2, `aws --version` reads
"libraries 13%" and names start-up and imports; with the top-level imports
of `urllib3`, `awscrt` and `docutils` counted as `libraries` it would read
"libraries 76%" with a note to call them less.
`add` prints the three shares beside the skip rate, the share of repo frame
time that did not join, broken down by reason. Library time on stacks with
no repo frame at all (work a library resumes after an `await`, its own
callbacks) is on no row, so `add` names the package holding at least 10% of
the run that way (a stack that loads code, import machinery or a module body,
is import time and names none), up to three, by the outermost frame that names an installed
package (`node_modules`, pnpm's store included, `site-packages`, the Java
package of a JVM frame that names its source file, outside the JDK; a pathless
JVM frame may be this checkout's own unplaced class, so it names none): `prettier 46% of the run, with no
repo function on its stacks` (`unowned_libraries` in the JSON payload's
`conversion`, only when one does). Vendored and generated files under the
checkout (a `node_modules` beside the code) are no repo frames: the skip rate
is read over the rest, and they are named apart as left out and charged to
their callers. `explained` (a production
frame anywhere on the stack) is still written but says nothing about cost.

### Joins per language

- A profile joins to code for Python, Go, JavaScript, Java, Kotlin, Rust, Object Pascal,
  C# and C/C++ frames.
  A JVM frame joins by its line to the method holding it, with the method name
  and class checked; without a line, by name only when one method fits.
  Compiler-made JVM frames (bridges, accessors, `$$Lambda`) count as `compiler_made`
  and charge their caller, and a Kotlin class is found only in a file named
  after it, under its package directories. Code a Kotlin inline function
  (`forEach`, `let`) puts in its caller carries a line past the file's end;
  that frame joins its method by name, as a frame with no line does. Nested
  lambdas, `internal` members (`check$module`) and companion objects join
  their source function. TypeScript and bundled code join
  their original source through a local external source map; a frame that
  names a TypeScript file directly joins when the run's positions agree with
  the index (Bun, Node's type stripping) and is refused otherwise, and so is
  a Go binary built with `-trimpath` from a module no `go.mod` of the
  repository declares.
  A Rust frame (pprof-rs, or the collapsed stacks `perf profile` folds from
  `perf script`) joins by its line and demangled name, with the
  type checked for a method or trait impl; closures and async bodies charge
  the function around them, and code an attribute macro such as
  `#[instrument]` writes joins the function the attribute sits on.
  A C or C++ frame (pprof with DWARF lines) joins by its line and demangled
  name, with the class checked for a method; template instantiations share
  their template's one symbol, a lambda or a local class's method charges the
  function around it, and a frame on line 0 (optimised code) is placed by its
  function's declaration line. A function GCC or Clang cloned or split
  (`f.isra.0`, `f.constprop.0`, `f.part.0`, `f.cold`, `[clone .isra.0]`) is
  `f`, and an OpenMP region's outlined body (`f._omp_fn.1`) charges `f`. An
  inlined lambda named only `operator()` charges the function around it when
  the source puts its line inside a lambda's body written in that function. A
  constructor, destructor or assignment the compiler wrote, named at the line
  its class starts on (`Value::Value` at `class Value {`), charges the class. A C++ frame that names no file (collapsed
  stacks from `perf script | stackcollapse-perf.pl`, or a VTune or Visual
  Studio CSV through FlameGraph's `stackcollapse-vtune.pl` /
  `stackcollapse-vsprof.pl`, `module!ns::Class::method`) is put on the one
  indexed definition with its name and class, then checked the same way.
  The index keeps no namespaces, so a frame is placed only under a
  namespace the run shows is the repo's (two indexed classes' methods sit in
  it, or it is nested in one): `std::sort` never lands on the repo's own
  `sort`. Overloads, one name defined twice (a vendored copy included), a
  name without a `::` scope, and a repository that also indexes Rust, Ruby
  or PHP leave the frame outside the checkout. C and C++ rows take no next
  step: the step rules match callee names that mean other things there.
- A .NET frame from `dotnet-trace` carries no line: it joins by name to the
  method of its type, an overload only by the parameter types the frame
  writes. Lambdas, local functions and async or iterator state machines
  charge the method they are written in. Top-level statements and a
  constructor the compiler writes (field initializers only) have no symbol
  and do not join, and neither do property accessors.

## Stale evidence

Evidence keeps the commit it measured. A run from another commit than the
checkout's HEAD is stored with its own commit and reads as `stale`; it is never
re-mapped onto newer code. Its frames join only functions whose body reads the
same at the indexed commit (see Another commit than the indexed one above),
so those rows keep the indexed body digest and read `earlier commit, same
body` instead of stale. When the run measured HEAD but the index is at an
older commit, `add` says to run `repowise update` and add the file again. The same
file added again with the same flags against the same index restamps the stored
run instead of adding a second one; after `repowise update`, or after an upgrade
that joins entries differently (a join fix, statement sites or routes read
another way), it is joined afresh and stored as a new run.

A function measured at an earlier commit keeps its rank while its body is
unchanged since that commit (`earlier commit, same body`). Comments and layout
may differ; anything that runs may not, including an import inside the
function, a statement moved out of a block and a string's text. Otherwise the
row reads `stale`.

## Routes per framework

A route row names the function that handles it. Every index stores the repo's
routes (`http_routes`: method, path template and handler), and the join reads
both templates in one form first: every parameter is the same whatever its
syntax (`{repo_id}`, `{path:path}`, `:id`, `<int:id>`, `[id]`, a whole-segment
`*` or `*name`), with case and a trailing slash ignored. It then needs the same
method (a stored route that serves every method answers only when no route
names the method) and the same template, never a pattern match of one against
the other. A row names a handler only when every matching route names that one;
otherwise it names none and `evidence add` counts why in `unlinked`:
`ambiguous_route` (routes with different handlers match), `no_handler` (the
route's handler is inline, so the index names none) or `unknown_route` (no
stored route matches: a prefix the index could not see, a route another
service serves). A route row is joined once, when it is stored.

A Flask class-based view names the method that serves the verb: a route
registered with `add_url_rule(..., view_func=View.as_view(...))`, flask-restful
or flask-restx `api.add_resource(View, "/path")`, or a flask-smorest
`@blp.route` on a `MethodView` binds `View.get`, `View.post` and so on,
inherited from a base class in another file when the view does not define it,
or the `dispatch_request` a class in the repo overrides, which then serves every
verb. An override that only hands the request on to `super().dispatch_request(...)`
(to drop a URL argument, to translate errors) still leaves the verb's method in
charge. Without `methods=`, the verbs are the ones the class defines. A view whose
bases include a class the repo does not define (a third-party mixin), or that
the registration wraps in a call, stores no route, and so does a verb the class
binds by assignment (`post = get`) or never binds at all. `methods=[HTTPMethod.GET]`
reads like `methods=["GET"]`.

A Django REST framework router names the method each verb runs. A viewset
registered with `router.register("tags", TagViewSet)` stores `GET` and `POST`
on `tags/` (`list`, `create`), `GET`, `PUT`, `PATCH` and `DELETE` on
`tags/{pk}/` (`retrieve`, `update`, `partial_update`, `destroy`), only for the
actions the viewset has and the verbs its `http_method_names` allows, and one
route per `@action` (`tags/{pk}/notes/` for `detail=True`, with the verbs of
`methods=` and of `@notes.mapping.<verb>`). A Django class-based view in a
URLconf (`path("stats/", StatsView.as_view())`) stores one route per verb
method it has. Each verb binds the first method Python finds for it in the
view's bases (C3 order, across files); when that is Django's or DRF's own
(`ListModelMixin.list`, `TemplateView.get`), the view class is the handler.
Django's generic views are known by their bases and verb methods: `ListView`,
`DetailView` and the date archive views serve `GET`, `CreateView`, `UpdateView`
and `FormView` serve `GET`, `POST` and `PUT` (Django's `put` calls `post`), and
`DeleteView` serves `GET`, `POST` and `DELETE`. A function view stores the
verbs its `@api_view([...])` (`@api_view()` is `GET`), `@require_http_methods([...])`,
`@require_GET`, `@require_POST` or `@require_safe` allows, the verbs every such
decorator allows when it has several; with none it keeps its one `*` route. A
router's routes are served where its `urls` reach the URLconf in the same file:
`include(router.urls)`, `include((router.urls, "app"))`,
`urlpatterns += router.urls`, or `*router.urls` in a URL list. A URL list an
`include()` takes inline (`re_path("^api/", include([...]))`), or a module list
named only by its `include()` calls, puts its prefix on every entry inside it,
nested lists stacking; a module list included under several prefixes
(`api/v1/`, `api/v2/`) serves each entry under each. What this cannot read stores no route: a base the repo
does not define and that is not one of Django's or DRF's view classes, a
`dispatch` override that never calls `super().dispatch`, an
`http_method_names` or `@action` argument that is not a literal, a prefix that
is a regex matching many paths, a router subclass that overrides how DRF
builds routes (one that only adds verbs to the list or detail route in
`__init__`, as `self.routes[0].mapping.update({...})`, is read), a router
whose `urls` its file never serves, and a module list named inside another
list's `include()`. A class-based view whose `as_view()` takes arguments, that
a `method_decorator` of a verb decorator may limit (on the class, on
`dispatch`, or on a verb's method that the decorator refuses), or that cannot
be read keeps its one `*` route, and so does a function view whose verb list is
not a literal. Views a project
registers through its own registry (NetBox's `register_model_view` with
`get_model_urls`) store no route.

The object a route hangs off is often bound in another module, and its routes
are served where that object is:

- a blueprint imported from the module that builds it (`from app.admin import
  admin`, then `@admin.route(...)`), under its own `url_prefix` or the
  `register_blueprint(url_prefix=...)` that replaces it;
- a flask-restx `Namespace`: `@ns.route(...)` on a `Resource`, or
  `ns.add_resource(...)`, is served at the blueprint prefix, the `Api`'s
  `prefix=`, then the `api.add_namespace(ns, path)` path (else the namespace's
  own, `"/" + name` by default), wherever each is bound;
- a flask-restful or flask-restx `Api` imported from another module, built from a
  repo subclass of `Api`, or handed to a registering helper
  (`initialize_routes(api)`); a method of that subclass that hands its URLs on to
  `add_resource` registers them too, rewritten as its rule rewrites them (a rule
  that adds `/<org_slug>` by configuration stores both paths);
- `add_url_rule` in a `for` loop over literal strings (`'/{}/<x>'.format(d)`)
  registers one route per string;
- a FastAPI router built from a repo subclass of `APIRouter` that passes `prefix`
  on, or fastapi-utils' `InferringRouter`, keeps its prefix, and an
  `include_router(..., prefix=PREFIX)` reads a module constant.

A namespace no `add_namespace` mounts, a namespace or helper given two
different `Api` objects, an `Api` subclass that places routes itself, and a
`prefix=` this cannot read store no route.

An Express route names the last function its call is given (the ones before it
are middleware): `router.get('/x', auth, users.list)`, and each verb of a
`router.route('/x').get(list).post(create)` chain. The name is followed into
the module a relative `require` or `import` brings it from; an inline function
or a call (`wrap(fn)`) names none. A router is served under the prefixes of the
`app.use('/v1', router)` mounts that reach it, also through a `const` array
literal of `{ path: '/users', route: usersRouter }` entries that a `forEach`
mounts one by one; an array that is changed, spread or holds a computed path
mounts nothing. A router mounted with no path (`app.use(routes)`) serves at
its parent's prefix, and a router built and mounted in one chain is the router
its binding or default export names (`const api = Router().use(articles)`,
`export default Router().use('/api', api)`). A path-less mount is read only in
production code, only on a router, and only for a router another module
exports: a test's `app.use(router)`, `Vue.use(x)`, `app.use(logger)` with a
local function and `app.use(cors())` mount nothing. A router mounted both with
and without a path keeps its own path, and a root mount (`app.use('/', api)`)
adds no segment. A Next.js App Router route names the function exported under
the verb: `export async function GET`, `export const GET = withAuth(...)`, or
the local an export list or alias names (`export { handler as GET, POST }`,
`export const PUT = PATCH`), looked up in the route file only. A verb
re-exported from another module or destructured from a value names none. A
route template from Next.js (`/docs/[...slug]`, `/docs/[[...slug]]`) joins its
file route.

## Statement sites

A statement row names the function that issues it. Every index stores the
repo's statement sites (`statement_sites`): each PostgREST client call
(`client.table("events").insert(...)`, `.delete().eq("id", ...)`,
`client.rpc("search", {...})`), SQLAlchemy model or `Table` use, and literal SQL
string in its Python code, with the table or database function, the verb, the
columns or arguments it sends and the columns it filters on. A table name held
in a constant, passed through a helper (the caller that names it holds the
site) or read from a constant table a loop walks is followed; a name only known
at run time is kept as a site with no name. A `.select(...)` column list held in a
string constant is read like a literal one, and several arguments are joined as
the client joins them. A helper's open site goes only when every call of it
names the table; a function elsewhere that shares its name (a nested `_one`
handed to `to_thread`) does not count as a call. A builder a `lambda` hands to a
repo helper that runs it (`rows_in(lambda: client.table("x").select("id"),
"user_id", ids)`) takes the filters the helper adds. `cron.schedule(...)` jobs
in SQL or Python files are sites with no function. Test, docs-example, vendored
and build files issue nothing. When a Repowise upgrade reads sites or routes
differently, the next `repowise update` reads them again, even at the same
commit.

### SQLAlchemy

A SQLAlchemy query (Core or ORM, 1.4 or 2.0 style) is often built in one
function and sent in another, so its site sits where it is sent: `execute`,
`scalar`, `scalars`, `stream`, `exec`, `session.get(Model, pk)`, a `Query`'s
`all`, `first`, `one`, `count`, `paginate` or a loop over it. The index follows
the query through names (`stmt = stmt.where(...)`), branches, a helper that
returns one and a helper it is passed to (up to six calls deep), and records
what the statement will say: its first table (the first column's model, the
join's left side, `select_from`), its column list (a model's mapped columns,
`Model.col`, `.label()`, `with_only_columns`, `add_columns`, `load_only`,
`contains_eager`, a subquery's `.c.name`), and its form: how many items, whether
one is a call (`count(...)`, `CASE`), and whether it reads through a subquery
(`SELECT count(*) FROM (SELECT ...) AS anon_1`, with that subquery's columns).
It also records the columns the query's `WHERE` tests, from `.where`,
`.filter` and `.filter_by`: a condition that starts with a mapped column
(`Model.col == x`, `<`, `>=`, `!=`, `in_`, `is_`, `like`, `ilike`, `between`,
`startswith`, and `and_` / `or_` / `not_` of those) names that column; anything
else (`func.lower(Model.col) == x`, a bare boolean column, a condition held in
a variable) leaves room for more. A condition added in one branch only may be
there or not. `session.get(Model, pk)` tests the primary key. A joined load
keeps the query's `WHERE` columns: when SQLAlchemy wraps a limited query in a
subquery for it, the `WHERE` moves inside and the statement reads it as its
own. `Query.get`, `with_parent`, a select over a subquery and a polymorphic or
inheriting model say nothing about the `WHERE` (`__mapper_args__` that only set
versioning or flush options, such as `version_id_col`, change no select), and in a repo that adds conditions of its own to every statement
(`with_loader_criteria`, a `do_orm_execute` hook, a custom `Query` class) every
filter list is a floor. Models and helper functions are found the way Python
finds them: defined in the module or imported (at the top or inside the
function). When several packages share the imported name (`from models import
App` in a repo with `api/models/` and `api/core/rag/models/`), the one whose
import root sits above the importing file (not the repo's top level) is used,
when only one does and no other of them defines or imports that name. A helper call the module's own imports do not place (a package
re-export: `from app.db import paginate` where `app/db/__init__.py` imports it
from `app/db/meta.py`) is placed from the stored code graph when its call edge
was resolved through an import, a package or an ancestor (confidence 0.85 or
higher), never from a name match alone. A helper's callers include its calls
under another name: an import alias (`from app.db import paginate as page`) and
a module-level `functools.partial(helper, key=...)` (funcy's `partial` is a
re-export of it; another library's is not followed, and a parameter the partial
sets is never read as the helper's default). A call the helper's signature could
not take (`rows.all()` for `all(cls, org, user_id)`) is not one of its calls,
and a word in a comment or a string is not a reference to it. A classmethod or
staticmethod called through the class that defines it (`models.Dashboard.all(...)`)
is followed. A method's call of another method on `self` is followed when, for
its class and every repo subclass, the method Python's MRO finds is that same
one, no class hooks attribute access and no code stores an attribute of that
name. A generic repository that keeps the model its constructor receives
(`self.model = model`, then `select(self.model)`) is read once per model: the
models every construction of the class, and of its repo subclasses, passes as a
literal class; a construction that passes anything else, the class handed
around as a value, or the attribute stored anywhere else leaves the model
unread. A model whose base class comes from
outside the repo reads its own columns as a floor. Whatever the index cannot
follow keeps an open site where the query was built (its table only): a query
stored on an object, handed to a library, returned to a caller it cannot place,
a union, or a send whose first table it cannot read (then every table its
function names gets an open site there). SQLAlchemy also sends statements no
line of code shows: a relationship's own load (lazy, `selectin`, from a
template or a serializer the index cannot see), an instance's refresh after a
commit, a deferred column read on access. Each relationship, and each mapped
model's refresh and deferred-column loads, adds a site with no function, so
such a statement is never named for a function. A relationship's site sits
where the relationship is declared (the `relationship(...)` line, or a
backref's line inside the other model's `relationship(...)`). When the index
reads its join whole, the site also says how its loads filter. A one-to-many
(one column of the target references the owner's table, or `foreign_keys=`
names that one column; no other join keyword on either side; `lazy` at
`select` or `subquery`) knows its key filter (`WHERE $1 = target.fk`) and the
target's columns, also when the target joins its own `lazy="joined"`
relationships into the select (`LEFT OUTER JOIN locations AS locations_1`). A
many-to-many through one association `Table` (`secondary=`, nothing else, one
column of that table referencing each side) knows the table and its two key
columns; a many-to-one knows it loads by the target's key. Each needs every
relationship and key of both models read: a `declared_attr` that is one
`return Column(...)`, `mapped_column(...)` or `relationship(...)` is read like
the same line in the class, any other `declared_attr` leaves the model unread.
The production functions
that read the attribute (`.versions` on anything) are listed with it when no
other class declares that name (a column, a field, a property, `self.name =`);
a read off the class (`selectinload(Project.versions)`) is not one. A
statement is read as such a load only when its whole `WHERE` is that one
comparison, parameter first, followed by nothing or by the relationship's own
`order_by=` (`ORDER BY salaries.year DESC`: the same columns, in the same
order and direction); a `selectinload` (`IN`, `= ANY`), another `ORDER BY`, a
`LIMIT` or any other condition is not. An `order_by=` the index cannot read
(a variable, an expression, another class's column) leaves that
relationship's loads unnamed. A many-to-many or many-to-one candidate never
writes that text, so it does not stop the one-to-many whose key it is from
being named. A many-to-many's own lazy load (`FROM t, s WHERE $1 =
s.owner_col AND t.id = s.target_col`, either table first, the target's
joined loads and the relationship's `order_by=` included) names the one
relationship through that association table and columns, when every
relationship onto the target says its join (an unread `order_by=` on a twin
leaves it unnamed) and no select site other than an ORM query (literal SQL,
a scheduled job, a table known only at run time) may name either table: a
query the code builds compares a column with a value, never the parameter
first. Production code that names the association table itself (beyond its
`Table(...)` and `secondary=`) or calls `with_parent` can build that text,
so the index then reads the join as unread. A subquery-eager load (`lazy="subquery"` or `subqueryload`:
`SELECT ... FROM (SELECT <owner ids> ...) AS anon_1 JOIN <association> AS
<association>_1 ON ... JOIN <target> ON ...`) names the one relationship onto
that target whose join is that chain (association table and columns, or the
key column), when every relationship onto the target says its join. A relationship the index cannot place (a target it cannot resolve, one assigned
after the class, a class mapped imperatively) keeps every relationship it may
twin from being named. A relationship's load, a refresh and a `merge` select whole rows, never a call
(`count(...)`), so an aggregate statement is never held open by them. A send
through a method the repo itself defines under a send's name (a wrapper's
`execute`) is not read as a send, except on a receiver named like a session
(`session`, `db.session`): there only a method of the repo's own `Session`
subclass, or one that passes its own parameter on as a send's statement or
model (a session held by composition), counts, so a route handler named `get`
does not hide every `session.get(Model, pk)`. A literal handed to a send name the repo defines
stays a floor. A
site at a send or builder the index could not fully read never names a
function on its own. A literal SQL site carries the same form (items, a call, `*`)
when its column list is all there. A literal or f-string written as the first
argument of a send (`execute(...)`, `fetch(...)`, or `text(...)` written into
one) is the whole statement: its columns and `WHERE` are all it sends, unless
an interpolation follows the table or a `WHERE` part is unread. One held in a
name may grow (`sql += " AND ..."`), so its columns and filters stay a floor.

### Django

A Django QuerySet is lazy, so its site sits where it is evaluated: a loop or
comprehension over it, `list`, `len`, `bool`, `if qs`, `x in qs`, an index,
`get`, `first`, `last`, `earliest`, `latest`, `count`, `exists`, `aggregate`,
`in_bulk`, `get_or_create`, `update_or_create`, `get_object_or_404`,
`get_list_or_404`, and an `iterator()` where it is consumed. The index
follows it inside one function through names (`q = q.filter(...)`, every
assignment merged, so a filter only some add may be there or not) and records
what the statement will say: the table (`Meta.db_table`, else
`<app_label>_<model>`, the app label from the package holding `models.py` or
its `AppConfig.label`), the columns (each concrete field's, `<fk>_id`,
`db_column`, the implicit `id`; `only`, `defer`, `values`, `values_list`; open
after `select_related` or `annotate`), the form (`count`, `exists`,
`aggregate`, or as many items as columns), and the filter columns: a `filter`,
`exclude`, `get` or `Q` keyword on the model's own field with a lookup that
tests the column by name (`exact`, `in`, `gt`, `gte`, `lt`, `lte`, `isnull`,
`range`; `project` and `project__id` test `project_id`). Any other lookup, one
through a relation, `**kwargs`, a `Q` built elsewhere or a custom manager whose
`get_queryset` may change things leaves room for more. Roots are
`Model.objects` (or any manager the model declares), a related manager
(`check.ping_set`, `channel.checks`: typed when the instance is, a proxy's or
child's through its parent; else every relation of that name, only when a
QuerySet method follows, and open unless the name is Django's own
`<model>_set` or a method only Django spells follows, such as `values_list`
or `select_related`), `self` and
`cls` in a model or in a manager or QuerySet class, `apps.get_model` (a
migration's historical model says no columns), and a method the repo's manager
defines (`Profile.objects.for_user(u)`), read through its `return`s. Models
come from the one Django model reader (`analysis/health/perf/orm_models.py`):
a class whose bases reach `models.Model`, an abstract repo model or a
`django.contrib.auth` base, with its abstract bases' fields; a multi-table
child or a field class the index does not know leaves the column list open, and
a proxy reads its model's table. A QuerySet that leaves its function
(returned, passed on, stored, a template context, read in a nested function) and a model class handed to
code the index cannot read (`run_export(Check)`, a serializer's or generic
view's `model`, an `"app.Model"` string such as `AUTH_USER_MODEL`) keep an
open site on the table. Django's admin and `ModelForm` send statements of
known shapes, so a registration (`admin.site.register(M)`,
`@admin.register(M)`, an inline's `model`, a `ModelForm`'s `Meta.model`) adds
sites with no function instead: the change list's filters (`list_filter`
fields and the `queryset` of a `SimpleListFilter` in the same module,
`date_hierarchy`, `search_fields` as an unread filter, the primary key, a
`get_queryset` that only filters on fields), a form's unique checks, and each
relation field's choices (every row of the target). Django also sends
statements no code line shows, each a site with no function: a model's load by
primary key (a foreign key's access, `refresh_from_db`, authentication; any
of its selects for a foreign key with `to_field`), its
writes (an instance's `save` or `delete` from anywhere, so Django writes are
never named), each reverse foreign key's, one-to-one's and many-to-many's own
load by its key, and a unique field's check when production code calls
`full_clean` or `validate_unique`. A reverse foreign key's load
(`check.ping_set.all()` in a template: `SELECT ... FROM "api_ping" WHERE
"api_ping"."owner_id" = $1`, the model's `Meta.ordering` after it) carries its
relationship, keyed `<target's file>::<Target>::<accessor>`, and names it when
every candidate is such a load, its whole `WHERE` is that one comparison,
column first, and its columns and order are the statement's. A filter on that
key alone from code (`Ping.objects.filter(owner=check)`) is therefore
ambiguous: a template may send the same text.

### TypeORM

In TypeScript and JavaScript, a decorated `@Entity` supplies the table and
column names for repository and entity manager calls. A repository can come
from `getRepository(User)`, a `Repository<User>` annotation or NestJS's
`@InjectRepository(User)`. A find reads the selected columns and possible
filter columns. A count has a computed projection. An insert can include
`DEFAULT` for fields omitted in code. A `save` with a primary key can check
for an existing row before it inserts or updates.

A bare `getRepository(User)` and a type alias or subclass of `Repository<User>`
count too. So does a manager handed to a transaction, when the parameter has the
type `EntityManager` or a name that ends in `manager`.

The reader follows an inline `createQueryBuilder` through simple `where` and
`andWhere` predicates to a terminal read. Any other repository, manager or
builder call on an entity the reader knows still names its table and verb, with
the relations its options, `eager: true` mappings or joins say it loads. Such a
site (`call`) shows in a function's effects, but its columns and filters are not
known. So it takes no runtime statement, and keeps a competing function from
getting credit for one.

An escaped builder, or relations the call does not say, leave open sites on the
entity and its reachable relations. Resolution uses unique class names across
the checkout. It does not trace repository values through arbitrary helpers or
custom naming strategies.

### Prisma

In a repo with a Prisma schema (a `.prisma` file that declares a model), the
TypeScript and JavaScript files issue sites too. The schema gives each model's
table (`@@map`, `@@schema`), its columns (`@map`; an `Unsupported(...)` or
`@ignore` field is never selected), the columns Prisma fills on insert (a
client-side `@default`, `@updatedAt`), its relations and implicit many-to-many
tables (`_AToB`), and `relationMode`. A Prisma Client call
(`prisma.user.findMany({...})`, on any receiver: `this.prisma`, a
transaction's `tx`, `ctx.db`) is a site in the function holding it, with what
the statement Prisma 5, 6 and 7 write for it will say: a find selects every
scalar column (`select`, which always reads the id too, and `omit` narrow it), `count` and `aggregate` select
through a subquery and `groupBy` selects calls. Its filter columns are the
ones `where` may test, a closed set (a value that is `undefined` at run time
drops its condition), and a relation filter leaves them unread. Each
`include` (or a relation in `select`) loads its target in a statement of its
own, `WHERE target.key IN (...)`, through the join table for a many-to-many,
and so adds a site on that table in the same function. A write carries the
columns its `data` names plus the ones Prisma fills, and with
`relationMode = "prisma"` the reads and writes Prisma sends on the rows that
reference it. In that mode an `update`, `updateMany` or `upsert` also reads the
keys of the related rows. A `create` or `createMany` reads none, though a
nested `connect` still reads the row it connects and `include` or `select`
still reads what it loads. Arguments held in a parameter (`findWebsite(criteria)`) and a
model held in one (`client[model].findMany`) are read at each caller of the
function, through its imports, up to three calls up. What the index cannot
read whole leaves open sites on every table the call may reach (any select
for an `include` it cannot see; any write and the key reads a nested write
sends for `data` it cannot see), and a delegate handed on (`paginate(prisma.user)`)
leaves both, so those statements stay ambiguous. A helper nothing in the
code names sends nothing. A `$queryRaw` tagged template or the text of
`$queryRawUnsafe(...)` is a whole literal SQL statement, and any other SQL
string or template literal in a function is read as Python's literal SQL is;
a table glued to an interpolation that no model's table starts with
(`level${n}`, a CTE) is none of the schema's. Prisma 8's query builder (`db.orm.public.User.where(...).all()`, `db.sql.public.user`) writes other text and is not read yet: each such chain leaves the tables its model reaches open, so none of its statements is named.

### Go

In a Go module (a directory with a `go.mod`), literal SQL in the Go files
issues sites too (`database/sql`, `lib/pq`, `pgx`, `sqlx`): a string, strings
glued with `+` to values only known at run time, a `fmt.Sprintf` format, or a
package-level constant, read as Python's literal SQL is. The function holding
the text is its site only while the text stays there: held in its locals,
reshaped by `fmt.Sprintf`, `+=` or `sqlx.Rebind`/`In`, and handed to a send
(`Query`, `QueryRow`, `Exec`, their `Context` forms, sqlx's `Get`, `Select`,
`Named*`) the module does not define itself. A text that goes anywhere else
(returned, stored in a field, a package variable, a map or a struct literal,
handed to a function of the module or to `Prepare`, which runs it later from
wherever the statement is kept, sent from a closure that is not called where
it is written) is an open site, and so is a constant read at package level,
every text of a module that prepares statements (a `stmt.Exec(...)` takes
bind values), and each statement of a `.sql` file in the module (embedded or
loaded by name): they can make a statement ambiguous, never named. A module that
requires a library writing SQL from code (GORM, ent, Bun, xorm, squirrel,
goqu, SQLBoiler, pop, Jet and the like) reads no sites, so its statements
stay unjoined.

### Java and Hibernate

In a repo with a Java build file (`pom.xml`, `build.gradle`,
`build.gradle.kts`), literal SQL in the Java files issues sites too: a
string, a text block, strings glued with `+`, a `String.format` format, or a
`static final` constant of the method's own class, read as Python's literal
SQL is (`?` and `:name` read as values). The method holding the text is its
site only while the text stays there: held in a local it sets once (grown
with `+=`) and handed, as the statement, to a send on a receiver declared as
`JdbcTemplate`, `NamedParameterJdbcTemplate` (or their `*Operations`
interfaces), `java.sql.Statement`, or a field of those types a repo
superclass declares; `JdbcClient.sql(...)` and
`EntityManager.createNativeQuery(...)` when the same chain runs it
(`.list()`, `.update()`, `.getResultList()`); `Connection.prepareStatement(...)`
when the statement is held in a local only ever executed there. A Spring Data
JPA `@Query(..., nativeQuery = true)` or `@NativeQuery` is a site of the
repository method it annotates, its `countQuery` too; a `Pageable` method
without one (or with a blank one) also sends a count Spring writes, kept as an
open count site. Any other text is an open site: returned, stored, logged,
handed to a repo method, sent from a lambda, an anonymous or local class, or a
line another method shares, a constant another file may read, an annotation's
text, a `StringBuilder`'s parts, and each statement of a `.sql` file in a
module's `src/main/resources` (`data.sql`, `import.sql`, migrations). Spring Data JPQL
`@Query` reads only the root table of a select, update or delete as an open site.
A unique entity maps to its literal table or its snake-case default. Custom naming
strategies and `EntityManager.createQuery` are skipped.

Hibernate sends statements no Java line shows, and its writes can say exactly
what hand-written SQL says (`delete from owners where id=$1`). In a repo that
uses JPA, every site on a table the mapping names stays open: each entity's
class name, entity name and `@Table` name (as written and in snake case),
`@SecondaryTable`, `@JoinTable`, `@CollectionTable` and generator tables, any
table that starts with one of those names and `_` (default join and collection
tables), `hibernate_sequence(s)`, and every database-function call
(`nextval`); a site on any other table names its method. Where the mapping
cannot be read whole (no entity class in the repo, a table name that is not a
literal, `@Subselect`, `orm.xml` or `hbm.xml`, a naming strategy other than
Spring Boot's and Hibernate's standard ones in code, `application.properties`
or `.yml`, `persistence.xml`, `hibernate.cfg.xml` or `hibernate.properties`,
entities in Kotlin, Groovy or Scala), and in a repo that uses a library
writing SQL from its own model or bringing its own tables (MyBatis, jOOQ,
Spring Data JDBC or R2DBC, Ebean, QueryDSL, JDBI, EclipseLink, Spring Batch,
Session JDBC, Quartz, ShedLock, Axon, Envers, Spring Modulith, Spring
Security's JDBC user store, `SimpleJdbcCall`), every Java site stays open.
`SimpleJdbcInsert` keeps the inserts on the table it names open. A site on a
dummy table that health checks, validation queries and sequence reads select
from (`dual`, `sysibm.sysdummy1`, HSQLDB's `SYSTEM_USERS`) or on Flyway's and
Liquibase's history tables always stays open, and a configuration that moves
those history tables keeps every Java site open. A dependency a convention
plugin (`buildSrc`) or a parent POM outside the repo adds is not seen. Kotlin
SQL is not read yet.

### How a statement joins its site

A `SELECT f(...)` of a PostgreSQL function that drivers and libraries call by
themselves (`set_config`, which psycopg runs on every connection,
`current_setting`, `version`, advisory locks) is read as no statement: code
holding the same call never proves it sent this one.

The join reads the statement's whole text (the stored text is cut short) and
keeps a site only when nothing it says contradicts the statement: the same
channel (PostgREST's `WITH pgrst_source AS (...)` against a client call, plain
SQL against literal SQL, a model or a schedule), table or function, verb,
columns and filter columns as far as each side knows them, and for plain SQL
the column list's form (through a subquery or not, how many items, a call or
plain columns, `*`) when both sides know it. A statement's filter columns are
the ones its own `WHERE` tests, never a subquery's (a count around a query
carries that query's); in plain SQL, a `WHERE` part that does not start with a
column (`lower(t.name) = $1`, `EXISTS (...)`) or a `UNION` means a site that
tests exactly some columns did not send it. A send whose first table the index
cannot read still says what its `WHERE` tests. When sites in more
than one function still match a PostgREST statement, what the client chain
says beyond that settles it where it can: the `ORDER BY` columns (one
`.order("col")` call), `*` against a spelled-out column list, an exact count
(`count="exact"`), an upsert (`ON CONFLICT`) and `returning="minimal"`. The
sites whose chain says otherwise drop out, and the statement names a function
only when every site left sits in that one and says which columns it reads or
writes (for a delete, its whole filter). A site that agrees only because it
says nothing (a column list held in a variable) never settles a statement on
its own, as code outside the index may send it. A clause either side does not
know rules nothing out. The row's `issuer` says what it found:

| `issuer` | Meaning |
|---|---|
| `function` | Every matching site sits in one function; `symbol_id` names it |
| `relationship` | Every matching site is an ORM relationship's own load, and exactly one relationship's key filter and columns are the statement's: a lazy load no line of code shows (the N+1 shape, a many-to-many's included), or the subquery-eager load of exactly one relationship. `symbol_id` is the relationship's key, `<owner's file>::<Owner>::<attr>`, never a function |
| `ambiguous` | Sites in more than one function could issue it, or one whose table is only known at run time; no function is named |
| `database_schedule` | Only a `cron.schedule` job runs it, no code does |
| empty | No site matches (a statement from another language, a tool or the database itself) |

Ceiling: Python code, literal SQL in Go, and TypeScript and JavaScript through
Prisma issue sites; a statement another language or ORM sends stays unjoined,
never joined wrong.

## Statement and route rows

Each statement workload's newest run is read back as the `statements` group of
the measured view (REST `measured` route, `repowise health`, MCP
`performance_measured`): one row per function the join named, ranked by the
time its statements took. A row is the same action row as a profile's, with
`share` the function's part of the window's stored statement time,
`statements` (`calls`, `total_ms`, `mean_ms` per call, how many distinct
statements) and `verify` the next production window. Only a statement whose
`issuer` is `function` counts toward a function; the run's `unattributed`
counts the rest by `issuer` (`ambiguous`, `database_schedule`, `unjoined`), so
no statement is ever put on a function the join did not name. A statement
whose `issuer` is `relationship` counts toward a row of its own, keyed by the
relationship and listed after the function rows (theirs never move): the same numbers, plus `relationship` with its `name`
(`Project.versions`), where it is `defined` (`file:line`) and `read_from`, up
to ten functions whose code reads the attribute (`read_from_total` counts them all). `read_from` is where to look for the
loop, not who sent the statement: a template or a serializer may read it too.
Readers a leading run measured come first, by the self share it measured, so
the reader the measured work goes through is named before an admin view that
only reads the attribute; the rest keep the order the index stored.
Such a row has no lines, callers, owner, tests or next step, and never leads or
confirms a Fix first item. `get_answer` names it as ``relationship
`Project.versions` `` in its lead; `get_health` and `repowise health` show the
relationship, where it is defined and up to three readers.

### The N+1 step on a statement row

One rule reads a statement row into a next step (`statement_per_item`), an N+1
the window and the code agree on. It fires when the function's costliest
statement holds at least half its statement time, was counted at least 100
times, is sent from the function's one matching site, that site's line sits in
an open `io_in_loop` or `nested_loop_with_io` finding with a database boundary,
and one call names one item: no PostgREST row list (`json_to_recordset`), no
`IN (...)` or `= ANY (...)` filter, no multi-row `VALUES`. The step names the
statement, its line, its calls and mean, and the batch for its verb: one query
with an `in_` filter for a read, one insert of the list, one update (kept
update-only when the values differ), one delete. Both facts (the site's line,
and whether a call can carry many items) are read from the whole statement text when the run is stored; a run
stored before them has neither, so its rows get no step, and the next window
you add does. The line counts only while the index still holds a site of the
function on it with the statement's verb and table, so code edited since the
window never moves the step onto another statement. A loop finding that reads
its loop as already chunked, or as one with no set of keys to send at once,
is no N+1 either, and a statement with a range or inequality on a parameter
(`id > $1`, a keyset page) reads as carrying many items.

Everywhere else the row stays silent. A slow statement alone does not say what
to do: on a labelled production snapshot, statements averaging 20 ms or more
over 100 or more calls were as often a chunked delete, a page of a large table
or a background copy as a missing index, and time inside a database function as
often inherent as fixable. A PostgREST statement's `rows` is its one response
row per call, so rows per call says nothing about over-fetching there.

A row with that step confirms the database loop cause it found: the open
`io_in_loop` or `nested_loop_with_io` cause whose intervention is the function
and whose loop holds the statement's line. The cause carries the row, reads as
measured by the window's workload (so an unsized loop is not held as
`unmeasured_cost`, nor a scheduled job's loop as `background_unproven`), and
as soon as `repowise evidence add` stores the window, as a measured hotspot does, enters Fix first with the statement's batch as its
first step, on that line. The item's why is the step's (statement, line,
calls, mean), its fact and gain are the function's share of the window's
statement time, and its verify is `compare this row in the next <workload>
window`. It leads Fix first when no measured hotspot with a step may lead (a
share of statement time is no share of a profile's self time, so a profile's
measured item goes first, and these causes follow the hotspots that have a step,
ahead of every static item); of several, the largest share leads. A function
with no such cause, or a loop reached only through a shared helper, keeps its
row listed. A statement row with no step never leads and mints no measured
hotspot and no Fix first item.

### Database time on a profile row

A CPU profile never sees a wait, so a function whose queries hold most of the
database's time can rank with a small self share. A profile row whose function
the join named in a statement window carries `database`: the newest such
window's `workload_name` and `run_id`, the function's `share` of its statement
time, `calls`, `total_ms`, `mean_ms` per call and `statements`. `repowise
health` prints it as one line under the row (`database: its statements took
87% of the "production database" window's statement time (13 statements,
5,005 calls, 41.8 ms mean)`), and the function's Fix first item adds it as a
`database time` fact and to its why. It sits beside the self share, never in
it: the row's rank, share and verdict, the item's gain and its place in Fix
first stay the profile's. Only a statement whose `issuer` is `function`
attaches; a relationship's row names no function. The MCP `performance_measured`
rows leave it out (the `statements` group already lists the function's row).

A store with statement
runs is never `no_runtime_data`; one whose newest windows name no function
reads `not_ranked`, and each such window still lists its run with no rows, so
its `unattributed` split shows on the Production page, the REST route and MCP.

### Route rows

Route runs read back the same way, as the `routes` group: one row per handler
the route join named, ranked by the request time of its routes, with `share` of
the window's stored request time, `routes` (`requests`, `total_ms`, `mean_ms`
per request, the slowest route's `p95_ms`, `errors`, and its `routes` as
`METHOD template`, costliest first) and `verify` the next production window.
The run's `unattributed` counts the routes on no handler as `unjoined`. Route
rows never lead either, and a store with route runs is never
`no_runtime_data`. The group is left out of every response when no route run
names a handler.

## Where each answer shows up

A lead-candidate row from an entry-point, load-test or production run becomes
a Fix first item ("Speed up `_index_storage_bytes`", gain `up to 9% of the
"repowise status" run`), and one with a next step leads it: see
[how measured evidence creates and orders work](../layers/PERFORMANCE.md#how-measured-evidence-creates-and-orders-work).
An agent gets the same row: `get_health(include=["performance"])` lists it
compactly (`symbol_id`, `share`, `next`, and `verify` when a benchmark
measures the function), and `get_context` on the function adds the `why` and
`driven by` parts to its `measured` line. A `get_answer` question about speed
(what is slow, what to make faster, where the time goes, what to look at when
profiling it) leads with the top three
rows, with or without a model, and the generated `CLAUDE.md` / `AGENTS.md` block
says so in one line while it has evidence to lead with. A run of the program
whose time is outside repo code, or too short to rank, is that evidence too:
the answer opens with why it ranks nothing and where its time went. The `measured` line reads each workload's newest
run, so after a fix the next run closes the loop: a function it no longer
measures reads `dropped:` with the older numbers as history, never the older
rank. The rules for each field follow.

- **CLI**: `repowise evidence setup|add|status|tests`, `repowise coverage setup` and
  `repowise perf check`.
- **REST**: `GET /api/repos/{repo_id}/evidence/tests`.
- **Python**: `repowise.core.evidence.add.ingest_evidence` for a server that receives
  the file, and `render_connect_evidence` for the agent prompt.
- **Performance findings**: the static findings evidence sits beside, in
  [PERFORMANCE.md](../layers/PERFORMANCE.md).

### Measured rows

`repowise health`, the Production page and its REST view show one
row per ranked function, built by `repowise.core.evidence.action_row`. It leads
with the `next_step` from what the run measured inside the function (the same
rule as the `functions` route), then the callers that drove it, the
measurement, the function's own owner and last change, its tests and one
`verify` command. Each row names where every field it holds came from in
`sources`.

#### Run note

An entry-point, load-test or production run with under 10%
of its time in repo code itself (`note`) says faster code of its own moves
it little and names where the time is instead, when waits or libraries hold
at least 25% of it: waits (fewer round-trips and queries, batched or
cached) or libraries (call them less); otherwise the time no bucket names
(start-up, imports, frames outside indexed code, and for a `load_test` or
`production` run, server threads idling between requests that the idle
thread rules above did not leave out). On fourteen
real profiles, runs bound by a database, a framework or imports sat at
0.01% to 5.7%, and the lowest run whose own code held its cost at 16.7%.

#### No calls recorded

A run that stored no call inside or into any
function it measured (one stored before calls were recorded, or a
`repowise-evidence-v1` file without `inside` and `drivers`) says so in
`note`: its rows get no next step and no verdict, and a profile taken with
the `repowise evidence setup` recipe records them. One function with calls
clears it. A run that both notes fit reads them in one `note`, joined by
`; `.

#### Changed since

A function a run measured at a cost its ranked rows
reach, whose body changed after the run, leaves the ranked rows (its
evidence is stale). The run names up to 3 of them in `changed_since`
(`symbol_id`, `share`), so they are not dropped without a word, and
`repowise health` prints `changed since this run, so not ranked: ...: run
the workload again to measure them`. A function another run measured fresh
is ranked there instead and not named here. A production run whose waits
note fires points at the production statements and routes when they are stored.

#### Newer run that ranks nothing

When a workload's newest run ranks no
function and an older run of it still does, the older run's rows are
listed and the run names the newer one in `newer_run`: its commit, the day
it ran (`measured_on` in `get_health` and `get_answer`, `measured_at` in
the REST view; left out, or null, when the run stored no measurement time,
since the day it was added is not the day it ran), why it ranks nothing (`ahead_of_index`, `not_ranked`,
`stale`) and, for `not_ranked`, the run's `note` when one is known (most of
its time outside repo code, or too few samples to rank). The rows then read
as the older run's, not the program's current state.

#### Why nothing ranks

With no ranked row, the status (`stale`,
`ahead_of_index`, `needs_update`, `not_ranked`) is read from the runs of a
class that may lead a speed answer (entry point, load test, production)
when one is stored (a partly mapped run decides nothing), else from every
run, and the `note` beside `not_ranked` comes from the same runs. Stale
unit-test rows never read `stale` over a current run of the program, and a
workload whose newest run is at the indexed commit but mapped none of the
functions an older run left stale reads `not_ranked`, so that run's `note`
and the agent's speed line still reach the agent.

#### Covering function

Rows rank by self time, so a caller whose time is all
in what it calls never gets a row. A run names, in `covering` (`symbol_id`,
`share`: its inclusive share, `through`, `reason`), the production function
that holds at least 20% of it (under 90%: more is the workload's entry)
with at most a quarter of that in its own code, 90% or more of it in one
child, and that child a helper other repo functions call too (it drives
under 90% of the child's time). It must have a repo caller for at least half
its time (a function the runtime, a CLI framework or a console script calls
is an entry), a body of at least 60 tokens (not a one-line wrapper), and no
ranked row; only the outermost one on a path is named. `repowise health`
prints `start at <function>: holds 77% of the run, 0% in its own code and
98% through run_async, a helper other callers share: act here before the
rows under it, then measure the run again`. A ranked row with no step of its
own (`investigate` or `waits`) that it drives at least 90% of, caller by
caller, reads `covered` by it. Read from the costs the run already stores, so
older runs show it too. On 30 real profiles and 4 repowise runs, 7 functions
were named and a blind review judged all 7 a better first move than their
leaves; on Repowise's own `repowise health` it names the function that
rebuilt the Fix first queue on every run (77% of the run), and the rows under
it read `covered`. The walk passes through a nested function the index does
not hold (a `_do` coroutine run by `run_async(_do())`) to the function it is
written in (see `nested_def`). Ceiling: a coroutine defined on its own and
started by a shared helper (`run_async(_read_view())`) is driven by that
helper, since a sampled stack does not record where a coroutine was created,
so its row is not covered through the helper's other callers.

#### Wait owners

A wait is no function's self time, so a run blocked in a
function's subprocess, lock or sleep would rank nothing for it. Each
production function whose own waits (blocked directly below it, as its
run's `inside` names them) hold at least 25% of the run and half of its
own time takes a place after the rows ranked by self time, most waits
first. It is `ranked`, never a lead candidate, so it adds no Fix first
item, and its verdict (`waits`) or next step (for a subprocess it starts: run
one process for many inputs, or cache the output) says the time is a
wait. In a run counted in samples its share of them must reach
`evidence.rank_min_samples`. A run in a time unit (pyinstrument) must hold
`evidence.rank_min_samples` samples in all, not in its waits, since that
sampler puts a long wait in one or two samples carrying its measured
length; a shorter run ranks no wait owner, as it ranks no function
(`pre-commit run`, 27 samples, ranked `cmd_output_b` from 1). Library frames
between the function and the wait (a client's retry loop and its sleep)
pass the wait to the function. `hermes --version` (Hermes Agent, 1.8 s,
90% waits) ranked nothing. Profiled with enough samples it ranks
`version_info.py::_run_git`, 64% of the run waiting on `git`, driven by
`_git_version_info`, with the step to run one process or cache the output.

#### Driven by, along one path

When a listed caller drives 90% or more of
the function and 90% or more of the caller's own time is in it (a
wrapper, an iterator's `next`, a loader that only parses), the callers
driving that caller are named after it, walking on past each caller on
one path in turn. Drivers are stored per function, not per path, so each
share is the least of the function's time that driver can have driven
(a driver of the caller's other work alone is not named):
`driven by: hermes_yaml.py::safe_load 100% (in turn driven by plugins_manifest.py::parse_manifest_file 99% through utils/files.py::fast_safe_load)`.
A driver reached past other callers on one path names them after
`through`, so none is hidden. The JSON row carries them in `driven_through`
(`{caller: {drivers: {driver: share}, via: {driver: [callers passed]}}}`),
only on such a row, and `get_context`'s `driven by` part reads the same. A
caller that drives part of the function, or spends its time elsewhere
too, is named alone.

#### A Python constructor's callers

`Foo(...)` is an edge to the class
`Foo`, so a measured `Foo.__init__` also counts and lists the callers
that construct `Foo`, after its direct ones (`super().__init__`). A
driver reaching it that way reads
`driven by: clidriver.py::CLIOperationCaller::__init__ 100% (constructs OutputStreamFactory; in turn driven by clidriver.py::ServiceCommand::_create_command_table 100%)`
(aws-cli `aws ec2 run-instances --generate-cli-skeleton`, which builds one
factory per operation),
and the JSON row names those callers in `constructed_by`, only when it
has one.

A caller the call graph joins to the function by name alone, and that the run did not
measure either, is a guess. Guesses are listed last, `guessed_callers` counts them, and the
text says `12 callers (3 matched by name with no import or scope to confirm it)`.

#### Tests

Up to 3. With a stored per-test map that has the function's file,
they are tests that ran its lines (`tests_basis: per_test_map`; an empty list
means none did); otherwise its nearest tests on the call graph (`call_graph`).
A benchmark is never listed as a test.

#### Verify

One command, run before and after a fix. A benchmark that calls
the function or ran its lines wins (`verify_basis: benchmark`:
`go test -run '^$' -bench ...` or `pytest ... --benchmark-only`): it times the
function alone. Otherwise the workload's own rerun (`verify_basis: workload`:
`repowise perf measure` for an entry point, the load again for a load test).
The entry-point form runs the command stored with the run: the one
`evidence add --command` names, the one the `evidence setup` ingest line
passes (an entry point of a unit at the repository root), or the script a
pyinstrument Speedscope file names (`python <script> [<arg>]`, a script run with at most one argument; a `-m` or
PATH program reads the same as a name there, so it gives none). A run with
no stored command runs the name only when it reads as a command (an
interpreter, a package runner, a build tool, `repowise` or a path first, or
it passes a flag); any other name reads `-- <command that runs wiki compile>`
for the agent to fill in.
When the row's tests run under one pytest command, an entry point's
`perf measure` names it as `--check`, so a fix that changes behaviour gets
no speed verdict; a row with other tests or none gets no `--check`.
A unit-test run has neither, except in a `get_answer` reply to a question
that names it: its run then verifies with `perf measure` over its own
command (stored, or its name when that reads as one), where a failing test
fails the measure.

#### Slower

In `get_health`, a row a slower comparison names says so
(`slower`: its own measure that got worse and the commits that changed it).

#### Verdict

Whether to act on the row, read over its whole run (so the
limit that shows it never changes it), for an entry-point, load-test or
production run whose profile recorded what is inside its functions.
`act` when a rule names its next step. Otherwise a `reason` in plain words
and one of: `covered` (a covering function, above, drives at least 90% of
it: act there first, then measure this row again), `waits` (its
time is blocked waiting or, in a load-test or production run, finishes and
sends the response; a caller whose time is mostly in such a helper
inherits it, naming the helper, when its name names that one helper and
the caller drives at least 90% of the helper's time), `expected` (the time is the work:
the framework's request chain, decoding the run's input once, a matcher's
own regular expression, a package metadata scan that finds plugins) or
`investigate` (no rule names what the time is: its own code, no callee
holding half of it, a callee no rule reads, a database write with no batch
rule, a database read nothing shows repeating, a template engine statting its files at each render, a module import
inside the function, `runtime.cgocall` time the profile cannot split, a
C or C++ row). `investigate` never claims nothing can be done.
`repowise health` prints a row that does not act with its verdict line
(`waits: 72% of its time is in end, which finishes and sends the response`),
and `get_health` adds it as `verdict`, with `via` naming the other row.

### Answers

In `get_answer`, a question with clear speed intent (slow, faster,
hot path or loop, bottleneck, latency, throughput, CPU or wall time, takes too
long, optimize, expensive or costly statements, queries, loops or functions,
queries that take the most time) leads with a `measured` block of up to 3 rows from the
entry-point, load-test, production route and statement runs, each in its
`get_health` form in that order (a run's rows by share), the row of a route
the question writes (`GET /api/v1/products`, read as the join reads routes)
first (when no row is for it, `measured` is `{asked_route, more}` alone and
`answer` opens with that clause: `` `GET /api/recipes` joined no handler (no
route the index read matches it), so no measured row is known to be under it``, or that
several handlers serve it, its handler is inline, it joined none when its
window was stored, no stored route window holds it, or it joined a handler
whose row is not among the rows read; two routes at most, the rest counted.
The run's other rows never stand in for the route; a `scope` that leaves its
handler out keeps the scope's rows, the clause ending "so the rows are the
scope's"), then only the rows that route's handler drives (at least half of a
row's time over the run's stored caller paths, or a tenth or more of a row
whose self time under the handler is a tenth or more of the handler's time, such as
an ORM event listener every statement runs: where the route's time
goes), with the production statement rows its requests send (a function's
when the handler is that function or drives it, a relationship's when a
template line it drives reads through to that relationship's lazy load)
and a function it names; without a route, a function it names, then a file it names kept among the 3, with the runs
they came from (`verify`, and the run `note` when repo code barely explains
its time). `answer` opens with the rows by name and share; on a route
question it then says how much of the route's time those rows explain
(``In profile run `385719d7`, named rows explain about 48% of this route's
handler time; other functions under it hold about 35% more.``, or, when
those hold under 5% and 5% or more is left, ``...; the rest is not
attributed to a function named here.``; the run named as the rows name it):
the handler's self time plus the self time of each listed row the handler
drives whole, then the self time of every other function the run stores
that the handler drives whole (ranked or not; down measured callers that
each drove all of a function's time, hop by hop, a template line's
driver read as its row), over the handler's time
with callees, all read from the stored costs of one profile run of the
route window's workload (the run the listed rows come from, or with none
listed the one profile run of that workload; a run that counts calls, or
a body changed since the run, gives no share). Nothing is said when that is
not sound (more than one route asked, several handlers, or a route asked that its windows did not
serve, or served that were not asked, a profile of another workload, rows
from several runs or from a statement window, a row the handler does not
drive whole, or no cost the run stores for the handler). An HTTP verb
written before a path, and that path, are not read as symbol names, and a verify step on a
file retrieval only guessed, or on another function of the top row's file, points at
the top row's function instead. When the newest
entry-point, load-test or production run ranks nothing and says why (most of
its time outside repo code, or too few samples), `measured` is
`{status: not_ranked, note}` and `answer` opens with the note's first sentence,
`Stored runtime evidence for <workload>: <why it ranks nothing>.`, so an I/O- or library-bound program reads "the time
is in libraries: calling them less moves it" instead of best-guess files. A question
that names a stored profile workload (its whole name or command, `hermes status`,
also as its installed program runs a script (`openclaw config get` for
`node openclaw.mjs config get`), never a plain word such as `python`, or failing that a test file or directory
its command runs, by path or by file name) and
writes no route is answered from that workload's runs alone, unit-test runs
included: another workload's row never leads it. The words naming the workload
name no function or file (`openclaw` keeps no `openclaw.mjs` row in), and its
unit-test run says how to verify (`perf measure` over its command). When the named workload ranks
nothing, its own run's note leads, and without one no rows are given. Unit-test runs still never lead an unscoped question. A `scope` keeps
the rows under it. Words that also name other things stay out: `hotspot`
(churn), `profile`, `fast`, `performance` on its own, `optimizer`, a
hyphenated name (`faster-whisper`), the slow query log, and latency or
throughput naming a metric, config or chart. On 914 agent questions with no speed intent, 3 were
routed. Read per call, never cached.

### Error groups

Every surface reads each error workload's newest run. With no error run stored,
all of them are unchanged.

- `get_answer`: a question about production failures ("what fails in
  production", "why does `GET /api/users/42` return 500") leads with up to 3
  groups in `errors`, with the tests that cover the function each was raised
  in.
- `get_context`: an `errors` line on a function or file a group was raised
  in, or whose route it handles. `include=["errors"]` lists the groups.
- `get_health(include=["errors"])`: the groups, most users first.
  `include=["errors", "suspects"]` adds the changes to read for each one.
- `GET /api/repos/{id}/evidence/errors`: the same groups over REST, each
  with the tests of the function it was raised in (`tests`, `tests_basis`, as
  a measured row names them).
- Dashboard: the Production errors list on the Production page, each group
  with its events, users, route, release, the function it was raised in and
  its tests, and a prompt that hands the group to an agent.
- Agent files: one line pointing at `get_context(include=["errors"])`.
- Events: a [new error group](#new-error-groups) is recorded once as a
  `new_error_group` event for the `event-sink` plugins. It names the function,
  the route, the counts and the workload, never the message or the request
  ([`repowise events`](../reference/CLI_REFERENCE.md#repowise-events)).

### Agent files

The generated `CLAUDE.md` / `AGENTS.md` block adds one
speed-work line pointing at `get_answer` while a stored run ranks a function,
or the newest run of the program ranks none and says why (outside repo code,
too few samples).
`repowise evidence add` refreshes the block after it stores a run, in the
agent files setup already wrote. It never creates one, so a repository
whose setup wrote no agent file gets none from a run.

### Change risk

`get_change_risk` and the `repowise risk` table and JSON carry a
`measured` block only when the change edits a function an entry-point,
load-test or production run ranks, or a benchmark with stored results measures.
Each function comes with the same one `verify` command as its measured row.
Function level only, and it never moves the score
(`repowise.core.evidence.change_measured`).

## In CI

`repowise evidence setup --write` writes a CI file with one job per unit: its tests
with coverage and JUnit XML, on pull requests and pushes to the default branch, the
report and test results kept as artifacts. <!-- repowise-drift-ignore -->
`.github/workflows/repowise-evidence.yml`, or `.gitlab/repowise-evidence.yml`
(include it from `.gitlab-ci.yml`) for a GitLab repository; `--ci` picks one. A
different file already at that path is left alone and the command exits `1`.
`repowise perf check` gates a change on allocations per operation from stored
benchmark results, and names the commits since the baseline that changed what a
regressed benchmark ran; time never gates. The other gates: [Repowise in CI](../start/CI.md).

## `evidence status`

```bash
repowise evidence status
repowise evidence status --format json
repowise evidence status --compare
```

One line per workload (kind, name, environment), the newest run of each: its
kind, class and environment, freshness against the indexed commit (`current`,
`stale` or `unknown`), the commit, how many entries were stored, how much of
the run went to production repo code itself, to waits and to libraries, and
`(partial)` when flagged. The JSON form carries them as `repo_self_share`,
`wait_share` and `library_share` (`null` for a run stored before they were
recorded: add the profile again). The JSON form adds
`runs_stored` per kind and, per run, the tool, value kind, unit, `ingested_at`,
unit counts (`total`, `matched`, `skipped`, `outside_repo`, `truncated`) and
skip reasons. An unknown value reads as unknown, never 0. A profile run that
ranks no function gets a second line, `Ranks no function: ...`, and `unranked`
in the JSON, with the reason `evidence add` gave (most time outside repo code,
or too few samples to rank).

`--compare` adds what got slower: each workload's newest run (pooled with other
runs of the same commit) against a band of up to 5 earlier runs at other commits.
Against 3 or more earlier runs a benchmark is slower when its median is past the
band's own spread and at least 25% worse (10% when two or more runs of the new
commit pool their samples), with no sample overlapping the band's; against fewer
it only looks slower, to confirm with `repowise perf measure`. Allocations per op
and statements per query scope are exact: any growth over every band run is
slower. A CPU profile compares each production function's self seconds, and a
test run the seconds of the tests every run has (suites of 60 s or more), against 3
or more earlier runs; a benchmark profile never compares. A slower workload names
the commits between the band and this run that changed a function it ran (the
slower benchmark's function and the production functions it calls, up to 6
calls deep, nearest first; what the newest benchmark profile measured only when
the call graph knows no production callee of any slower benchmark; a slower
profile's functions),
from function-level blame. A commit outside what a slower benchmark calls is
never named for it, so one noisy benchmark does not blame unrelated work. Without a
checkout only the range is named. `evidence add` prints the same line for the
workload it stored, `repowise update` prints one line when a workload is slower,
and MCP `get_health(include=["performance"])` lists the lines under
`performance_measured.slower`, only when there are any.

One benchmark run of unchanged code can drift 1.4x on a busy machine, which is
why a single run needs 25%. For a comparison you can trust at every commit, run
the benchmark step twice per commit in CI and add both files under the same
workload and commit: the two runs pool their samples and the floor drops to 10% (the band's own
spread still applies when it is wider).
For Go, `-count=10` in the one run also helps: the ten repeats fold into one
result whose median, minimum and maximum the overlap check reads.

```bash
for i in 1 2; do
  go test '-run=^$' -bench . -benchmem -count=5 ./... > bench-$i.txt
  repowise evidence add bench-$i.txt --workload "go bench" --class benchmark --commit $(git rev-parse HEAD)
done
```

## `evidence tests`

```bash
repowise evidence tests
repowise evidence tests --limit 50 --format json
```

Which groups of tests make the suite slow, and the slowest tests, from the
JUnit XML timings `evidence add` stored: the newest run of each test workload
as `evidence status` picks it (the newest environment when a workload ran in
several), each test at its longest duration across them. A test flagged
`first_in_class` may carry fixture time its whole class or module shares.

The first line says where to start and what it saves. A suite under a minute,
or one where no group of tests runs 5 s over the rest, gets that one line and
no list (`cost.verdict` is `small_suite` or `small_excess`). Otherwise the
output gives how concentrated the time is (the slowest tenth of the tests and
their share), the duration histogram, and up to 3 groups:

```
Start with the 29 tests that run persistence/database.py and 3 more files: they take 39.2 s more
than the rest's pace (55% of the suite), 15 of them through fixture indexed (tests/unit/evidence/test_add.py:48).
  1. 29 tests at 1.44 s each vs 0.09 s: +39.2 s (55%)
     inside the 161 tests that run registry/plugins.py
     fixture: indexed (tests/unit/evidence/test_add.py:48), asked for by 15 of them and no other timed test
```

A group is the tests that run the same production files, from a stored
per-test coverage map (`repowise coverage add` with per-test contexts); file
origin is `code_origin`'s, so test helpers never form one. Its excess is its
test count times the gap between its mean duration and the other tests' mean,
over files at least 3 and at most 90% of the timed tests run: a file nearly
every test runs (one the test setup imports) separates nothing. The file with
the most excess and every file the same tests run form the group, and its
tests leave the ranking before the next group is picked, so groups never share
a test. When a narrower group inside it carries two thirds of that excess, the
narrower one is reported, with the larger group it sits inside (`within`).
A group names its fixture when at least a quarter of its tests ask for it by
name and at least half of the timed tests asking for it are in the group, read
from the fixture requests the index resolved for pytest. Without a per-test
map the verdict is `no_test_map`: the concentration only, and `command` says
how to record one. With nothing stored, `status` is `no_test_timings` and
`command` is `repowise evidence setup`, which prints how each unit's tests
write JUnit XML. Timing orders tests and groups; it never gates. The same
answer is served at `GET /api/repos/{repo_id}/evidence/tests`.

## What is stored

Evidence lives in the local index (`evidence_runs` and one table per kind:
`evidence_symbol_costs`, `evidence_benchmark_results`, `evidence_test_timings`,
`evidence_query_counts`, `evidence_route_latency`, `evidence_statement_stats`,
`evidence_error_groups`).

| Stored | Never stored |
|---|---|
| Per run: workload name, class, environment, tool name and version, commit, dirty flag, checkout root, entry counts by outcome, skip reasons, up to 10 repo-relative paths that did not map, total and explained value, the repo-self, wait and library values | Raw stacks or samples |
| Per function: symbol id, start line, self and inclusive value, sample counts, call count when a tracer gave one | Frames outside the checkout, labels, environment variables, command lines |
| Per benchmark: its name, unit, `lower_is_better` and the statistics the tool gave | Machine details, benchmark parameters, `extra_info` |
| Per test: test id, test file, duration, outcome | |
| Per query site: scope, digest of the normalized statement, counts | Statement text |
| Per route: method, route template, counts, p50, p95, total time | Requested URLs, query strings |
| Per statement: its id, the text cut short with every value masked, calls, total and mean time, rows | Literal values, comments |
| Per production run: its window and the commits deployed in it | |
| Per error group: its key and fingerprint, type, handled, level, status, events and users, first and last seen, the sample's event id, commit, method and route template, the route's handler, the function it was raised in (or why none) and up to 30 frames as `{symbol_id, reason, depth, chain}` | Messages, users, request data, URLs, locals, breadcrumbs, raw stacks |

Entry paths are repo-relative; the checkout root is stored as given, and not
at all for a source batch of entries stored where there is no checkout. Retention is by kind: each workload and environment
keeps its newest `history_runs` runs, and the kind keeps `max_runs` overall,
oldest first, though every workload always keeps its newest run.

## Measured accuracy

- An entry joins exactly or not at all: a profile frame needs its line inside an
  indexed function and a second signal that agrees, and nothing is matched by path
  suffix (a JVM frame, which names a class and no file, is placed on the one
  indexed file its package and class name spell; a .NET frame on the one
  indexed `.cs` file whose namespaces and types spell its type). What does not join is counted by reason, and a value that was not
  measured is unknown, never zero.
- A profile or query-count run where more than half the entries did not map is
  refused unless `--allow-partial`.
- A profile of one process misses the processes it starts; profile each one and
  add the files together.
- Test timing includes fixtures, so it orders tests and files and never gates.
  Benchmark time per operation is not exact; allocations and bytes per operation are.
- Evidence is never re-mapped onto newer code: a run from another commit joins
  only functions whose body is the same at the indexed commit, and the rest of
  it is counted as `changed_since_profile`.
- Measured, with 0 wrong joins on each gate. Route latency joins its handler
  on 3,061 of 3,066 routes. Java frames join 100% of innermost repository
  frames (gson under JFR). C and C++ put 97.7% to 98.4% of repository time on
  the exact function (3 pprof profiles). 8 of the top 10 production statements
  by total time join their issuing function (one `pg_stat_statements` export).
  Profiles added at another commit of the same repository (9 commit pairs, 5
  repositories, 1 to 1,037 commits apart) join 903 rows with 0 wrong, where a
  join that ignores the profile's commit gets 190 of 937 wrong. The answer key
  is the same profile added to an index at its own commit.
- Next steps are graded blind on 30 profiles in 5 languages, split into
  development and held-out repositories before any rule changed. Judges rate
  43 of 43 right, 4 of 4 on the held-out repositories, and every verdict short
  of fully correct goes to a second judge.
- `perf measure --base-dir` is gated on a working laptop with other jobs
  running, 20 sessions per case on a 0.67 s command. Unchanged code reads
  `noise` 20 of 20, a planted 1.3x slowdown reads `slower` 20 of 20, and
  `exit 0` reads `too_cheap` 3 of 3, with 0 false verdicts.
- Fixes on Repowise's own code, each measured with paired `perf measure`
  rounds and an A/A control: `repowise health` 11.3 s to 6.6 s (8 rounds), and
  a storage walk in `repowise status` 118-241 ms to 3 ms per walk. On our own
  production database, the query holding 53% of database time went from 244 ms
  to 41 ms on the same `EXPLAIN ANALYZE`, with the same rows on every input
  checked.

## Extending runtime evidence

### Adding a format

Input formats register on the `profile-format` seam. A format is a sniffer over
the file's first bytes plus one reader: `read` returns a profile run (frames
and weighted stacks) that the shared converter joins, or `to_v1` returns a v1
document of another kind, such as benchmark results. A plugin registers one
from its `register()`:

```python
from repowise.core.evidence.profile_formats import ProfileFormat, profile_formats

profile_formats.register("myprof", ProfileFormat(sniff=my_sniff, read=my_read))
```

Detection takes the first format that claims the file, built-in formats first,
and `--input-format myprof` picks it by name. Entry points, testing and
publishing: [PLUGINS.md](../reference/PLUGINS.md#seams).

A service that holds measurements (a database's statement statistics, a
continuous profiler) registers on the `evidence-source` seam instead: it
fetches runs for a window from a cursor, with credentials the host keeps, and
each run is stored exactly as a file of the same entries would be. See
[Writing an evidence source](../reference/PLUGINS_REFERENCE.md#writing-an-evidence-source).

Every flag: [CLI_REFERENCE.md](../reference/CLI_REFERENCE.md#repowise-evidence).

### Adding a language

A profile joins frames of a language only once the frame resolver has a join
for it, and a unit gets test timings only once its stack names a JUnit report.
The recipe for both, with the fixtures and the acceptance bar:
[runtime-evidence-languages.md](runtime-evidence-languages.md).

## Measured evidence in the performance queue

User guide: [PERFORMANCE.md](../layers/PERFORMANCE.md#how-measured-evidence-creates-and-orders-work).

Only a *leading* run counts: the newest run of an entry point, load test or
production workload. A unit-test run says what the tests cost, not the
product. It never creates or keeps work, and it confirms or orders a static
cause only as `measured_in_tests` (its loop owner ranked above the lead bar in
a unit-test run), when neither a leading run nor growing query counts confirm
it. A benchmark profile gives each benchmark about the same time, so a
function's share of it tracks how many benchmarks target it. It creates,
keeps, confirms and orders nothing, and nor does a tracer's run (cProfile
gives an order, no share) or a stale one.

**1. A measured function becomes work.** A function a leading run measured
above the lead bar, with no static cause inside it, becomes a measured
hotspot. Its title is "Speed up `<function>`", its first step is the row's
next step, its why is what the run measured inside the function, its gain is
its self share of the run (`up to 13% of the "repowise status" run`), its
facts name the callers that drove the time, and its verify block holds the
row's tests and its verify command. The lead bar is a share of the run that
clears `evidence.lead_min_share` and `evidence.lead_min_lower_bound`, or a
rank in `evidence.lead_min_runs` runs, each the run of its workload that
decides its measured line (the newest run that ranks any function, unless
that run had uncommitted changes or was capped and does not hold the
function). A module body's import-time row never becomes an item.

**2. A measured hotspot with a next step leads Fix first.** Of several, the
largest self share leads and the others follow by self share. Each goes ahead
of every static item, and ahead of a measured item with no step only when its
run measured it larger. Without a next step (an `investigate` verdict) the
item's one step is what its run says the time is, or "Profile it to find the
repeated work" when the run says nothing more. The web list shows it as "Look
first". It is listed by value and never lifted, since on the labelled corpus
half of those rows had no fix to make. `repowise health`, the web UI and the
REST queue label it `investigate` instead of a `now` tier. It is not counted
as due and does not become a Do next action. The agent surfaces (`get_health`'s
Fix first, performance list and counts, and `get_overview`'s Do next) carry
only the measured hotspots that have a next step, and the generated CLAUDE.md
and AGENTS.md list none. With no such hotspot, a database loop cause a
production statement row confirmed with its N+1 step leads instead, the
largest share of its window's statement time first. With one, those causes
follow the hotspots that have a step, ahead of static items. `evidence add`
rebuilds the causes as soon as it stores a profile, a query count or a
statement window. A measured hotspot whose function issues statements a
production window joined to it adds their share of that window's statement
time as a `database time` fact. Its place and gain stay its profile's.

**3. Evidence confirms a static cause.** A cause carries `confirmed` when
`query_count` evidence shows its query counts grow with the items, or
`measured` when a leading run measured its loop owner above the lead bar, or
when a production statement window counted the loop's per-item statement (the
`statement_per_item` step on the cause's own database loop, which then carries
that row, its step first and the next window as its verify). A function that
is only ranked confirms nothing. The `queries` facet reads the newest complete
`query_count` run of each workload at the cause's loop owner and along its
call path. Sizes are compared only within one run and one scope kind (tests or
requests). `grows` means the larger of two item counts issued more statements
(confirmed). `flat` means at least two item counts issued the same count
(counter-evidence). `ran` is anything else and confirms nothing. Telling
`grows` from `flat` needs the scope's `items` in the evidence document.

**4. Evidence keeps a measured cause in the queue.** It overrides `cold_path`
and `cold_role`. When a leading run ranks a cause's loop owner among its
costliest functions, the cause stays in the queue and its `measured` facet
names that workload. Such a cause is still never the one Fix first, Do next
or the queue's lead name.

**5. Evidence orders the queue.** Confirmed causes first, then causes a
leading workload measured, then the rest in their static order. A cause with
flat query counts, and a cause measured against its cold name, stay among the
rest. Each queue row's `runtime_evidence` is `confirmed`, `measured` (with the
workload, and `basis: measured_in_tests` when only a unit-test run ranks it),
`counter_evidence`, `ran`, or `not_exercised` with the leading workloads that
ran and never reached it. A function a run sampled too rarely to rank reads as
not exercised. The marks reflect the evidence stored when the causes were last
built (an index, an update, or an `evidence add`).

**Counting causes.** Every headline counts causes in the three scopes of the Production page: `now`
(the default queue, worth fixing now), `production` (every open production
cause) and `all`, plus `per_10k_loc`. The generated CLAUDE.md and AGENTS.md,
`get_health` `kpis`, `repowise health`, `repowise status`, the Overview card and
the Code Health page lead with `now`, and count `investigate` hotspots apart
(`0 causes worth fixing now · 3 to investigate`). The map's performance lens
colours a file by its causes in the default queue.

**Counting an `investigate` hotspot.** A measured hotspot with no next step is
not in `now`. `repowise health`, the Overview card and the Code Health page
count it apart (`0 causes worth fixing now · 3 to investigate`), and the
summary's `investigate` field holds that count when it is not 0. Its stored
state is `investigate`, so the default queue leaves it out as `no_strategy`
while Fix first lists it. The Production page lists it under All production,
marked "Needs investigation", with no fix offered, and the REST queue's
`scopes.investigate` and the row's `investigate` say so. `production` and
`all` count it. The agent surfaces leave it out, so their counts carry no
`investigate`.
