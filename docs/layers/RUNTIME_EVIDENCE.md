# Runtime Evidence

Runtime evidence is what a real run of your code showed, such as a CPU profile,
benchmark results, test timings or per-test query counts. `repowise evidence add` reads one
run from a file, joins every entry to a function of the index and stores it with
where it came from (the commit, the checkout, the workload and its class) and
what did not map.

- **What it is:** facts about this repository's own functions, from runs you or
  your agent already make. Each profile or query-count row names one indexed
  function at the commit that was measured. A benchmark or test row names its
  function when it links and is kept as a series when it does not.
- **What it is not:** a profiler or a benchmark runner. Repowise runs your code
  only on a command you hand it. `perf profile -- <command>` runs it once under
  the profiler its language takes and stores the profile, and `perf measure`
  times it. Otherwise `evidence setup` prints the commands, you or your agent
  run them, and `evidence add` reads the file they wrote.
- **What it never guesses:** an entry that does not join exactly is skipped and
  counted by reason, and a value that was not measured is unknown, never zero.

Repowise already holds the call graph, git and fix history, owners, which tests
cover which code and the static performance findings. Evidence adds what a run
measured, and the two together answer three questions no profiler answers on
its own. What to fix, why, and how to check it. Which measured code a change
touches. What got slower, and which commit did it.

Every rule behind these answers is in
[architecture/runtime-evidence.md](../architecture/runtime-evidence.md).

## Quick start

Five commands take a repository from nothing measured to a checked fix.

```bash
repowise evidence setup                          # 1. what to run here, per build unit
repowise perf profile -- mytool build            # 2. profile one real run and store it
repowise health                                  # 3. the measured rows, inside Fix first
# 4. fix what the first row names
repowise perf measure --against before -- mytool build   # 5. faster, slower or noise
```

1. **`repowise evidence setup`** prints, for each build unit, the coverage
   command and the runtime targets (entry points first, then benchmarks, then
   the unit-test suite) with the exact profiler and ingest lines. It runs
   nothing. Its `next_call` is the sequence to run next. On a repository with
   no index, `next_call` starts with `repowise init --yes --no-prose`, which
   needs no API key.
2. **`repowise perf profile -- <command>`** runs a command you already use once
   under the profiler its language takes, stores the profile, prints the run's
   measured rows and saves a `perf measure` baseline named `before`. Add
   `--check "<tests>"` to record the tests the fix must keep passing.
3. **Ask.** `repowise health` lists the measured rows inside Fix first. An agent
   asks `get_answer` "what is slow in `mytool build`?" and gets the top rows
   first, with or without a model.
4. **Fix first.** A measured function with a next step leads the
   [Fix first](PERFORMANCE.md#how-measured-evidence-creates-and-orders-work)
   queue, ahead of every static finding.
5. **`repowise perf measure --against before -- <command>`** times the command
   again and gives a verdict (`faster`, `slower`, `noise`, `too_cheap`, or
   `behaviour_changed` when the check fails).

### Let your agent connect it

Paste this prompt into your coding agent, from the repository root. It runs
`evidence setup`, follows its `next_call` steps until there is nothing left to
collect, and reports what is stored. The commands always come from `setup`, so
the prompt is the same for every stack.

```text
Connect runtime evidence to Repowise for this repository. From the repository root, run `repowise evidence setup --format json`. It prints, for each build unit, how to collect coverage and, where it can, profiles, and a `next_call`: the steps to run next, each with the directory (`cwd`) it runs in and any environment variables (`env`) it sets. Run those steps in order, exactly as printed, without changing their flags. If a step fails, read the error, fix the cause (a missing tool or dependency) and run the step again. When the steps are done, run `repowise evidence setup --format json` again and follow the new `next_call`. Stop when `next_call` is null or repeats what you already did. A step or runtime target with `<args>` in it (`next_call.optional` names the targets) is yours to finish: replace `<args>` with arguments that exercise real work, in the command and in its `ingest` line's workload (for a CLI `app`: `build --release`, and the workload `app build`), then run both. If the program cannot run here, run the steps of `next_call.fallback` instead, when it has one. A `next_call` whose `purpose` asks for what only I have (a token, an account's names) waits for me: ask me once, never make a value up, and skip it if I give none. Then tell me what `repowise evidence status` reports, and the `reason` setup gave or why you stopped.
```

Workloads already measured at HEAD are not asked for again, so rerunning
`setup` after each step comes to an end. `next_call` is then `null` and
`reason` says why. Only a run of the program (an entry point, a load test or
production) leads a speed answer, so `setup` asks for one first.

### Profile a server

A server runs until it is stopped. Start it under `perf profile`, send it
representative requests, then press Ctrl-C (or send SIGTERM). The profiler
writes its profile and the run is stored as it stands, as a `load_test` unless
`--class` says otherwise. `--duration 60` stops it after 60 seconds, so an
agent can start it, send requests, and read the rows when it ends.

```bash
repowise perf profile --duration 60 -- gunicorn app:app
```

`evidence setup` prints this for you. A FastAPI or Starlette app built at
module level is served under uvicorn and the profiler. A WSGI app (a Flask app
built at module level, or the `app` or `application` a `wsgi.py` builds, such
as Django's `get_wsgi_application()`) is served by gunicorn under `repowise perf
profile --duration 60 --profiler py-spy`, which stores the run itself.
`--duration` runs on Linux and macOS. On Windows, stop the run with Ctrl-C.

### Recipes per stack

`perf profile` picks the profiler from the command. A missing profiler is named
with its install line, and nothing is installed.

| Stack | Command to hand `perf profile` | Profiler it runs | Also read by `evidence add` |
|---|---|---|---|
| Python | `python script.py`, `python -m mod`, a console script, `pytest ...`, `gunicorn app:app` | pyinstrument in process for scripts, modules and console scripts, py-spy for other Python commands and every-thread runs | Speedscope, collapsed stacks, pstats, pytest-benchmark JSON |
| Node | `node app.js`, `node script.ts` on Node 22.18 or later | `node --cpu-prof` | `.cpuprofile`, bundles through their source maps, Vitest benchmark JSON |
| Bun | `bun script.ts` | `bun --cpu-prof` | `.cpuprofile` |
| Go | `go test ./pkg` (a benchmark or test) | `go test -cpuprofile` | pprof, `go test -bench` output, `go test -json` |
| C# / .NET | `dotnet <bin>/<app>.dll <args>` | `dotnet-trace collect` (Speedscope). For a server, attach with the line `setup` prints | Speedscope from `dotnet-trace` |
| C / C++ | `./build/app <args>`, a Linux binary the checkout built with `-g` and `-fno-omit-frame-pointer` | gperftools `libprofiler.so`, symbolized by `pprof -proto` | pprof, collapsed stacks, Google Benchmark JSON |
| JVM (Java, Kotlin) | `java -cp <classpath> <MainClass> ...` | async-profiler when `asprof` is on `PATH`, else JDK Flight Recorder | `jfr print` text, async-profiler collapsed stacks |
| Rust | `cargo run`, `cargo test`, `cargo bench`, a binary under `target/` | Linux `perf record` | pprof (pprof-rs), collapsed stacks, Criterion estimates |

Maven and Gradle builds get a Flight Recorder recipe from `evidence setup`,
which the agent finishes. Any stack can also hand `evidence add` a file its own
profiler, benchmark runner or test runner wrote (hyperfine JSON, JUnit XML and
the formats above). The full list is in
[kinds and input formats](../architecture/runtime-evidence.md#kinds-and-input-formats).

When a run starts worker processes, profile each one and pass every file to one
`evidence add`. They merge into one run.

```bash
repowise evidence add parent.json worker-1.json worker-2.json --workload "build" --class entry_point --commit $(git rev-parse HEAD)
```

A profile recorded where the code ran from another directory (a container's
`/app`, a deploy's `/srv/api`) joins with that directory as `--runtime-root`.
Frames are read under it and placed on the checkout's files. A frame outside
it never joins.

```bash
repowise evidence add api.pprof --workload "api" --class load_test --runtime-root /app --commit $(git rev-parse HEAD)
```

A continuous profiler's merged profile is a pprof file too. From Pyroscope,
`profilecli` writes one for a service and a time range:

```bash
profilecli query profile --url "$PYROSCOPE_URL" --query '{service_name="api"}' \
  --profile-type process_cpu:cpu:nanoseconds:cpu:nanoseconds \
  --from now-1h --to now --output=pprof=api.pprof
repowise evidence add api.pprof --workload "api" --class load_test --runtime-root /app --commit <deployed sha>
```

A profile added by hand is stored under the `--class` you give it, never as
`production`: only a connected source stores a production profile.

Git Bash on Windows rewrites a POSIX path argument such as `/app` into a path
under the Git install (`C:/Program Files/Git/app`), so every frame reads
`outside_root`. Run the command as `MSYS_NO_PATHCONV=1 repowise evidence add ...`,
or from PowerShell or cmd.

## Reading the results

### A measured row

`repowise health` lists, for each workload's newest run, the functions that cost
the most, each as one row. It opens with the next step, then what the run measured
inside the function, the callers that drove it, the measurement with its owner
and last change, the tests that ran it and one command to run before and after
the fix.

```text
Measured (entry_point "repowise status" at 3f9c2b7, 0 days old: repo code itself 41%, waits 12%, libraries 38% of 700 samples)
  1. packages/cli/status_cmd.py::_index_storage_bytes
     next: walk with os.scandir and use each entry's is_file() and stat(), which reuse the directory read, instead of a Path.is_file or stat per path
     why: 96% of it is filesystem metadata calls during a directory walk (57% is_file, 25% select_recursive, 15% stat): a stat per entry
     driven by: status_cmd.py::_workspace_rows 100%
     self with libraries 9% of the run (7% to 11%) · with callees 12% · 63 samples · 2 callers · owner Ada · last changed 2026-10-03 (abcdef1, #42) · test that ran it tests/unit/cli/test_status_storage.py::test_sums
     verify: repowise perf measure --save before --check "pytest tests/unit/cli/test_status_storage.py::test_sums" -- repowise status before the change, then --against before after it
```

| Line | What it says |
|---|---|
| header | The workload, its class, the commit measured, its age, and where the run's time went (repo code itself, waits, libraries) |
| `next` | What to change, read from the callee family that holds at least half of the function's time |
| `why` | What that time is, from the run's own frames |
| `driven by` | The callers that drove the time, with their share |
| measurement | Self share of the run with its 95% interval, inclusive share, samples, owner, last change and the tests that ran it |
| `verify` | One command to run before and after the fix. A benchmark of the function wins over a rerun of the workload |

Functions rank by self time, waits excluded. A wait, a library call and an
import each land on the function that made them, so the row names code you can
change.

### Verdicts

A row with no next step carries a verdict and a plain reason.

| Verdict | Meaning | What to do |
|---|---|---|
| `act` | A rule names the next step | Make the change in `next`, then run `verify` |
| `covered` | A caller holds this row's time through one shared helper | Act at that caller first, then measure this row again |
| `waits` | The time is blocked waiting, or finishes and sends the response | Fewer round-trips, batched or cached |
| `expected` | The time is the work (the framework's request chain, decoding the input once) | Leave it |
| `investigate` | No rule names what the time is | Read the function with the row's `why` beside it |

`repowise health` labels an `investigate` row as such in Fix first, at the
place its value puts it. The rules for each verdict and next step are in
[next-step rules](../architecture/runtime-evidence.md#next-step) and
[verdict](../architecture/runtime-evidence.md#verdict).

### When a run ranks nothing

A run whose time is outside repo code, or too short to rank, says so instead of
guessing. `evidence add` prints a "Ranks no function" line with the reason and
where the time went. A run with under 10% of its time in repo code itself names
where to look instead (waits or libraries). A short CLI run under pyinstrument
is sampled again every 1 ms so it ranks. Every answer states only what the
evidence holds. Test groups are listed for a suite of a minute or more, ranked
functions come from runs of the program (a benchmark profile ranks none), a
regression is named only past the band's own noise, a `why` needs a dominant
callee, and an owner or last change comes from function-level blame (never the
file's owner instead).

### When a change touches measured code

`repowise risk` and MCP `get_change_risk` add a `measured` block when the change
edits a function an entry-point, load-test or production run ranks, or that a
stored benchmark measures, with the one command that checks it:

```text
This change edits 1 measured function: run each verify before and after it and compare.
  context.go::getMapFromFormData (benchmark): go test -run '^$' -bench '^BenchmarkGetMapFromFormData$' -count 5 .
```

It names functions, never a file that merely holds one, and it never moves the
risk score.

### Checking that a fix made it faster

`repowise perf measure` times the workload before and after the fix and gives a
verdict of `faster`, `slower`, `noise`, or `too_cheap` when a run is under twice what
an empty shell takes to start. It runs in two forms.

| Form | When | How it decides |
|---|---|---|
| `--base-dir ../main -- <command>` | A base checkout sits beside the head | Paired rounds of base, head and an A/A control, a change called only past the band the control measured |
| `--save before`, then `--against before` | Two sessions on one checkout | A CPU probe timed before every run sets the band, at least 5% |

`--check "<tests>"` runs a behaviour check on each side first. When the head
fails it, the verdict is `behaviour_changed` and nothing is timed. The exact
rules are in [`perf measure`](../architecture/runtime-evidence.md#perf-measure).

### What got slower, and which commit did it

`repowise evidence status --compare` sets each workload's newest run against a
band of earlier runs and names the commits in between that changed a function
the slower workload ran:

```text
"go bench .": 1 benchmark slower than the band of 5 earlier runs (BenchmarkOneRouteParam 1.30x (48.1 ns/op to 62.3 ns/op)); changed in a1b2c3d..f6a7b8c: tree.go::node::getValue in d4e5f6a "tree: walk params once" (#812).
```

For a test suite, `repowise evidence tests` then says which group of tests
holds the time and the fixture they share:

```text
Start with the 29 tests that run persistence/database.py and 3 more files: they take 39.2 s more
than the rest's pace (55% of the suite), 15 of them through fixture indexed (tests/unit/evidence/test_add.py:48).
```

`evidence add` prints the comparison line for the workload it stored,
`repowise update` prints it when a workload is slower, and `get_health` lists
it under `performance_measured.slower`. For a benchmark comparison you can
trust at every commit, run the benchmark step twice per commit in CI and add
both files under the same workload and commit. The band rules are in
[`evidence status`](../architecture/runtime-evidence.md#evidence-status) and
[`evidence tests`](../architecture/runtime-evidence.md#evidence-tests).

## Production inputs

Production runs carry real traffic. They are stored as `production`, so
`evidence add` takes no `--class` for them, and `--commit` names the commit
deployed while the counters ran. Without it the run is stored with "deployed
commit unknown" and its rows never rank against code changed since.

### Route latency

A Spring Boot service with Actuator and Micrometer's Prometheus registry
already times every request by the route template Spring matched. One scrape
is the file:

```bash
curl -s http://localhost:8080/actuator/prometheus > routes.prom
repowise evidence add routes.prom --workload "prod api" --commit <deployed sha>
```

A service instrumented with OpenTelemetry reads the same way: its Prometheus
exporter (or the Collector's `prometheus` exporter) writes the HTTP server
duration histogram, `http_server_request_duration_seconds` by `http_route`
(or `http_server_duration` from instrumentation before semantic conventions
1.21). Scrape it as it is:

```bash
curl -s http://localhost:9464/metrics > routes.prom
repowise evidence add routes.prom --workload "prod api" --commit <deployed sha>
```

Only the `http_route` label names a route, never the URL requested. A scrape
that holds several services (a Collector serving many) is refused: scrape one
service's endpoint.

Scrape right after the load, or from a fresh process, since the counters run
since the service started. Any other stack writes the same rows as a
[`repowise-evidence-v1`](../architecture/runtime-evidence.md#the-repowise-evidence-v1-document)
`route_latency` document. Each route row joins the handler that serves it, read
from the routes the index stores for Flask, Django and DRF, FastAPI, Express,
Next.js and Spring ([routes per framework](../architecture/runtime-evidence.md#routes-per-framework)).
Ask `get_answer` about one route (`what is slow in GET /api/v1/products?`) and
it answers with the rows that route's handler drives.

### Database statements

A Postgres database's statement statistics are one SELECT away, run by whoever
may read the database, with no connector:

```bash
psql "$DATABASE_URL" --csv -c "select now() as captured_at, queryid, query, calls,
  total_exec_time, mean_exec_time, rows, stats_since from pg_stat_statements" > statements.csv
repowise evidence add statements.csv --workload "prod db" --commit <deployed sha>
```

Every value in the statement text is masked before it is stored. Each statement
joins the function that issues it, read from the statement sites the index
stores for SQLAlchemy, Django, PostgREST clients, Prisma, TypeORM, and literal SQL in
Python, Go and Java ([statement sites](../architecture/runtime-evidence.md#statement-sites)).
A statement sent once per item of a loop the code shows gets an N+1 step and
enters Fix first with its batch as the first step.

To store one window at a time instead of everything since the last reset,
install the [`repowise-postgres`](../../plugins/repowise-postgres/) plugin and
give it a read-only role's URL:

```bash
repowise plugins add postgres
repowise config set-secret REPOWISE_PLUGIN_POSTGRES_URL   # paste the URL when asked
repowise sources sync --source postgres
```

Each later sync (by hand, from cron, or at the end of `repowise update`) stores
what ran since the one before. Its README has the role to create and every
setting.

### Continuous profilers

A continuous profiler already holds production CPU time per function. Any of
them that exports a merged profile as pprof works with no plugin:

- **Pyroscope** (Grafana Pyroscope, Grafana Cloud Profiles): `profilecli query profile --output=pprof=<file>`, as below.
- **Parca and Polar Signals Cloud**: download the merged profile of a query as pprof from the UI.
- **Google Cloud Profiler**: the Download button on the profiler page saves the
  selected profiles as gzipped pprof, which `evidence add` reads as it is.

One window by hand, with the commit that was deployed while it ran:

```bash
profilecli query profile --profile-type=process_cpu:cpu:nanoseconds:cpu:nanoseconds \
  --query='{service_name="api"}' --from=2026-12-09T09:00:00Z --to=2026-12-09T10:00:00Z \
  --output=pprof=api.pprof
repowise evidence add api.pprof --workload "pyroscope:api" --class load_test \
  --environment production --window 2026-12-09T09:00:00Z/2026-12-09T10:00:00Z \
  --commit <deployed sha> --runtime-root /app
```

`profilecli` reads the server from `PROFILECLI_URL` (Grafana Cloud also needs
`PROFILECLI_USERNAME` and `PROFILECLI_PASSWORD`, a tenant `PROFILECLI_TENANT_ID`).
Pass `--runtime-root` when the service ran from another directory than the
checkout, a container's `/app`. A file added by hand is a `load_test` run,
which ranks functions as a production run does.

To store every window as `production`, with its window and deployed commit
on each row, let repowise fetch it. `production` comes from a source you
install, never from `--class`, so save this as `pyroscope_source.py`:

```python
"""Pyroscope as an evidence source: each sync stores the merged CPU profile since the last one."""

import os
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from repowise.core.evidence.sources import SourceBatch, SourceNotDue, SourceRefused, evidence_sources

SERVICE = os.environ.get("PYROSCOPE_SERVICE", "api")
PROFILE_TYPE = "process_cpu:cpu:nanoseconds:cpu:nanoseconds"


class PyroscopeSource:
    name = f"pyroscope-{SERVICE}"  # one source, and one cursor, per service
    kinds = ("profile",)
    settings = ()  # profilecli reads PROFILECLI_URL and its credentials itself

    def fetch(self, request):
        if not os.environ.get("DEPLOYED_SHA"):
            raise SourceRefused("set DEPLOYED_SHA to the full commit SHA deployed")
        until = datetime.now(UTC).replace(microsecond=0)
        since = datetime.fromisoformat(request.cursor) if request.cursor else until - timedelta(hours=1)
        if until - since < timedelta(minutes=15):
            raise SourceNotDue("windows are 15 minutes or more", due_at=since + timedelta(minutes=15))
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp, "window.pprof")
            subprocess.run(
                ["profilecli", "query", "profile", f"--profile-type={PROFILE_TYPE}",
                 f'--query={{service_name="{SERVICE}"}}',
                 f"--from={since.isoformat()}", f"--to={until.isoformat()}",
                 f"--output=pprof={out}"],
                check=True,
            )
            data = out.read_bytes()
        yield SourceBatch(
            kind="profile", workload=f"pyroscope:{SERVICE}", workload_class="production",
            commit=os.environ["DEPLOYED_SHA"], measured_at=until, window=(since, until),
            data=data, format="pprof", runtime_root=os.environ.get("RUNTIME_ROOT"),
            next_cursor=until.isoformat(),
        )


def register():
    evidence_sources.register(PyroscopeSource.name, PyroscopeSource())
```

Then load it as a plugin and sync, by hand or from cron:

```bash
export REPOWISE_PLUGINS=pyroscope_source PYTHONPATH=/path/to/its/folder
export PYROSCOPE_SERVICE=api DEPLOYED_SHA=<deployed sha> RUNTIME_ROOT=/app
repowise sources sync --source pyroscope-api
```

Each sync stores the window since the last one, and `repowise update` syncs it
too while the variables are set. A window is stored against `DEPLOYED_SHA`, so
keep it to one deploy: if the service labels its profiles with the commit it
runs (Pyroscope's `service_git_ref`), add that label to the query, and
otherwise sync right before each deploy, then set the new `DEPLOYED_SHA`.
Run it once per service, each with its own `PYROSCOPE_SERVICE` and cursor. For wall time, change
the profile type to the service's wall-clock one: the pprof reader takes CPU
and wall time samples, not allocations. Writing your own source for another
profiler follows
[Writing an evidence source](../reference/PLUGINS_REFERENCE.md#writing-an-evidence-source).

### Production errors

Each error group your error tracker holds for a window is one entry of an
`error_event` document: its type, how many events and users it had in the
window, and the stack of one sample event with that event's release and route.
`evidence add` stores the run and names, for each group, the function the error
was raised in, the route's handler and every repository frame on the stack.

```bash
repowise evidence add errors.json --environment production
repowise evidence status
# sentry:sentry.io/acme/api (errors, production): 41 groups over 11-29..12-06, 33 placed on a function.
```

The file can be what the tracker gives you, read as it is:

- one Sentry event's JSON (the event page's JSON link, or the API's latest
  event of an issue), several of them, or the export the `repowise-sentry`
  plugin writes;
- OpenTelemetry traces or logs as OTLP/JSON, which the Collector's `file`
  exporter writes. Exceptions recorded on spans and logged with their
  `exception.*` attributes are read; each service is its own workload
  (`otel:<service.name>`).
- any other error tracker's grouped errors (Datadog Error Tracking, Rollbar,
  New Relic, Honeybadger, Bugsnag, Application Insights, Google Cloud Error
  Reporting) in the `errors-export` format a plugin writes: the tracker's
  issues for one project or service and window, each with one sample stack,
  structured frames or the stack text as the runtime printed it. Each project
  is its own workload (`<provider>:<instance>/<scope>`). The format is the
  contract for writing such a plugin, see
  [Runtime evidence](../architecture/runtime-evidence.md).

`--workload` is optional for a file that names one service (an
OpenTelemetry `service.name`, a `repowise-sentry` export's or an
`errors-export`'s project): the run is
stored under that name (`otel:api`, `sentry:sentry.io/acme/api`). A file that
names several needs `--workload` with one of them, and a Sentry event's JSON,
which names none, needs it too.

When the code ran from another directory than the checkout (a container's
`/app`), pass it as `--runtime-root /app`. Set the SDK's release (or
OpenTelemetry's `service.version`) to the full commit SHA, so each sample is
checked at the commit that ran.

C and C++ crashes reported by sentry-native are read the same way, with three
settings:

- Upload the build's debug files before it ships
  (`sentry-cli debug-files upload ./build`), so Sentry gives each frame its
  file, line and function. A crash Sentry could not symbolicate places nothing.
- Set the release to the commit SHA: `SENTRY_RELEASE=$(git rev-parse HEAD)`
  in the environment, or `sentry_options_set_release(options, "<sha>")`.
- Pass the source root the build compiled from as `--runtime-root` (the path
  the debug info names, such as `/src/game`).

The crash's signal (`SIGSEGV`, `SIGABRT`) is its type. Frames in the C and C++
runtimes and in system headers (libc, libstdc++, `ntdll.dll`, `/usr/include`)
are passed over, so a crash inside `strlen` or `std::vector::at` names the
repository function that called it. A lambda reads as the function it is
written in, an inlined template as itself. Two kinds of frame place nothing:
a frame with no file in any other module, and every frame Sentry recovered by
scanning the stack. Sentry marks native frames in-app only through the
project's stack trace rules. With no rules, each frame's file decides.

C# frames are placed by the file and line the portable PDB gives them (the
default build), so ship the `.pdb` files with the app and pass the directory
it was built in as `--runtime-root`. Set `SENTRY_RELEASE` to the commit SHA:
with none, the .NET SDK reports `<assembly>@<version>`, which places nothing.
A lambda, local function or async method reads as the method it is written
in. A handler written inline in top-level statements and a property getter
place nothing. A Kotlin class declared in a file of another name (`TaxRules`
in `Rules.kt`) is found by the file its frame names.

These were measured on real apps with planted faults, reported by the real
SDKs: 0 wrong functions and 0 wrong frames, and no frame placed when the
release was unset, another commit, or not a SHA.

| Language | Sources measured |
|---|---|
| Python (Flask, FastAPI, Django) | Sentry, OpenTelemetry traces and logs |
| Java (Spring MVC), Kotlin (Spring Boot) | Sentry, OpenTelemetry traces and logs |
| C# (ASP.NET Core) | Sentry, OpenTelemetry traces and logs |
| Go (gin) | OpenTelemetry traces |
| C and C++ | sentry-native |

Counts and the stack are two claims. `count` and `users` are the group's
totals over the window. The frames, release and route come from the one sample
event, and only that sample's frames are joined, at that sample's commit:

- The function an error was raised in is the innermost repository frame of
  the exception that was reported. Library, vendored and generated frames are
  passed over. When that frame does not join, the group names no function and
  says why. The frame above it is never taken instead.
- Each frame joins only when the sample's release is the full commit SHA and
  git can read that commit here. Set the SDK's `release` to the deployed
  commit (`release=$(git rev-parse HEAD)`, one line per SDK below). A sample
  with no commit, or one this checkout has not fetched, places no frame.
- A file that changed between the sample's commit and the indexed commit
  joins nothing.
- A route joins its handler only as an exact template, as route latency does.
  In a repository of several services, the handler must also sit in a
  service the sample's joined frames ran in, so a route two services share
  never names the other one's handler.

Exception messages, users, request data and URLs are never stored. A window
with no errors stores an empty run, so "no errors over this window" is a fact.
A run states the window it covers. At most 30 frames per stack (repository
frames first) and 500 groups per run (most users, then most events, first) are
joined. Cut frames are counted as `frames_truncated` and cut groups as
truncated. A file whose every group was refused (a message where the type
belongs, a malformed stack) is not stored, so it never reads as a quiet window.

Where the groups show up (each reads every error workload's newest run):

- `get_answer`: a question about production failures ("what fails in
  production", "why does `GET /api/users/42` return 500", "what does
  `parse_invoice` throw") leads with up to 3 groups in `errors`, with the tests
  that cover the function each was raised in. A route, path, function or type
  the question names must match a group, or nothing is added.
- `get_context`: an `errors` line on a function or file a group was raised
  in, or whose route it handles; `include=["errors"]` lists the groups.
- `get_health(include=["errors"])`: the groups, most users first;
  `include=["errors", "suspects"]` adds the changes to read for each one.
- `GET /api/repos/{id}/evidence/errors`: the same groups over REST, each
  with the tests of the function it was raised in (`tests`, `tests_basis`, as
  a measured row names them).
- Dashboard: the Production page, a Production errors list under the
  production route windows: each group's type, its window's events and users,
  the sample's route and release, the function it was raised in (or why none
  is named) and its tests, with a prompt that hands the group to an agent.
- The agent instruction files gain one line pointing at
  `get_context(include=["errors"])` once an error run is stored, rewritten by
  the `evidence add` or `sources sync` that stores it.

With no error run stored, every one of these is unchanged.

<img src="../../.github/assets/evidence/production-errors-answer.webp" alt="An excerpt of a get_answer reply to what failed in production on GET /api/v1/snapshot: it leads with the stored groups, the first a JSONDecodeError raised in _CurrentSnapshotCache.get with its route, handler, release and the repository functions on its stack" width="100%" />

<img src="../../.github/assets/evidence/production-errors-table.webp" alt="The Production errors list: one Sentry workload with 60 groups, all placed on a function, each row giving the error type, its events, route and the function it was raised in, with its test count and handler where known" width="100%" />

A group is **new** when the newest run of its workload and environment holds
it and no earlier stored run of that workload and environment does. Only an
unhandled group at error or fatal level, with at least 5 events or 2 users,
and placed on the function it was raised in counts. The first run of a
workload and environment is a baseline, so nothing in it is new. A
fingerprint version change re-keys every fingerprint group, so the first run
at a new version is a baseline for those groups too. A group is remembered as
far back as stored runs go (`history_runs`), and a group the tracker says it
first saw before the oldest stored run is never new. When an earlier run
kept only its first 500 groups, a group is new only if the tracker says it
first saw it after that run started. Alerts read this one rule
(`crud.new_error_groups`).

#### Connect your error tracker

When production code declares a Sentry SDK or an OpenTelemetry SDK and no error
run is stored, `repowise evidence setup` prints how to connect it (under
`errors` in `--format json`), and `repowise next` lists it as the
"Connect production errors from Sentry" setup step (rule `plugin_suggested`,
`plugin: "sentry"`), whether or not profiles are on disk. Both start at the
first step left: `repowise plugins add sentry`, the settings still missing, or
the first sync. The offer leaves
once an error run is stored. A manifest counts only when its folder holds production
code, so a test fixture's or an example's does not, and neither does a dev
dependency or a `requirements-test.txt`. Read from `pyproject.toml` and `requirements*.txt`,
`package.json`, `go.mod`, Maven and Gradle builds, `.csproj`, `Cargo.toml`,
`Gemfile`, `composer.json` and CMake's `find_package(sentry)`.
OpenTelemetry's API-only packages (`opentelemetry-api`, `@opentelemetry/api`,
`go.opentelemetry.io/otel`) do not count, since a library declares them and
they send nothing by themselves.

Sentry, through the `repowise-sentry` plugin:

```bash
repowise plugins add sentry
repowise config set plugins.sentry.org acme
repowise config set plugins.sentry.projects api
repowise config set plugins.sentry.runtime_root /app
# an internal-integration token with org:read, project:read, event:read
repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN
repowise sources sync --source sentry
```

The runtime root is the directory the deployed app's code lives in (a
container's `/app`). Leave it out when the app runs from the checkout itself;
set elsewhere and left out, groups name no function (`outside_root`).

On the EU region or a self-hosted Sentry, also set
`REPOWISE_PLUGIN_SENTRY_BASE_URL` (`https://de.sentry.io` or the instance's URL)
in the environment that runs repowise. It says where the token is sent, so it is
never read from `.repowise/.env`.

An agent running this step from `evidence setup` asks you once for the
organization and project slugs and to save the token yourself with
`repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN` in your own
terminal. It never asks for the token in the chat and never makes one up, and
it checks that the SDK's release is set to the deployed commit (below).

With no token, any event's JSON (the event page's JSON link) works offline:
`repowise evidence add event.json --workload api --runtime-root /app`.

OpenTelemetry, through the Collector's `file` exporter (add `file` to the
exporters the traces pipeline already lists), then
`repowise evidence add traces.json --runtime-root /app`:

```yaml
exporters:
  file:
    path: ./traces.json
service:
  pipelines:
    traces: {exporters: [file]}
```

Traces already stored in Grafana Tempo read the same way. Find the failing
traces with a TraceQL search, save each one's trace-by-id response on its own
line, and add the file:

```bash
curl -sG "$TEMPO_URL/api/search" --data-urlencode 'q={ status = error }' --data-urlencode 'limit=50' \
  | jq -r '.traces[].traceID' \
  | while read -r id; do curl -sf "$TEMPO_URL/api/traces/$id" && echo; done > traces.json
repowise evidence add traces.json --runtime-root /app
```

Both `/api/traces/<id>` and `/api/v2/traces/<id>` responses are read. Tempo
keeps the traces it sampled, so a group's count is the events in the file, not
every request that failed.

Set the release to the deployed commit, so each sample is checked at the code
that ran. Groups whose sample has no commit are counted as `release_unknown`
and place no frame:

| SDK | Release set to the commit |
|---|---|
| Python | `sentry_sdk.init(release=sha)`, or `SENTRY_RELEASE=$(git rev-parse HEAD)` in the environment |
| Node | `Sentry.init({ release: sha })`, or `SENTRY_RELEASE` in the environment |
| Browser JavaScript | `Sentry.init({ release: sha })`, with the SHA written in at build time |
| Go | `sentry.Init(sentry.ClientOptions{Release: sha})`, or `SENTRY_RELEASE` |
| Java and Kotlin | `options.setRelease(sha)`, `sentry.release` in `sentry.properties`, or `SENTRY_RELEASE`. Set it explicitly: unset, Spring Boot takes the commit from `git.properties`, which names the commit the jar was built from, not always the one deployed |
| .NET | `options.Release = sha`, or `SENTRY_RELEASE` |
| Rust | `ClientOptions { release: Some(sha.into()), .. }`, or `SENTRY_RELEASE` |
| C and C++ (sentry-native) | `sentry_options_set_release(options, sha)`, or `SENTRY_RELEASE` |
| OpenTelemetry | `OTEL_RESOURCE_ATTRIBUTES=vcs.ref.head.revision=$(git rev-parse HEAD)` |

### Other services

A service that already holds measurements (a database's statement statistics,
a continuous profiler) connects through a plugin instead of a file, as
[Writing an evidence source](../reference/PLUGINS_REFERENCE.md#writing-an-evidence-source)
describes.
Its runs are stored exactly as a file of the same entries would be.

## Tuning

The `evidence:` block of `.repowise/config.yaml`:

| Key | Default | What it does |
|---|---|---|
| `max_file_mb` | `20` | Largest file read. A bigger one is refused before it is read. `jfr print` text, which repeats every frame of every sample, may be four times this, and a dotnet-trace speedscope export ten times |
| `max_symbols_per_run` | `1500` | Most functions stored from one profile, costliest self time first. The rest are counted as truncated |
| `max_rows_per_run` | `30000` | Most benchmark, test or query rows stored from one run |
| `history_runs` | `20` | Runs kept per workload and environment, per kind |
| `max_runs` | `50` | Runs kept per kind across all workloads |
| `errors.max_workloads` | `20` | Production error workloads (a project or service, per environment) stored. A run of one more is not stored |
| `rank_top_n` | `10` | A measured function is ranked when it is among this many production functions with the most self time in its run |
| `rank_min_samples` | `30` | Fewest self samples a function needs to be ranked. A run that counts no samples ranks by order alone |
| `lead_min_share` | `0.025` | Self share of the run a ranked function needs to count as a measured cost from one run |
| `lead_min_lower_bound` | `0.02` | Lower bound of the 95% interval on that share a lead candidate needs from one run |
| `lead_min_runs` | `2` | Independent leading runs that must rank a function for it to become a lead candidate without the share rule |

The full reference is in [CONFIG.md](../reference/CONFIG.md#the-evidence-block).

### In CI

`repowise evidence setup --write` writes a CI file with one job per unit. Each
job runs the unit's tests with coverage and JUnit XML on pull requests and pushes
to the default branch, and keeps the report and test results as artifacts. The
file is <!-- repowise-drift-ignore -->
`.github/workflows/repowise-evidence.yml`, or `.gitlab/repowise-evidence.yml`
(include it from `.gitlab-ci.yml`) for a GitLab repository, and `--ci` picks
one. A different file already at that path is left alone and the command exits
`1`. `repowise perf check` gates a change on allocations per operation from
stored benchmark results and names the commits since the baseline that changed
what a regressed benchmark ran. Time never gates. The other gates are in
[Repowise in CI](../start/CI.md).

## Accuracy

Every join is exact, with 0 wrong joins on each gate.

| Measure | Result |
|---|---|
| Route latency to its handler | 3,061 of 3,066 routes |
| Java frames (gson under JFR) | 100% of innermost repository frames |
| C and C++ time on the exact function | 97.7% to 98.4% (3 pprof profiles) |
| Top 10 production statements by total time | 8 join their issuing function |
| Profiles added at another commit (9 commit pairs, 5 repositories) | 903 rows, 0 wrong |
| Next steps, graded blind on 30 profiles in 5 languages | 43 of 43 right, 4 of 4 on held-out repositories |
| `perf measure --base-dir` on a busy laptop | unchanged code `noise` 20 of 20, a planted 1.3x slowdown `slower` 20 of 20 |

Fixes on Repowise's own code, found this way and checked with paired rounds,
took `repowise health` from 11.3 s to 6.6 s and a storage walk in
`repowise status` from 118-241 ms to 3 ms. Method and samples are in
[measured accuracy](../architecture/runtime-evidence.md#measured-accuracy).

## Where it shows up

| Surface | What it gives |
|---|---|
| CLI | `repowise evidence setup\|add\|status\|tests`, `repowise perf profile\|measure\|check`, `repowise coverage setup`, and the measured rows in `repowise health` |
| MCP | `get_answer` leads speed questions with up to 3 measured rows, and production failure questions with up to 3 error groups. `get_health(include=["performance"])` lists measured rows under `performance_measured`, `get_health(include=["errors"])` the error groups. `get_context` adds a `measured` line to a function and an `errors` line where a group was raised. `get_change_risk` adds the `measured` block |
| Dashboard | The Production page, with the measured rows beside the static findings, and production error groups once an error run is stored |
| Agent files | The generated `CLAUDE.md` / `AGENTS.md` block points speed work at `get_answer` while a stored run ranks a function, and production errors at `get_context(targets=["<file>"], include=["errors"])` once an error run is stored |
| REST | The measured view, `GET /api/repos/{repo_id}/evidence/tests` and `GET /api/repos/{repo_id}/evidence/errors` |
| Dead code | A finding whose code a production, entry-point or load-test profile, or a production error's stack, saw run is never deletion-ready and drops to the low tier ([details](DEAD_CODE.md#code-a-run-saw)) |

Fields of each MCP row:
[MCP_RESPONSE_FIELDS.md](../reference/MCP_RESPONSE_FIELDS.md#performance).
The rules for every surface:
[where each answer shows up](../architecture/runtime-evidence.md#where-each-answer-shows-up).

## See also

- [architecture/runtime-evidence.md](../architecture/runtime-evidence.md): every
  input format, the join rules, the time split, next-step and verdict rules,
  statement sites, routes, storage and the measured accuracy
- [architecture/runtime-evidence-languages.md](../architecture/runtime-evidence-languages.md):
  adding a language to the frame join and the test-timing recipe
- [CLI_REFERENCE.md](../reference/CLI_REFERENCE.md#repowise-evidence): every
  `evidence` flag, and [`perf profile`](../reference/CLI_REFERENCE.md#repowise-perf-profile----command)
  and [`perf measure`](../reference/CLI_REFERENCE.md#repowise-perf-measure----command)
- [INTELLIGENCE_LAYERS.md](INTELLIGENCE_LAYERS.md): every layer at a glance
- [PERFORMANCE.md](PERFORMANCE.md): the static performance findings
- [TEST_INTELLIGENCE.md](TEST_INTELLIGENCE.md): coverage reports and the per-test map
- [LANGUAGE_SUPPORT.md](LANGUAGE_SUPPORT.md#runtime-evidence): coverage and profile support per language
