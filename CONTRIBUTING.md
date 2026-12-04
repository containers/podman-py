# podman-py Contributing Guide

Thank you in your interest in the podman-py project.  We need your help to make
it successful.

Please first read our organization-wide contributing guide:
https://github.com/podman-container-tools/community/blob/main/CONTRIBUTING.md.
It contains general guidance on issues, commits, and PRs. Below is advice
specific to the podman-py repository.

podman-py is hosted in the `containers` GitHub organization and is not yet a
formal member of the [Podman Container Tools](https://github.com/podman-container-tools)
CNCF project. Until the repository moves, that guide is used for consistency with
sibling projects; org-wide Core Maintainers do not have direct authority over
this repository until then.

You may also want to look at:

- [podman](https://github.com/podman-container-tools/podman)
- [podman Reference](https://podman.readthedocs.io/en/latest/Reference.html)

## Reporting Issues

Before reporting an issue, check our backlog of open issues to see if someone
else has already reported it. If so, feel free to add your scenario, or
additional information, to the discussion. Or simply "subscribe" to it to be
notified when it is updated.

If you find a new issue with the project we'd love to hear about it! The most
important aspect of a bug report is that it includes enough information for us
to reproduce it. So, please include as much detail as possible and try to
remove the extra stuff that doesn't really relate to the issue itself. The
easier it is for us to reproduce it, the faster it'll be fixed!

Please don't include any private/sensitive information in your issue!

## Working on an issue

To assign an issue to yourself, leave a new comment containing only `/assign`.
The command adds you as an assignee and preserves any existing assignees. It
works on issues in the upstream repository, not on pull requests or forks.

## Tools we use

- Python (see `requires-python` in [pyproject.toml](pyproject.toml) for the minimum version)
- [pre-commit](https://pre-commit.com/)
- [ruff](https://docs.astral.sh/ruff/)
- [tox](https://tox.readthedocs.io/en/latest/)

## Testing

Depending on the size of your PR we will expect at a minimum unit tests.
Code will not be merged if unit test coverage drops below 85%.
Integration tests would be required for large changes (TBD).

Run unit tests and get coverage report:

```bash
pip install tox
tox -e coverage
```

### Linux CI merge gates

[Packit](.packit.yaml) builds RPMs and runs the full Python test matrix on all
active Fedora releases. Keep the RPM build and test results for Fedora Rawhide,
CentOS Stream 10, and one stable Fedora release required in the
[GitHub merge ruleset](https://github.com/containers/podman-py/rules/5311803).
The remaining Fedora jobs still run and report their results on pull requests.

When a new Fedora release goes stable, verify its RPM build and full-matrix test
on a pull request. Then replace both required check names for the previous
stable release in the GitHub ruleset before that release reaches end of life.
Packit updates its Fedora targets automatically, while the ruleset uses the
exact check names.

#### Advanced testing

Always prefer to run `tox` directly, even when you want to run a specific test or scenario.
Instead of running `pytest` directly, you should run it through tox:

```bash
tox -e py -- podman/tests/integration/test_container_create.py -k test_container_directory_volume_mount
```

Pass pytest options after `--`.

##### Test against a specific python version

If you'd like to test against a specific `tox` environment (like a specific python version) you can do:

```bash
tox -e py12 -- podman/tests/integration/test_container_create.py -k test_container_directory_volume_mount
```

Avaliable environments are specified under `tox.envlist` in `tox.ini`

##### Test against a specific podman version

By default, our test suite uses the podman version that's found in the path, i.e., the installed binary. If you want to use a specific version, or a custom build, pass it via the env variable.

```bash
PODMAN_BINARY=/path/to/podman/bin tox -e py -- ...
```

##### Reusing pulled images across integration test runs

Integration tests each start their own Podman service with its own socket, but by default they
all share one data directory (Podman's `--root` image/container storage *and* `--runroot` runtime
state -- both must come from the same directory so Podman's runtime locks stay consistent with the
storage graph) for the lifetime of a single test invocation. This means images such as
`quay.io/libpod/alpine` are only pulled once per run instead of once per test. That directory is a
temp dir removed automatically when the test run finishes.

To reuse a warm image cache across multiple separate test invocations (e.g. repeated local runs
of `tox -e py` while iterating), point `PODMAN_PY_TEST_DATA` at a directory you manage
yourself; it will not be deleted automatically:

```bash
PODMAN_PY_TEST_DATA=$HOME/.cache/podman-py-test-data tox -e py -- ...
```

If you need to remove that directory manually, note that Podman marks each pulled image layer's
`diff` directory read-only (`0555`) after extraction, so a plain `rm -rf` will fail with
`Permission denied`. Restore write permission first:

```bash
chmod -R u+w "$PODMAN_PY_TEST_DATA" && rm -rf "$PODMAN_PY_TEST_DATA"
```

##### Testing future features

Since `podman-py` follows stable releases of `podman`, tests are thought to be run against
libpod's versions that are commonly installed in the distributions. Tests can be versioned,
but preferably they should not. Occasionally, upstream can diverge and have features that
are not included in a specific version of libpod, or that will be included eventually.
To run a test against such changes, you need to have
[podman-next](https://copr.fedorainfracloud.org/coprs/rhcontainerbot/podman-next) installed.
Then, you need to mark the test as `@pytest.mark.pnext`. Marked tests willbe excluded from the
runs, unless you pass `--pnext` as a cli option.
Preferably, this should be a rare case and it's better to use this marker as a temporary solution,
with the goal of removing the marker within few PRs.

To run these tests use:

```
tox -e py -- --pnext -m pnext podman/tests/integration/test_container_create.py -k test_container_mounts_without_rw_as_default
```

The option `--pnext` **enables** the tests with the `pnext` pytest marker, and `-m pnext` will run
the marked tests **only**.

##### Testing version-specific or distro-specific scenarios

Tests can be conditionally skipped based on `podman`'s version or on the host
that's running the test suite.

```python
from podman.tests.utils import OS_RELEASE, PODMAN_VERSION


@pytest.mark.skipif(
    PODMAN_VERSION < (5, 6, 0),
    reason="Feature introduced in Podman 5.6.0 https://github.com/...",
)
@pytest.mark.skipif(
    OS_RELEASE["ID"] == "fedora" and int(OS_RELEASE["VERSION_ID"]) < 42,
    reason="Feature patched in F42 or later https://github.com/...",
)
```

#### Common test issues

Tests work by establishing a ssh connection with localhost. If you see
this line repeating after launching tox you might need to fix your ssh to be
able to connect locally.

```log
...
2025-09-25 13:20:44 [   DEBUG] Waiting on /run/user/1000/podman/podman-forward-a65fd89525a248608d4c.sock (ssh.py:89)
2025-09-25 13:20:44 [   DEBUG] Waiting on /run/user/1000/podman/podman-forward-a65fd89525a248608d4c.sock (ssh.py:89)
...
```

Most of the times, if you can run `ssh localhost exit` successfully your tests
 will run.

## Submitting changes

- Create a github pull request (PR)
- We expect a short summary followed by a longer description of why you are
  making these change(s).
- Include the header `Signed-off-by: Git Hub User <user@github.com>` in your PR
  description/commit message with your name.
  - Setting `user.name` and `user.email` in your git configs allows you to then
    use `git commit -s`. Let git do the work of signing your commits.

## Where to find other contributors

- For general questions and discussion, please use the IRC #podman channel on
  irc.libera.chat.
- For discussions around issues/bugs and features, you can use the
  GitHub [issues](https://github.com/containers/podman-py/issues) and
  [PRs](https://github.com/containers/podman-py/pulls) tracking system.

## Coding conventions

- Formatting and linting are incorporated using [ruff](https://docs.astral.sh/ruff/).
- If you use [pre-commit](https://pre-commit.com/) the checks will run automatically when you commit some changes
- If you prefer to run the ckecks with pre-commit, use `pre-commit run -a` to run the pre-commit checks for you.
- If you'd like to see what's happening with the checks you can run the [linter](https://docs.astral.sh/ruff/linter/)
  and [formatter](https://docs.astral.sh/ruff/formatter/) separately with `ruff check --diff` and `ruff format --diff`
- Checks need to pass pylint
  - exceptions are possible, but you will need to make a good argument
- Use spaces not tabs for indentation
- This is open source software. Consider the people who will read your code,
  and make it look nice for them. It's sort of like driving a car: Perhaps
  you love doing donuts when you're alone, but with passengers the goal is to
  make the ride as smooth as possible.
- Use Google style python [docstrings](https://google.github.io/styleguide/pyguide.html#38-comments-and-docstrings)
  - A general exception is made for kwargs where we use the Sphinx extension of adding a section
      "Keyword Arguments" and documenting the accepted keyword arguments, their type and usage.
      Example: kwarg1 (int): Description of kwarg1

Again, thank you for your interest and participation.
Jhon Honce `<jhonce at redhat dot com>`

Thanks to Carl Tashian, Participatory Politics Foundation for his fine
CONTRIBUTING.md example.
