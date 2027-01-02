"""Whole runs of installers and plan tools, through the engine.

A failed run is printed in full, since the reason is often in lines no pattern
knows. A good run is shortened, and says only what its output said.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.distill import distill_output
from repowise.core.distill.store import OmissionStore

_REFRESH = "\n".join(
    f"aws_subnet.private[{i}]: Refreshing state... [id=subnet-0a1b2c3d4e5f6{i:02}]"
    for i in range(20)
)
_DEPRECATED = "\n".join(
    f"npm warn deprecated left-pad-{i}@1.0.{i}: This module is no longer supported"
    for i in range(20)
)
_DOWNLOADS = "\n".join(
    f"Collecting package-{i}==2.{i}.0 (from -r requirements.txt (line {i}))\n"
    f"  Downloading package_{i}-2.{i}.0-py3-none-any.whl.metadata (4.{i} kB)"
    for i in range(20)
)
_SATISFIED = "\n".join(
    f"Requirement already satisfied: package-{i} in /venv/lib/python3.12/site-packages (2.{i}.0)"
    for i in range(20)
)

#: name -> (command, exit code, what came before, what says why it failed)
FAILED: dict[str, tuple[str, int, str, str]] = {
    "terraform plan, unboxed error": (
        "terraform plan -no-color",
        1,
        _REFRESH,
        """
Error: Unsupported argument

  on main.tf line 12, in resource "aws_instance" "web":
  12:   amii = "ami-123"

An argument named "amii" is not expected here. Did you mean "ami"?""",
    ),
    "terraform plan, partial plan then a boxed error": (
        "terraform plan",
        1,
        _REFRESH,
        """
Planned action only partial, as the plan failed. Terraform planned these:

  # aws_instance.web will be created
  + resource "aws_instance" "web" {
      + ami = "ami-123"
    }

Plan: 1 to add, 0 to change, 0 to destroy.
╷
│ Error: Invalid index
│
│   on main.tf line 31, in resource "aws_eip" "nat":
│   31:   subnet_id = aws_subnet.public[count.index].id
│     ├────────────────
│     │ aws_subnet.public is tuple with 2 elements
│     │ count.index is 2
│
│ The given key does not identify an element in this collection value.
╵""",
    ),
    "terraform plan, killed while it waits": (
        "terraform plan",
        124,
        _REFRESH,
        """data.external.token: Reading...
data.external.token: Still reading... [10m0s elapsed]""",
    ),
    "terraform apply through a script": (
        "./deploy.sh",
        1,
        _REFRESH + "\nTerraform will perform the following actions:",
        """
  # aws_instance.web will be created
  + resource "aws_instance" "web" {
      + ami = "ami-123"
    }

Plan: 1 to add, 0 to change, 0 to destroy.
aws_instance.web: Creating...

Error: creating EC2 Instance: InvalidAMIID.NotFound

  with aws_instance.web,
  on main.tf line 10, in resource "aws_instance" "web":
  10: resource "aws_instance" "web" {

The image id '[ami-123]' does not exist""",
    ),
    "helm upgrade --dry-run, nil pointer": (
        "helm upgrade web ./chart --dry-run --debug",
        1,
        "history.go:56: [debug] getting history for release web",
        """upgrade.go:164: [debug] preparing upgrade for web
Error: UPGRADE FAILED: template: web/templates/ingress.yaml:14:22:
  executing "web/templates/ingress.yaml" at <.Values.ingress.tls.secretName>:
    nil pointer evaluating interface {}.secretName
helm.go:84: [debug] template: web/templates/ingress.yaml:14:22
  executing "web/templates/ingress.yaml" at <.Values.ingress.tls.secretName>:
    nil pointer evaluating interface {}.secretName
UPGRADE FAILED""",
    ),
    "helm diff, forbidden update": (
        "helm diff upgrade web ./chart",
        1,
        "",
        """default, web, StatefulSet (apps) has changed:
  spec:
-   serviceName: web
+   serviceName: web-headless
    replicas: 3
    updateStrategy:
      type: RollingUpdate
Forbidden: updates to statefulset spec for fields other than 'replicas' are forbidden
Error: plugin "diff" exited with error""",
    ),
    "npm ci, only warnings": ("npm ci", 1, _DEPRECATED, ""),
    "npm install, a peer conflict": (
        "npm install",
        1,
        _DEPRECATED,
        """npm warn ERESOLVE overriding peer dependency
npm warn While resolving: react-dates@21.8.0
npm warn Found: react@18.2.0
npm error code ERESOLVE
npm error ERESOLVE unable to resolve dependency tree
npm error
npm error Found: react@18.2.0
npm error node_modules/react
npm error   react@"^18.2.0" from the root project
npm error
npm error Could not resolve dependency:
npm error peer react@"^16.14.0" from react-dates@21.8.0""",
    ),
    "pip, a source build that fails": (
        "pip install -r requirements.txt",
        1,
        _DOWNLOADS,
        """Collecting psycopg2==2.9.9
  Using cached psycopg2-2.9.9.tar.gz (384 kB)
  Preparing metadata (setup.py): started
  Preparing metadata (setup.py): finished with status 'error'
  error: subprocess-exited-with-error

  × python setup.py egg_info did not run successfully.
  │ exit code: 1
  ╰─> [3 lines of output]
      running egg_info

      pg_config executable not found.
      [end of output]

  note: This error originates from a subprocess, and is likely not a problem with pip.

[notice] A new release of pip is available: 24.0 -> 25.1""",
    ),
    "pip with a global option, a version conflict": (
        "pip --no-input install -r requirements.txt",
        1,
        _DOWNLOADS,
        """ERROR: Cannot install urllib3==1.24.3 because these package versions have conflicting dependencies.

The conflict is caused by:
    The user requested urllib3==1.24.3
"""
        + "\n".join(f"    botocore 1.33.{i} depends on urllib3<2.1 and >=1.25.4" for i in range(13))
        + """

To fix this you could try to:
1. loosen the range of package versions you've specified""",
    ),
    "uv sync, the wrong Python": (
        "uv sync",
        1,
        "",
        """Using Python 3.8.18 environment at: .venv
Resolved 41 packages in 312ms
  × No solution found when resolving dependencies:
  ╰─▶ Because the current Python version (3.8.18) does not satisfy Python>=3.10
      and numpy==2.1.0 depends on Python>=3.10, we can conclude that numpy==2.1.0
      cannot be used.
      And because your project depends on numpy==2.1.0, we can conclude that
      your project's requirements are unsatisfiable.""",
    ),
    "pnpm, an outdated lockfile": (
        "pnpm install --frozen-lockfile",
        1,
        "Scope: all 4 workspace projects\nLockfile is up to date, resolution step is skipped",
        """ ERR_PNPM_OUTDATED_LOCKFILE  Cannot install with "frozen-lockfile"

Note that in CI environments this setting is true by default.

  Failure reason:
  specifiers in the lockfile don't match specifiers in package.json:
* 1 dependencies were added: zod@^3.23.8

npm warn config ignoring workspace config""",
    ),
    "yarn, a lockfile that would change": (
        "yarn install --immutable",
        1,
        "➤ YN0000: · Yarn 4.5.0\n➤ YN0000: ┌ Resolution step\n➤ YN0000: └ Completed in 0s 412ms",
        """➤ YN0000: ┌ Post-resolution validation
➤ YN0028: │ @@ -4012,7 +4012,7 @@
➤ YN0028: │ -    zod: "npm:^3.22.0"
➤ YN0028: │ +    zod: "npm:^3.23.8"
➤ YN0028: │ The lockfile would have been modified by this install, which is explicitly forbidden.
➤ YN0000: └ Completed""",
    ),
    "cargo install, a missing system library": (
        "cargo install diesel_cli",
        101,
        "\n".join(f"   Compiling crate-{i} v1.0.{i}" for i in range(20)),
        """error: linking with `cc` failed: exit status: 1
  |
  = note: "cc" "-m64" "/tmp/rustcXYZ/symbols.o"
  = note: /usr/bin/ld: cannot find -lpq: No such file or directory
          collect2: error: ld returned 1 exit status


error: could not compile `diesel_cli` (bin "diesel") due to 1 previous error""",
    ),
}

_RESOURCES = "\n\n".join(
    f"""  # aws_instance.web[{i}] will be updated in-place
  ~ resource "aws_instance" "web" {{
        id            = "i-0a1b2c3d4e5f6{i:02}"
      ~ instance_type = "t3.micro" -> "t3.small"
      ~ tags          = {{
          + "env" = "prod"
        }}
        # (28 unchanged attributes hidden)
    }}"""
    for i in range(10)
)

#: name -> (command, output, the whole text that is left, without the marker)
GOOD: dict[str, tuple[str, str, str]] = {
    "terraform plan": (
        "terraform plan",
        f"""{_REFRESH}

Terraform used the selected providers to generate the following execution
plan. Resource actions are indicated with the following symbols:
  ~ update in-place

Terraform will perform the following actions:

{_RESOURCES}

Plan: 0 to add, 10 to change, 0 to destroy.

Changes to Outputs:
  + url  = (known after apply)
  + head = <<-EOT
        Content-Type: text/plain

        hello
    EOT
╷
│ Warning: Argument is deprecated
│
│   on main.tf line 3, in resource "aws_instance" "web":
│    3:   vpc = true
│
│ use domain attribute instead
╵""",
        "\n".join(
            [
                "Terraform will perform the following actions:",
                *(f"  # aws_instance.web[{i}] will be updated in-place" for i in range(10)),
                "Plan: 0 to add, 10 to change, 0 to destroy.",
                "Changes to Outputs:",
                "  + url  = (known after apply)",
                "  + head = <<-EOT",
                "        Content-Type: text/plain",
                "",
                "        hello",
                "    EOT",
                "╷",
                "│ Warning: Argument is deprecated",
                "│",
                '│   on main.tf line 3, in resource "aws_instance" "web":',
                "│    3:   vpc = true",
                "│",
                "│ use domain attribute instead",
                "╵",
            ]
        ),
    ),
    "two plans from one script, the first without changes": (
        "./plan-all.sh",
        f"""{_REFRESH}

No changes. Your infrastructure matches the configuration.

Terraform has compared your real infrastructure against your configuration
and found no differences, so no changes are needed.
{_REFRESH}

Terraform will perform the following actions:

  # aws_instance.web will be destroyed
  - resource "aws_instance" "web" {{
      - ami = "ami-123" -> null
    }}

Plan: 0 to add, 0 to change, 1 to destroy.""",
        """No changes. Your infrastructure matches the configuration.
Terraform will perform the following actions:
  # aws_instance.web will be destroyed
Plan: 0 to add, 0 to change, 1 to destroy.""",
    ),
    "pip, nothing to do": (
        "pip install -r requirements.txt",
        _SATISFIED,
        "install: every listed requirement was already satisfied",
    ),
    "pip, one new package": (
        "pip install -r requirements.txt",
        _SATISFIED + "\nInstalling collected packages: flask\nSuccessfully installed flask-3.1.0",
        "Installing collected packages: flask\nSuccessfully installed flask-3.1.0",
    ),
    "npm ci": (
        "npm ci",
        f"""{_DEPRECATED}
npm warn EBADENGINE Unsupported engine {{
npm warn EBADENGINE   package: 'vite@7.0.0',
npm warn EBADENGINE   required: {{ node: '>=20.19' }},
npm warn EBADENGINE   current: {{ node: 'v18.20.4' }}
npm warn EBADENGINE }}

added 1344 packages, and audited 1345 packages in 14s

431 packages are looking for funding
  run `npm fund` for details

found 0 vulnerabilities""",
        """npm warn EBADENGINE Unsupported engine {
npm warn EBADENGINE   package: 'vite@7.0.0',
npm warn EBADENGINE   required: { node: '>=20.19' },
npm warn EBADENGINE   current: { node: 'v18.20.4' }
npm warn EBADENGINE }
added 1344 packages, and audited 1345 packages in 14s
found 0 vulnerabilities""",
    ),
    "npm install --dry-run": (
        "npm install --dry-run",
        "\n".join(f"add some-package-{i} 1.0.{i}" for i in range(40))
        + "\n\nadded 40 packages in 1s",
        "added 40 packages in 1s",
    ),
}

#: Output that is all content: name -> (command, output)
SHOWN_IN_FULL: dict[str, tuple[str, str]] = {
    "helm diff": (
        "helm diff upgrade web ./chart",
        """default, web, Deployment (apps) has changed:
  # Source: web/templates/deployment.yaml
  apiVersion: apps/v1
  kind: Deployment
  spec:
-   replicas: 1
+   replicas: 3
    template:
      spec:
        containers:
          - name: web
-           image: web:1.0
+           image: web:1.1""",
    ),
    "helm upgrade --dry-run, a manifest that mentions errors": (
        "helm upgrade web ./chart --dry-run",
        'Release "web" has been upgraded. Happy Helming!\nMANIFEST:\n---\nkind: ConfigMap\ndata:\n'
        "  nginx.conf: |\n    error_log /var/log/nginx/error.log warn;\n"
        + "\n".join(f"    location /v{i} {{ proxy_pass http://app; }}" for i in range(80)),
    ),
    "helm upgrade --dry-run, a manifest that holds Terraform code": (
        "helm upgrade web ./chart --dry-run",
        'MANIFEST:\n---\nkind: ConfigMap\ndata:\n  log: |\n'
        "    Terraform will perform the following actions:\n"
        '  main.tf: |\n    resource "aws_s3_bucket" "logs" {\n'
        + "\n".join(f'      tag_{i} = "value"' for i in range(40))
        + "\n    }",
    ),
    "an error printed inside a resource block": (
        "./deploy.sh",
        """Terraform will perform the following actions:

  # aws_instance.web will be created
  + resource "aws_instance" "web" {
      + ami = "ami-123"
Error: AccessDenied
  User: arn:aws:iam::123456789012:user/ci
  is not authorized to perform: s3:GetObject
"""
        + "\n".join(f"      + attribute_{i} = (known after apply)" for i in range(40))
        + "\n    }",
    ),
    "a second command hides the exit code of a killed plan": (
        "terraform plan; true",
        f"{_REFRESH}\ndata.external.token: Still reading... [10m0s elapsed]\nKilled",
    ),
    "an install script that could not fetch a file and went on": (
        "npm ci --foreground-scripts",
        "\n".join(f"Downloading native binary {i}: HTTP 403 Forbidden" for i in range(40))
        + "\nadded 3 packages in 1s",
    ),
    "a path that an install script prints": (
        "npm ci --foreground-scripts",
        "\n".join(f"Found plugin in /app/lib/python3.12/site-packages/p{i}" for i in range(40)),
    ),
    "pip has nothing to do, then a lock that installs nothing": (
        "./bootstrap.sh",
        _SATISFIED + "\nResolved 3 packages in 14ms",
    ),
    "only blank lines": ("pip install -q -r requirements.txt", (" " * 40 + "\n") * 40),
    "only download lines, so it is not known what changed": (
        "pip install -r requirements.txt",
        "\n".join(f"  Downloading package_{i}-2.0-py3-none-any.whl (4 kB)" for i in range(40)),
    ),
    "a pipe hides the exit code": ("npm ci 2>&1 | tail -40", _DEPRECATED),
    "a fallback hides the exit code": ("npm ci || true", _DEPRECATED + "\nadded 3 packages in 1s"),
    "an error with exit code 0": (
        "npm install",
        _DEPRECATED + "\nnpm error code ETARGET\nnpm error notarget No match for zod@99",
    ),
}


def test_blank_lines_of_a_terraform_output_value_stay(tmp_path: Path) -> None:
    command, output, _ = GOOD["terraform plan"]
    assert "text/plain\n\n        hello" in _shown(tmp_path, output, command)


def _shown(tmp_path: Path, output: str, command: str, exit_code: int = 0) -> str:
    store = OmissionStore(tmp_path / "omissions.db")
    try:
        return distill_output(output, command=command, exit_code=exit_code, store=store).text
    finally:
        store.close()


@pytest.mark.parametrize("name", FAILED)
def test_failed_run_is_shown_in_full(name: str, tmp_path: Path) -> None:
    command, exit_code, before, reason = FAILED[name]
    output = f"{before}\n{reason}"
    assert _shown(tmp_path, output, command, exit_code) == output


@pytest.mark.parametrize("name", GOOD)
def test_good_run_keeps_what_it_did(name: str, tmp_path: Path) -> None:
    command, output, expected = GOOD[name]
    text, _, marker = _shown(tmp_path, output, command).partition("\n\n[repowise#")
    assert [ln for ln in text.splitlines() if ln] == [ln for ln in expected.splitlines() if ln]
    assert marker


@pytest.mark.parametrize("name", SHOWN_IN_FULL)
def test_output_without_known_noise_is_shown_in_full(name: str, tmp_path: Path) -> None:
    command, output = SHOWN_IN_FULL[name]
    assert _shown(tmp_path, output, command) == output


@pytest.mark.parametrize("name", GOOD)
@pytest.mark.parametrize(
    ("suffix", "exit_code"), [("", 1), (" | tail -99", 0), (" || true", 0), ("; true", 0)]
)
def test_the_same_output_is_shown_in_full_when_the_run_may_have_failed(
    name: str, suffix: str, exit_code: int, tmp_path: Path
) -> None:
    command, output, _ = GOOD[name]
    assert _shown(tmp_path, output, command + suffix, exit_code) == output
