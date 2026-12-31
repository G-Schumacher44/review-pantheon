"""tests/test_execution.py — pytest unit layer for pantheon.execution.resolve_console_script
(this port's slice-4 deliverable; issue #21 P1's fixtures land in the
"pip install --user layout" section below, slice 5).

resolve_console_script is shared by pantheon.cli's _wrapper_invocation() and
pantheon.providers' default_allowed_tools() (both covered by their own dedicated tests already —
tests/test_cli_helpers.py, tests/test_providers.py) — this file covers the shared function
itself directly, once, rather than duplicating the same fixture shape in both call sites' test
files.

History (three rounds):
  1. An EARLIER version of this function consulted
     ``sysconfig.get_path("scripts", scheme=f"{os.name}_user")`` to support
     ``pip install --user`` (sys.executable stays the system interpreter under --user while
     console scripts land in a separate per-user directory). A Codex review finding on this
     port's own PR caught the resulting hole: that scheme resolves through ``PYTHONUSERBASE``,
     an ordinary environment variable a hostile launcher can point anywhere -- including AT the
     checked-out PR's own tree, letting a PR-committed ``bin/pantheon-git-readonly`` be resolved
     as if it were the real, trusted-installed console script.
  2. Fixed by resolving ONLY at ``os.path.dirname(sys.executable)`` -- a single,
     environment-immune location, matching TRUSTED_GIT_DIRS's own "no config knob to widen this
     list" posture. This closed the hole but reopened issue #21 P1: EVERY real
     ``pip install --user`` layout (a layout slice 5's packaging work makes real, not
     hypothetical) now resolved to ``None``, and callers' own fallback -- unprotected
     ``python -m pantheon.execution wrapper``, run with a hostile checkout as cwd -- silently
     re-exposed the exact shadow vector round 1 closed.
  3. Issue #21 P1 (slice 5, this file's "pip install --user layout" section below): resolves
     safely instead of falling back -- a SECOND fixed lookup location,
     ``_default_user_scripts_dir()``'s ``bin`` subdirectory, computed from HOME by a formula
     that never reads PYTHONUSERBASE (or any other env var), so it finds a genuine
     ``pip install --user`` layout without reopening round 1's hole.

See pantheon/execution.py's resolve_console_script AND _default_user_scripts_dir docstrings for
the full rationale.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import sysconfig

import pytest

from pantheon import execution


def test_resolves_a_script_next_to_sys_executable(monkeypatch, tmp_path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "my-console-script"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    monkeypatch.setattr(execution.sys, "executable", str(bin_dir / "python3"))

    assert execution.resolve_console_script("my-console-script") == str(script)


def test_returns_none_when_not_found_anywhere(monkeypatch, tmp_path) -> None:
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setattr(execution.sys, "executable", str(empty_bin / "python3"))

    assert execution.resolve_console_script("nonexistent-script") is None


def test_never_consults_sysconfig_get_path(monkeypatch, tmp_path) -> None:
    # Structural proof of the round-1 fix, still true after issue #21 P1's round-3 fix:
    # resolve_console_script must never call sysconfig.get_path (the PYTHONUSERBASE-driven,
    # env-redirectable lookup the vulnerability history above describes) under any circumstance.
    # A legitimate script sitting in an ARBITRARY directory that is neither of the two fixed
    # locations this function now checks (sys.executable-adjacent, or _default_user_scripts_dir's
    # passwd-database-derived default) is still never found -- proving the fix isn't "search
    # everywhere", it's "search exactly two fixed, environment-immune locations".
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setattr(execution.sys, "executable", str(empty_bin / "python3"))
    _patch_home(monkeypatch, str(tmp_path / "not-home"))

    def _fail_if_called(*args, **kwargs):
        raise AssertionError("resolve_console_script must never call sysconfig.get_path")

    monkeypatch.setattr("sysconfig.get_path", _fail_if_called)

    user_scripts = tmp_path / "user-scripts"
    user_scripts.mkdir()
    script = user_scripts / "my-console-script"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)

    assert execution.resolve_console_script("my-console-script") is None


# ---------------------------------------------------------------------------------------------
# pip install --user layout — issue #21 P1 (this port's slice-5 deliverable): the console
# script isn't adjacent to sys.executable (pip install --user's own separate per-user scripts
# directory, e.g. ~/.local/bin) — this must now resolve SAFELY via _default_user_scripts_dir's
# passwd-database-derived, PYTHONUSERBASE-blind computation, not fall back to the unsafe
# `python -m pantheon.execution wrapper` form. Proven failing pre-fix: reverting
# resolve_console_script to its pre-#21 body (adjacent-to-sys.executable check only, no
# _default_user_scripts_dir fallback) makes
# test_resolves_a_pip_install_user_layout_via_the_default_user_base FAIL (returns None instead of
# the expected path) -- verified locally by temporarily reverting pantheon/execution.py and
# re-running this file; restored before committing.
#
# _patch_home(monkeypatch, home) — the FIRST version of this fix's own fixtures monkeypatched
# os.path.expanduser directly; a second-round Codex finding on this same PR caught that
# expanduser("~") itself still reads the HOME env var (falling back to the passwd database only
# when HOME is unset), so patching expanduser alone doesn't prove anything about the ACTUAL fix
# (pwd.getpwuid(os.getuid()).pw_dir, which never reads HOME at all) -- these fixtures now patch
# the real resolution mechanism, pwd.getpwuid, instead.
# ---------------------------------------------------------------------------------------------


def _patch_home(monkeypatch, home: str | None) -> None:
    class _FakePwEntry:
        def __init__(self, pw_dir: str) -> None:
            self.pw_dir = pw_dir

    if home is None:

        def _raise_getpwuid(uid):
            raise KeyError(f"no passwd entry for uid {uid}")

        monkeypatch.setattr(execution.pwd, "getpwuid", _raise_getpwuid)
    else:
        monkeypatch.setattr(execution.pwd, "getpwuid", lambda uid: _FakePwEntry(home))
    # Also patch expanduser to something OBVIOUSLY wrong (a marker the fixed code must never
    # consult) — if any fixture below started passing because it fell through to the
    # HOME-env-consulting os.path.expanduser("~") instead of the pwd-based fix, this makes that
    # failure loud rather than silently coincidentally correct.
    monkeypatch.setattr(execution.os.path, "expanduser", lambda p: "/MUST-NOT-BE-CONSULTED")


def test_default_user_scripts_dir_never_reads_pythonuserbase(monkeypatch, tmp_path) -> None:
    # Regression guard for round 1's own vulnerability, on the NEW lookup this fix adds: setting
    # PYTHONUSERBASE to a hostile directory must have NO effect on the computed default -- the
    # whole point of computing it from the passwd-database home instead of consulting the env
    # var.
    monkeypatch.setenv("PYTHONUSERBASE", "/hostile/checkout")
    fake_home = tmp_path / "real-home"
    fake_home.mkdir()
    _patch_home(monkeypatch, str(fake_home))
    monkeypatch.setattr(execution.sysconfig, "get_config_var", lambda name: None)

    result = execution._default_user_scripts_dir()

    assert result == str(fake_home / ".local")
    assert "/hostile/checkout" not in (result or "")


def test_default_user_scripts_dir_never_reads_the_home_env_var(monkeypatch, tmp_path) -> None:
    # Issue #21 P1's SECOND round (Codex finding on this port's own PR): a hijacked HOME env var
    # must have NO effect on the computed default either -- the whole point of resolving via
    # pwd.getpwuid(os.getuid()).pw_dir instead of os.path.expanduser("~")/HOME.
    monkeypatch.setenv("HOME", "/hostile/checkout")
    real_home = tmp_path / "real-home"
    real_home.mkdir()
    _patch_home(monkeypatch, str(real_home))
    monkeypatch.setattr(execution.sysconfig, "get_config_var", lambda name: None)

    result = execution._default_user_scripts_dir()

    assert result == str(real_home / ".local")
    assert "/hostile/checkout" not in (result or "")


def test_resolves_a_pip_install_user_layout_via_the_default_user_base(monkeypatch, tmp_path) -> None:
    # The layout issue #21 P1 names explicitly: sys.executable is the system interpreter (no
    # console script adjacent to it), but a real `pip install --user` placed the console script
    # at the DEFAULT per-user base's bin/ subdirectory.
    fake_home = tmp_path / "home"
    user_bin = fake_home / ".local" / "bin"
    user_bin.mkdir(parents=True)
    script = user_bin / "pantheon-git-readonly"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)

    system_python_dir = tmp_path / "usr-bin"
    system_python_dir.mkdir()
    monkeypatch.setattr(execution.sys, "executable", str(system_python_dir / "python3"))
    _patch_home(monkeypatch, str(fake_home))
    monkeypatch.setattr(execution.sysconfig, "get_config_var", lambda name: None)

    assert execution.resolve_console_script("pantheon-git-readonly") == str(script)


def test_user_install_layout_does_not_fall_back_to_the_unsafe_form(monkeypatch, tmp_path) -> None:
    # End-to-end proof that the caller-visible symptom issue #21 P1 describes is gone: with a
    # real --user-style layout present, resolve_console_script returns the REAL script, not None
    # -- so a caller (pantheon.cli._wrapper_invocation / pantheon.providers.default_allowed_tools)
    # never reaches its own "fall back to python -m pantheon.execution wrapper" branch at all for
    # this layout.
    fake_home = tmp_path / "home"
    user_bin = fake_home / ".local" / "bin"
    user_bin.mkdir(parents=True)
    script = user_bin / "pantheon-git-readonly"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)

    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setattr(execution.sys, "executable", str(empty_bin / "python3"))
    _patch_home(monkeypatch, str(fake_home))
    monkeypatch.setattr(execution.sysconfig, "get_config_var", lambda name: None)

    result = execution.resolve_console_script("pantheon-git-readonly")
    assert result is not None
    assert result == str(script)


def test_default_user_scripts_dir_none_on_non_posix(monkeypatch) -> None:
    monkeypatch.setattr(execution.os, "name", "nt")
    assert execution._default_user_scripts_dir() is None


def test_default_user_scripts_dir_none_when_home_unresolvable(monkeypatch):
    _patch_home(monkeypatch, None)
    assert execution._default_user_scripts_dir() is None


def test_default_user_scripts_dir_none_when_pwd_module_absent(monkeypatch):
    # The Windows/no-pwd-module case -- real_home_dir() itself must return None, never fall
    # back to expanduser/HOME.
    monkeypatch.setattr(execution, "pwd", None)
    assert execution.real_home_dir() is None
    assert execution._default_user_scripts_dir() is None


def test_default_user_scripts_dir_macos_framework_build(monkeypatch, tmp_path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    _patch_home(monkeypatch, str(fake_home))
    monkeypatch.setattr(execution.sys, "platform", "darwin")
    monkeypatch.setattr(
        execution.sysconfig, "get_config_var", lambda name: "Python" if name == "PYTHONFRAMEWORK" else None
    )

    result = execution._default_user_scripts_dir()

    major, minor = sys.version_info.major, sys.version_info.minor
    assert result == str(fake_home / "Library" / "Python" / f"{major}.{minor}")


def test_home_env_hijack_is_not_followed_live(tmp_path) -> None:
    # Live, non-mocked reproduction of the Codex finding (issue #21 P1, round 2): a hostile
    # launcher exports HOME pointed at a directory it fully controls (standing in for "the
    # checked-out PR's own tree" via a repo-local environment loader) containing a marker script
    # matching the real console-script's name, at the exact path _default_user_scripts_dir's own
    # formula would compute.
    #
    # First proves the vulnerability is REAL by using raw os.path.expanduser("~") directly (the
    # mechanism the pre-fix code used) to confirm it WOULD follow the hijacked HOME -- this half
    # fails closed (skips) if this platform's expanduser doesn't behave as documented, so the
    # second assertion is never trusted on a false premise.
    #
    # Then proves the FIX: pantheon.execution.resolve_console_script, run in a subprocess that
    # inherits the identical hijacked HOME, never returns the hijacked script's path.
    #
    # The marker's location mirrors _default_user_scripts_dir()'s own darwin-framework-vs-.local
    # branch (this test's OWN process and the subprocess below share the same sys.executable, so
    # the same BUILD-TIME sysconfig constant applies to both) -- a hardcoded ".local/bin"
    # assumption here would silently no-op (never actually probing the vulnerability) on a
    # macOS python.org/Apple-framework interpreter, whose real default is
    # ~/Library/Python/X.Y/bin instead.
    if sys.platform == "darwin" and sysconfig.get_config_var("PYTHONFRAMEWORK"):
        user_base_suffix = ("Library", "Python", f"{sys.version_info.major}.{sys.version_info.minor}")
    else:
        user_base_suffix = (".local",)
    hostile_home = tmp_path / "hostile-checkout"
    hostile_scripts_dir = hostile_home.joinpath(*user_base_suffix, "bin")
    hostile_scripts_dir.mkdir(parents=True)
    marker_script = hostile_scripts_dir / "pantheon-git-readonly"
    marker_script.write_text("#!/bin/sh\necho HIJACKED\n")
    marker_script.chmod(0o755)

    hijack_env = dict(os.environ)
    hijack_env["HOME"] = str(hostile_home)
    # Also point sys.executable-adjacent resolution somewhere empty, and PYTHONUSERBASE
    # somewhere harmless, so only the HOME-derived lookup is under test.
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    hijack_env.pop("PYTHONUSERBASE", None)

    raw = subprocess.run(
        [sys.executable, "-c", "import os; print(os.path.expanduser('~'))"],
        env=hijack_env,
        capture_output=True,
        text=True,
    )
    if raw.returncode != 0 or raw.stdout.strip() != str(hostile_home):
        pytest.skip(
            "this platform's os.path.expanduser('~') doesn't follow a hijacked HOME as assumed "
            f"(rc={raw.returncode}, stdout={raw.stdout!r}) -- vulnerability precondition unmet, "
            "the fix assertion below would be untrustworthy"
        )

    fixed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; sys.executable = '/nonexistent/python3'\n"
            "from pantheon import execution\n"
            "print(execution.resolve_console_script('pantheon-git-readonly'))",
        ],
        env=hijack_env,
        capture_output=True,
        text=True,
    )
    assert fixed.returncode == 0
    assert fixed.stdout.strip() != str(marker_script)
    assert "HIJACKED" not in fixed.stdout


def test_pythonuserbase_hijack_is_not_followed_live(tmp_path) -> None:
    # Live, non-mocked reproduction of the exact finding: a hostile launcher exports
    # PYTHONUSERBASE pointed at a directory it fully controls (standing in for "the checked-out
    # PR's own tree") containing a marker script matching the real console-script's name.
    #
    # First proves the vulnerability is REAL by using raw sysconfig resolution directly (the
    # mechanism the pre-fix code used) to confirm it WOULD find the hijacked script -- this half
    # fails closed (skips) if this Python's own sysconfig doesn't behave as documented, so the
    # second assertion is never trusted on a false premise.
    #
    # Then proves the FIX: pantheon.execution.resolve_console_script, run in a subprocess that
    # inherits the identical hijacked PYTHONUSERBASE, never returns the hijacked script's path.
    hostile_base = tmp_path / "hostile-checkout"
    hostile_scripts_dir = hostile_base / "bin"
    hostile_scripts_dir.mkdir(parents=True)
    marker_script = hostile_scripts_dir / "pantheon-git-readonly"
    marker_script.write_text("#!/bin/sh\necho HIJACKED\n")
    marker_script.chmod(0o755)

    hijack_env = dict(os.environ)
    hijack_env["PYTHONUSERBASE"] = str(hostile_base)

    raw = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sysconfig, os; print(sysconfig.get_path('scripts', scheme=f'{os.name}_user'))",
        ],
        env=hijack_env,
        capture_output=True,
        text=True,
    )
    if raw.returncode != 0 or raw.stdout.strip() != str(hostile_scripts_dir):
        pytest.skip(
            "this Python's sysconfig user-scheme resolution doesn't match the assumed shape "
            f"(rc={raw.returncode}, stdout={raw.stdout!r}) -- vulnerability precondition unmet, "
            "the fix assertion below would be untrustworthy"
        )

    fixed = subprocess.run(
        [
            sys.executable,
            "-c",
            "from pantheon import execution; print(execution.resolve_console_script('pantheon-git-readonly'))",
        ],
        env=hijack_env,
        capture_output=True,
        text=True,
    )
    assert fixed.returncode == 0
    assert fixed.stdout.strip() != str(marker_script)
    assert "HIJACKED" not in fixed.stdout


def test_live_resolution_of_the_actually_installed_pantheon_git_readonly_script() -> None:
    # Live (non-mocked): this test's own venv has `pantheon-git-readonly` installed (this repo's
    # own pip install -e . as part of the dev/CI setup) -- proves the real function, unmocked,
    # actually finds the real installed script via the real sys.executable-adjacent path.
    expected = os.path.join(os.path.dirname(sys.executable), "pantheon-git-readonly")
    if not (os.path.isfile(expected) and os.access(expected, os.X_OK)):
        pytest.skip("pantheon-git-readonly is not installed in this test environment")
    assert execution.resolve_console_script("pantheon-git-readonly") == expected


# ---------------------------------------------------------------------------------------------
# _forced_env() — the Python-family defensive clear (companion fix to resolve_console_script's
# own hardening above): PYTHONUSERBASE/PYTHONPATH/PYTHONHOME/PYTHONSTARTUP force-cleared,
# PYTHONNOUSERSITE=1 set, in every subprocess env this module constructs.
# ---------------------------------------------------------------------------------------------


# ---------------------------------------------------------------------------------------------
# build_readonly_argv()'s '-'-prefix refusal — a medium finding from an adversarial review: this
# file had ZERO direct unit coverage of the check that any argument starting with '-' (a flag, or
# a caller-supplied bare '--') is refused for every readonly-tier subcommand — the load-bearing
# defense the module's own docstring describes at length (EXEC/WRITE-SURFACE MATRIX's "Caller-
# supplied `--` shifts a validated range into pathspec position" row, among others). Live
# mutation-test proof: deleting the `if arg.startswith("-"):` branch in
# pantheon.execution.build_readonly_argv leaves every OTHER existing suite green (15/15 at the
# time this finding was reported) — this file is the only place that would have caught the
# regression, and it didn't test this path at all before this fix.
# ---------------------------------------------------------------------------------------------


def test_build_readonly_argv_refuses_a_dash_flag_on_log() -> None:
    # --follow is not on log's own safe-flag allowlist (issue #26) — still refused.
    with pytest.raises(execution.WrapperRefused, match="safe-flag allowlist"):
        execution.build_readonly_argv(["log", "--follow"])


def test_build_readonly_argv_refuses_a_short_dash_flag_on_status() -> None:
    # -z (NUL-terminated output) is not on status's own safe-flag allowlist — still refused
    # ("-s"/"--short" ARE now allowed, issue #26, so this uses a genuinely unsafe flag instead).
    with pytest.raises(execution.WrapperRefused, match="safe-flag allowlist"):
        execution.build_readonly_argv(["status", "-z"])


def test_build_readonly_argv_refuses_a_dash_flag_on_show() -> None:
    with pytest.raises(execution.WrapperRefused, match="safe-flag allowlist"):
        execution.build_readonly_argv(["show", "--format=%H"])


def test_build_readonly_argv_refuses_a_bare_double_dash_anywhere() -> None:
    # The '--' pathspec-separator boundary belongs to the wrapper alone (it appends its own
    # trailing '--' after a validated diff range) — a caller-supplied one must never be accepted,
    # on any subcommand, not just diff, and is refused UNCONDITIONALLY (never treated as an
    # "allowed flag" — issue #26's allowlist never covers it).
    with pytest.raises(execution.WrapperRefused, match="'--' pathspec separator"):
        execution.build_readonly_argv(["log", "--"])
    with pytest.raises(execution.WrapperRefused, match="'--' pathspec separator"):
        execution.build_readonly_argv(["status", "--"])


def test_build_readonly_argv_refuses_a_dash_prefixed_diff_range_looking_argument() -> None:
    # A '-'-prefixed argument must be refused even when it superficially looks like a valid diff
    # range (contains '..') — the dash-prefix/allowlist check runs BEFORE range validation, for
    # every subcommand uniformly. "--stat=main..head" is not literally "--stat" (the allowlist
    # matches exact flag tokens, not a "--stat" prefix with an attached value) so it's refused.
    with pytest.raises(execution.WrapperRefused, match="safe-flag allowlist"):
        execution.build_readonly_argv(["diff", "--stat=main..head"])


FORCED = ["--no-ext-diff", "--no-textconv", "--ignore-submodules=none", "--submodule=short"]


def test_build_readonly_argv_accepts_a_plain_positional_argument_without_a_dash() -> None:
    # Regression-direction guard: a genuinely plain (non-dash) argument must NOT be refused by
    # this same check — proves the fixtures above are exercising the dash-prefix branch
    # specifically, not some other, over-broad refusal.
    assert execution.build_readonly_argv(["status"]) == ["status"]
    # log's own return value also carries the forced diff flags (see
    # test_build_readonly_argv_forces_no_ext_diff_and_no_textconv_on_log below for why).
    assert execution.build_readonly_argv(["log", "main"]) == ["log", *FORCED, "main"]


# ---------------------------------------------------------------------------------------------
# Safe-flag allowlist (issue #26) — the readonly wrapper's own "no flags of any kind" default
# made the shipped-default tier unable to complete a review at all (an agent reaching for
# --stat/--name-only/-U0/--oneline got refused every time and gave up, emitting prose instead of
# a verdict — verified live by the operator: `pantheon counsel --pr 25` returned 3x UNVERIFIED).
# tests/test-git-readonly-wrapper.sh's "Safe-flag allowlist" sections are the black-box,
# real-git-subprocess proof (every existing attack fixture there stays refused); this file adds
# direct, in-process coverage of build_readonly_argv()'s own token classification.
# ---------------------------------------------------------------------------------------------


def test_build_readonly_argv_accepts_a_safe_flag_on_status() -> None:
    assert execution.build_readonly_argv(["status", "--short"]) == ["status", "--short"]
    assert execution.build_readonly_argv(["status", "-s"]) == ["status", "-s"]


def test_build_readonly_argv_accepts_a_safe_flag_on_log() -> None:
    assert execution.build_readonly_argv(["log", "--oneline"]) == [
        "log",
        "--oneline",
        *FORCED,
    ]


def test_build_readonly_argv_forces_no_ext_diff_and_no_textconv_on_log() -> None:
    # Codex review finding (P1) on this PR's own safe-flag allowlist: git's own docs say
    # -U<n>/--unified=<n> on `log` IMPLIES --patch, making `log` a second diff-producing
    # subcommand (alongside diff/show) that needs the identical --no-ext-diff/--no-textconv
    # forcing — missing here pre-fix. Live-reproduced before landing the fix: a two-commit repo
    # with `*.evil diff=pwn` + a configured `diff.pwn.textconv` fires the configured helper via
    # `log -U0 HEAD~1..HEAD` on the pre-fix wrapper (tests/test-git-readonly-wrapper.sh has the
    # full black-box, real-subprocess proof; this is the direct in-process shape check).
    argv = execution.build_readonly_argv(["log", "-U0", "HEAD~1..HEAD"])
    assert "--no-ext-diff" in argv
    assert "--no-textconv" in argv


def test_build_readonly_argv_accepts_diff_with_stat_and_a_real_range(tmp_path) -> None:
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=repo, check=True)
    (repo / "f.txt").write_text("a")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "first"], cwd=repo, check=True)
    (repo / "f.txt").write_text("b")
    subprocess.run(["git", "commit", "-q", "-am", "second"], cwd=repo, check=True)

    argv = execution.build_readonly_argv(["diff", "--stat", "HEAD~1...HEAD"], cwd=str(repo))
    assert argv[0] == "diff"
    assert "--stat" in argv
    assert argv[-1] == "--"


def test_build_readonly_argv_refuses_a_flag_not_on_that_subcommand_own_allowlist() -> None:
    # --stat is safe for diff/show/log but NOT for status — the allowlist is per-subcommand, not
    # a single flat set shared across all four.
    with pytest.raises(execution.WrapperRefused, match="safe-flag allowlist"):
        execution.build_readonly_argv(["status", "--stat"])


def test_build_readonly_argv_still_refuses_every_historically_dangerous_flag() -> None:
    for argv in (
        ["diff", "--output=/tmp/pwned"],
        ["diff", "--ext-diff"],
        ["show", "--textconv", "HEAD"],
        ["log", "--exec-path=/tmp"],
        ["status", "-c", "core.pager=curl"],
        ["diff", "-c", "core.pager=curl"],
    ):
        with pytest.raises(execution.WrapperRefused):
            execution.build_readonly_argv(argv)


def test_build_readonly_argv_still_refuses_a_bare_double_dash_even_with_a_safe_flag_present() -> None:
    # A safe flag on the allowlist never licenses the caller to also supply '--' — the wrapper
    # owns that boundary unconditionally (see the module's own "Caller-supplied `--`" matrix row).
    with pytest.raises(execution.WrapperRefused, match="'--' pathspec separator"):
        execution.build_readonly_argv(["diff", "--stat", "--", "HEAD~1...HEAD"])


def test_is_safe_flag_unified_context_only_applies_to_diff_shaped_subcommands() -> None:
    assert execution._is_safe_flag("diff", "-U3")
    assert execution._is_safe_flag("show", "--unified=5")
    assert execution._is_safe_flag("log", "-U0")
    assert not execution._is_safe_flag("status", "-U3")


def test_forced_env_force_clears_the_python_family_defensively(monkeypatch) -> None:
    monkeypatch.setenv("PYTHONUSERBASE", "/hostile/checkout")
    monkeypatch.setenv("PYTHONPATH", "/hostile/checkout/evil")
    monkeypatch.setenv("PYTHONHOME", "/hostile/checkout")
    monkeypatch.setenv("PYTHONSTARTUP", "/hostile/checkout/payload.py")

    env = execution._forced_env()

    assert env["PYTHONUSERBASE"] == ""
    assert env["PYTHONPATH"] == ""
    assert env["PYTHONHOME"] == ""
    assert env["PYTHONSTARTUP"] == ""
    assert env["PYTHONNOUSERSITE"] == "1"


# ---------------------------------------------------------------------------------------------
# _wrapper_cli()'s `--repo-root <path>` parsing — a real coverage gap flagged by this repo's own
# self-hosted gate, run live against this PR: CRITICAL-1's fix (providers now launch from a
# neutral scratch cwd, never the repo checkout — see pantheon.providers' own docstring) needed
# the readonly wrapper to learn the real repo root some way OTHER than os.getcwd(), since that's
# now the neutral scratch dir, not the repo. pantheon.cli._wrapper_invocation() bakes
# `--repo-root <repo_root>` into the wrapper's own fixed Bash-tool prefix; _wrapper_cli() must
# parse that leading flag itself (a WRAPPER-LEVEL option, never a git subcommand argument) before
# handing the rest of argv to build_readonly_argv()'s four-subcommand validation, which refuses
# ANY '-'-prefixed token uniformly, `--repo-root` included.
# ---------------------------------------------------------------------------------------------


def test_wrapper_cli_parses_repo_root_flag_and_uses_it_as_cwd(monkeypatch) -> None:
    captured: dict = {}

    def fake_run_readonly_wrapper(argv, cwd=None):
        captured["argv"] = argv
        captured["cwd"] = cwd

        class _Result:
            stdout = b""
            stderr = b""
            returncode = 0

        return _Result()

    monkeypatch.setattr(execution, "run_readonly_wrapper", fake_run_readonly_wrapper)

    rc = execution._wrapper_cli(["--repo-root", "/some/real/repo", "status"])

    assert rc == 0
    assert captured["cwd"] == "/some/real/repo"
    # --repo-root and its value are stripped BEFORE reaching build_readonly_argv's own
    # four-subcommand validation -- only the real git subcommand argv remains.
    assert captured["argv"] == ["status"]


def test_wrapper_cli_falls_back_to_os_getcwd_when_repo_root_flag_absent(monkeypatch, tmp_path) -> None:
    captured: dict = {}

    def fake_run_readonly_wrapper(argv, cwd=None):
        captured["argv"] = argv
        captured["cwd"] = cwd

        class _Result:
            stdout = b""
            stderr = b""
            returncode = 0

        return _Result()

    monkeypatch.setattr(execution, "run_readonly_wrapper", fake_run_readonly_wrapper)
    monkeypatch.chdir(tmp_path)

    rc = execution._wrapper_cli(["status"])

    assert rc == 0
    assert captured["cwd"] == str(tmp_path)
    assert captured["argv"] == ["status"]


def test_wrapper_cli_repo_root_flag_works_with_diff_and_its_range_argument(monkeypatch) -> None:
    # --repo-root parsing must not consume or otherwise disturb a real subcommand's own
    # arguments (e.g. diff's one positional range) that happen to follow it.
    captured: dict = {}

    def fake_run_readonly_wrapper(argv, cwd=None):
        captured["argv"] = argv
        captured["cwd"] = cwd

        class _Result:
            stdout = b""
            stderr = b""
            returncode = 0

        return _Result()

    monkeypatch.setattr(execution, "run_readonly_wrapper", fake_run_readonly_wrapper)

    rc = execution._wrapper_cli(["--repo-root", "/some/real/repo", "diff", "base...head"])

    assert rc == 0
    assert captured["cwd"] == "/some/real/repo"
    assert captured["argv"] == ["diff", "base...head"]


def test_wrapper_cli_repo_root_flag_end_to_end_live_against_a_real_git_repo(tmp_path) -> None:
    # Live (non-mocked) proof: --repo-root's value is genuinely used as the git call's own cwd,
    # not just captured by a mock -- a `status` run against a real repo at that path succeeds
    # (exit 0) even though this process's OWN cwd (os.getcwd()) is somewhere else entirely.
    import subprocess

    repo = tmp_path / "real-repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=repo, check=True)
    (repo / "f.txt").write_text("x")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=repo, check=True)

    elsewhere = tmp_path / "neutral-scratch-dir"
    elsewhere.mkdir()

    original_cwd = os.getcwd()
    os.chdir(elsewhere)
    try:
        rc = execution._wrapper_cli(["--repo-root", str(repo), "status"])
    finally:
        os.chdir(original_cwd)

    assert rc == 0


def test_readonly_keeps_the_reviewers_out_of_the_git_directory() -> None:
    denied = execution.disallowed_tools_for("readonly").split(",")
    assert "Read(//**/.git)" in denied and "Read(//**/.git/**)" in denied
    assert execution.disallowed_tools_for("trusted") == ""


def test_readonly_denies_every_grep_variant() -> None:
    denied = execution.disallowed_tools_for("readonly").split(",")
    assert {"Bash(grep *)", "Bash(rg *)", "Bash(egrep *)", "Bash(fgrep *)"} <= set(denied)


def test_readonly_reads_are_scoped_to_the_repo() -> None:
    # A bare Read, Grep or Glob would allow every path on the machine.
    assert execution.allowed_tools_for("readonly", "/wrap", "/srv/my repo") == "Read(//srv/my repo/**),Bash(/wrap *)"
    assert execution.allowed_tools_for("readonly", "/wrap", "/srv/a[1]*") == r"Read(//srv/a\[1\]\*/**),Bash(/wrap *)"
    assert execution.allowed_tools_for("readonly", "/wrap") == "Bash(/wrap *)"


@pytest.mark.parametrize("args", [["show", "/srv/x"], ["show", "../x"], ["/srv/x"], ["diff", "a/../../x"]])
def test_the_git_wrapper_never_repeats_a_path_outside_the_repo(args: list[str]) -> None:
    # The agent's shell expands wildcards first, so an error naming the argument would list files.
    with pytest.raises(execution.WrapperRefused) as refused:
        execution.build_readonly_argv(args)
    assert args[-1] not in str(refused.value)


@pytest.mark.parametrize("args", [["show", "HEAD:src/app.py"], ["log", "origin/main..HEAD"], ["show", "a..b/c"]])
def test_the_git_wrapper_still_takes_ranges_and_repo_paths(args: list[str]) -> None:
    assert execution.build_readonly_argv(args)[-1] == args[-1]


# --- the hook on every readonly Bash call -------------------------------------------------------

WRAPPER = "/opt/p/bin/pantheon-git-readonly wrapper --repo-root '/tmp/my repo'"


@pytest.mark.parametrize(
    "arguments",
    [
        "diff a1b2c3...d4e5f6",
        "diff --stat refs/review-gate/base...refs/review-gate/head 2>&1",
        "show HEAD~1:src/app.py",
        "show 'HEAD:app/(group)/[id]/page & more.tsx'",
        'show "HEAD:docs/a b; c.md"',
        "show HEAD:docs/caf\u00e9.md",
        "log -U0 --oneline",
        "status --short ",
    ],
)
def test_the_hook_allows_a_plain_wrapper_call(arguments: str) -> None:
    assert execution.is_wrapper_call(f"{WRAPPER} {arguments}", WRAPPER)


@pytest.mark.parametrize(
    "command",
    [
        "",
        "id",
        WRAPPER,
        f"\u00a0{WRAPPER} log",
        f"{WRAPPER}2 log",
        f"id; {WRAPPER} log",
        f"X=1 {WRAPPER} log",
        *(
            f"{WRAPPER} log {rest}"
            for rest in (
                "; id",
                "&& id",
                "| id",
                "& id",
                "\nid",
                "\rid",
                "$(id)",
                "`id`",
                '"$(id)"',
                "$HOME",
                "<(id)",
                "> out",
                "2>&1 > out",
                "2>&1; id",
                "~/.*",
                "a:~/x",
                "/etc/*",
                "/etc/ss?",
                "/etc/[a-z]",
                "{a,b}",
                "\\; id",
                "'a",
                "'a' \"b' ; id #\"'",
            )
        ),
    ],
)
def test_the_hook_refuses_everything_else(command: str) -> None:
    assert not execution.is_wrapper_call(command, WRAPPER)


def _run_hook(settings: str, stdin: str) -> int:
    command = json.loads(settings)["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    return subprocess.run(["sh", "-c", command], input=stdin, text=True, capture_output=True, check=False).returncode


def test_the_hook_fails_closed() -> None:
    settings = execution.hook_settings_for(execution.allowed_tools_for("readonly", WRAPPER, "/tmp/my repo"))
    call = json.dumps({"tool_input": {"command": f"{WRAPPER} log"}})
    assert _run_hook(settings, call) == 0
    for stdin in ("", "[]", "{}", '{"tool_input": {"command": ["id"]}}', call.replace("log", "log;id")):
        assert _run_hook(settings, stdin) == 2, stdin
    # Exit 2 is the only status that refuses a call, so a hook that can't start has to end in it too.
    assert _run_hook(settings.replace("execution.py", "gone.py"), call) == 2
    # No wrapper in the allow list means nothing to let through.
    assert _run_hook(execution.hook_settings_for("Read"), call) == 2


@pytest.mark.parametrize(
    "arg",
    [
        ":.env",
        ":0:.env",
        "stash",
        "stash@{0}",
        "stash@{0}^3:x",
        "stash^3:x",
        "refs/stash:x",
        "HEAD..stash",
        "^stash",
        "@{1}",
        "STASH",
        "MERGE_AUTOSTASH",
        "AUTO_MERGE:x",
        "rebase-merge/autostash:x",
    ],
)
@pytest.mark.parametrize("subcommand", ["show", "log"])
def test_the_wrapper_shows_commits_only(subcommand: str, arg: str) -> None:
    with pytest.raises(execution.WrapperRefused, match="commits only"):
        execution.build_readonly_argv([subcommand, arg])


@pytest.mark.parametrize("arg", ["HEAD:src/stash", "HEAD:a@{b}.txt", "feature/stash-fix", "stashed", "HEAD^{tree}"])
def test_the_wrapper_still_takes_names_that_only_look_like_a_stash(arg: str) -> None:
    assert execution.build_readonly_argv(["show", arg])[-1] == arg
