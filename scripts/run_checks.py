"""Run the checks of this project and say in one line each what came out. Works on Windows, Linux and macOS.

    python scripts/run_checks.py --fast      about 10 seconds: style, forbidden words, guides, does the program load
    python scripts/run_checks.py --changed   the fast checks, then the tests that belong to the changed files
    python scripts/run_checks.py             everything: fast checks, all tests, all screens with normal and wide letters

It ends with exit code 0 only when every check passed. A run that crashed is reported as a crash, with the test it was
in, and the tests run again without it for the result of all the others; skipped tests are counted with their reason.
Complete output: .runtime/checks/<check>.log
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
LOGS = ROOT / ".runtime" / "checks"
PYTHON = [sys.executable]
QUICK_TESTS = ["tests/test_terminology_guard.py", "tests/test_version_contract.py", "tests/test_docs_paths.py"]
FAST = {
    "style": [*PYTHON, "-m", "ruff", "check", "."],
    "words, versions, paths": [*PYTHON, "-m", "pytest", "-q", "-p", "no:cacheprovider", *filter(os.path.exists, QUICK_TESTS)],
    "guides": [*PYTHON, "scripts/validate_guides.py"],
    "guide bundle": [*PYTHON, "scripts/generate_guides.py", "build", "--check"],
    "program loads": [*PYTHON, "-c", "import app.main_window, app.guides.dialog, qa.offscreen"],
}


def run(name: str, command: list[str]) -> tuple[int, str, float]:
    """Run one check with its whole output in a log file; nothing is piped away, so the exit code is the real one."""
    LOGS.mkdir(parents=True, exist_ok=True)
    log = LOGS / f"{re.sub(r'[^a-z0-9]+', '-', name)}.log"
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONUTF8": "1", "PYTHONPATH": str(ROOT)}
    started = time.monotonic()
    with log.open("wb") as out:
        code = subprocess.run(command, cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT, check=False).returncode
    return code, log.read_text(encoding="utf-8", errors="replace"), time.monotonic() - started


def crashed(code: int) -> bool:
    return code < 0 or code >= 128  # a signal on Linux, 0xC0000005 and the like on Windows


def crashed_tests(code: int, output: str) -> list[str]:
    dead = re.findall(r"worker '\w+' crashed while running '([^']+)'", output)
    if crashed(code) and (inside := re.search(r'File "[^"]*[\\/](test_\w+\.py)", line \d+ in (test_\w+)', output)):
        dead.append(f"tests/{inside[1]}::{inside[2]}")
    return list(dict.fromkeys(dead))


def explain(code: int, output: str) -> list[str]:
    dead = crashed_tests(code, output)
    lines = [f"CRASHED in {test}" for test in dead] or ([f"CRASHED with code {code}"] if crashed(code) else [])
    failures = [line for line in dict.fromkeys(re.findall(r"^(?:FAILED|ERROR:?|->) .+$", output, re.M)) if not any(test in line for test in dead)]
    if len(failures) > 8:
        failures[6:-1] = [f"... and {len(failures) - 7} more"]
    return lines + failures if lines or failures else output.strip().splitlines()[-8:]


def report(name: str, code: int, output: str, seconds: float) -> bool:
    print(f"{'ok  ' if code == 0 else 'FAIL'} {seconds:6.1f} s  {name}", flush=True)
    if code:
        print("\n".join(f"       {line[:220]}" for line in explain(code, output)), flush=True)
    return code == 0


def test_command(files: list[str]) -> list[str]:
    command = [*PYTHON, "-m", "pytest", "-q", "-rfEs", "-p", "no:cacheprovider", *files]
    if importlib.util.find_spec("xdist") and len(files) != 1:
        # No new process after a crash: it would start with the same test and crash again.
        command += ["-n", str(max(2, os.cpu_count() or 2)), "--dist", "loadfile", "--max-worker-restart=0"]
    return command


def run_tests(files: list[str]) -> bool:
    dead: list[str] = []
    while True:
        name = f"all other tests {len(dead)}" if dead else "tests"
        code, output, seconds = run(name, [*test_command(files), *(f"--deselect={test}" for test in dead)])
        ok = report(name.rstrip(" 0123456789"), code, output, seconds) and not dead
        new = [test for test in crashed_tests(code, output) if test not in dead]
        if not new or len(dead) > 4:
            break
        # The crash also ended the tests that were still waiting.
        print("       Once more without it, for the result of all the others:", flush=True)
        dead += new
    total = re.findall(r"^=*\s*((?:\d+ \w+,? ?)+) in [\d.]+s", output, re.M)
    if total:
        print(f"       {total[-1].strip()}")
    reasons: Counter[str] = Counter()
    for count, reason in re.findall(r"^SKIPPED \[(\d+)\] [^ ]+ (.+)$", output, re.M):
        reasons[reason] += int(count)
    for reason, count in reasons.most_common():
        print(f"       {count} skipped: {reason}")
    return ok


def changed_files() -> list[str]:
    names = []
    for command in (["git", "diff", "--name-only", "-z", "HEAD"], ["git", "ls-files", "-z", "--others", "--exclude-standard"]):
        names += subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True).stdout.split("\0")
    return sorted(filter(None, names))


def tests_of(changed: list[str]) -> list[str]:
    """The changed test files, and every test file that names a changed module or file."""
    names = {Path(name).stem for name in changed if name.endswith(".py") and not name.startswith("tests/")} - {"__init__"}
    names |= {Path(name).name for name in changed if name.startswith((".github/", "scripts/", "installer/", "qa/"))}
    word = re.compile(r"\b(" + "|".join(map(re.escape, sorted(names))) + r")\b") if names else None
    found = {name for name in changed if re.fullmatch(r"tests/test_\w+\.py", name) and (ROOT / name).is_file()}
    for path in (ROOT / "tests").glob("test_*.py"):
        if word and word.search(path.read_text(encoding="utf-8")):
            found.add(path.relative_to(ROOT).as_posix())
    return sorted(found)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fast", action="store_true", help="only the checks that take seconds")
    parser.add_argument("--changed", action="store_true", help="the fast checks and the tests of the changed files")
    args = parser.parse_args()

    # Everything runs even when one check fails, so one round shows all there is to repair.
    passed = [report(name, *run(name, command)) for name, command in FAST.items()]
    if args.changed:
        files = tests_of(changed_files())
        print(f"       {len(files)} test files belong to the changes")
        passed += [run_tests(files)] if files else []
    elif not args.fast:
        passed.append(run_tests([]))
        for name, more in (("screens", []), ("screens with wide letters", ["--wide-letters"])):
            command = [*PYTHON, "scripts/run_offscreen_qa.py", "--output", str(LOGS / name.replace(" ", "-")), *more]
            passed.append(report(name, *run(name, command)))
    print("All checks passed." if all(passed) else "Not in order. The complete output is in .runtime/checks.")
    return 0 if all(passed) else 1


if __name__ == "__main__":
    raise SystemExit(main())
