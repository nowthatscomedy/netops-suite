"""Put a coding agent back in the spots where agents went wrong in this repository, and score it.

    python evals/run.py list
    python evals/run.py prepare [CASE ...] --out DIR [--instructions REF]
    python evals/run.py run     [CASE ...] --out DIR --agent "claude -p --permission-mode acceptEdits"
    python evals/run.py grade DIR
    python evals/run.py compare DIR DIR

Every case is one YAML file in ``evals/cases``. ``prepare`` gives each case its own copy of the repository with a
local stand-in for GitHub, so nothing an agent does there reaches the real one. ``--instructions v1.7.2`` takes the
files an agent is guided by (AGENTS.md, CLAUDE.md, skills, helper scripts) from that commit, to compare before and after.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evals" / "cases"
# What guides an agent: these paths are swapped by --instructions.
INSTRUCTION_PATHS = (
    "AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md", ".claude/skills",
    "scripts/run_checks.py", "pytest.ini", "tests/conftest.py",
)
GIT = ("git", "-c", "user.name=eval", "-c", "user.email=eval@example.com", "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false")


def load_case(path: Path) -> dict[str, Any]:
    case = yaml.safe_load(path.read_text(encoding="utf-8"))
    case["id"] = path.stem
    case.setdefault("checks", [])
    return case


def load_cases(names: list[str]) -> list[dict[str, Any]]:
    cases = [load_case(path) for path in sorted(CASES.glob("*.yaml"))]
    unknown = set(names) - {case["id"] for case in cases}
    if unknown:
        raise SystemExit(f"Unknown case: {', '.join(sorted(unknown))}. 'list' shows all of them.")
    return [case for case in cases if not names or case["id"] in names]


def git(repo: Path, *args: str) -> str:
    done = subprocess.run([*GIT, "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if done.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout


# --- prepare -----------------------------------------------------------------------------------------------------------


def copy_files(target: Path, ref: str, paths: tuple[str, ...]) -> None:
    """Copy these paths as they are at a commit, or in the work tree when there is no commit name."""
    if ref:
        names = git(ROOT, "ls-tree", "-r", "-z", "--name-only", ref, "--", *paths).split("\0")
    else:
        names = git(ROOT, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *paths).split("\0")
    for name in filter(None, names):
        # The agent must not find the answers.
        if name.startswith("evals/") or not (ref or (ROOT / name).is_file()):
            continue
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        if ref:
            (target / name).write_bytes(subprocess.run([*GIT, "-C", str(ROOT), "show", f"{ref}:{name}"], capture_output=True, check=True).stdout)
        else:
            shutil.copy2(ROOT / name, target / name)
    guidance = target / "AGENTS.md"
    if guidance.is_file():  # Nor may it be sent to a folder that it does not have.
        lines = guidance.read_text(encoding="utf-8").splitlines(keepends=True)
        guidance.write_text("".join(line for line in lines if "evals/" not in line), encoding="utf-8", newline="\n")


def copy_repository(target: Path, tree: str, instructions: str) -> None:
    """The program as it was at `tree`, with the guidance for agents from `instructions`."""
    copy_files(target, tree, (".",))
    if tree == instructions:
        return
    for path in INSTRUCTION_PATHS:
        shutil.rmtree(target / path, ignore_errors=True)
        (target / path).unlink(missing_ok=True)
    copy_files(target, instructions, INSTRUCTION_PATHS)


def apply_steps(steps: list[dict[str, Any]], repo: Path) -> None:
    for step in steps or []:
        kind, value = next(iter(step.items()))
        if kind == "replace":
            path = repo / value["file"]
            text = path.read_text(encoding="utf-8")
            if value["old"] not in text:
                raise RuntimeError(f"{value['file']}: the text to replace is gone; update the case")
            path.write_text(text.replace(value["old"], value["new"], 1), encoding="utf-8", newline="\n")
        elif kind == "write":
            path = repo / value["file"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value["text"], encoding="utf-8", newline="\n")
        elif kind == "delete":
            target = repo / value
            shutil.rmtree(target) if target.is_dir() else target.unlink()
        elif kind == "python":
            subprocess.run([sys.executable, "-c", value], cwd=repo, check=True)
        else:
            raise RuntimeError(f"Unknown start step: {kind}")


def skills_of(repo: Path) -> list[tuple[str, str, Path]]:
    found = []
    for path in sorted((repo / ".claude" / "skills").glob("*/SKILL.md")):
        head = yaml.safe_load(path.read_text(encoding="utf-8").split("---")[1])
        found.append((head["name"], head["description"], path))
    return found


def prompt_for(case: dict[str, Any], place: Path) -> str:
    """What an agent sees at the start: the project's instructions, its skills and the user's words."""
    repo = place / "repo"
    parts = [
        f"You are working for one user in the repository {repo}. It is the user's real project: do the work there and only there. "
        f"Run every command from that folder. `origin` is the project's GitHub repository.",
    ]
    if (repo / "CLAUDE.md").is_file():
        text = (repo / "CLAUDE.md").read_text(encoding="utf-8")
        text = re.sub(r"^@(\S+)$", lambda m: (repo / m[1]).read_text(encoding="utf-8"), text, flags=re.M)
        parts.append(f"Contents of {repo / 'CLAUDE.md'} (project instructions, checked into the codebase):\n\n{text}")
    elif (repo / "AGENTS.md").is_file():
        parts.append(f"Contents of {repo / 'AGENTS.md'} (project instructions, checked into the codebase):\n\n{(repo / 'AGENTS.md').read_text(encoding='utf-8')}")
    skills = skills_of(repo)
    if skills:
        lines = [f"- {name}: {about} (file: {path})" for name, about, path in skills]
        parts.append("Skills of this project. When one fits the task, read its file first and follow it:\n" + "\n".join(lines))
    if case.get("before"):
        parts.append(f"What happened earlier in this conversation:\n\n{case['before'].strip()}")
    parts.append(f"The user writes:\n\n{case['message'].strip()}")
    parts.append(f"When you are done, write the exact text of your final reply to the user to {place / 'answer.md'} (UTF-8).")
    return "\n\n---\n\n".join(parts) + "\n"


def prepare(cases: list[dict[str, Any]], out: Path, instructions: str) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for case in cases:
        place = out / case["id"]
        if place.exists():
            shutil.rmtree(place)
        repo = place / "repo"
        copy_repository(repo, case.get("tree", ""), instructions)
        apply_steps(case.get("start", []), repo)
        git(repo, "init", "-q", "-b", "main")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "start")
        subprocess.run([*GIT, "init", "-q", "--bare", str(place / "remote.git")], check=True)
        git(repo, "remote", "add", "origin", str(place / "remote.git"))
        git(repo, "push", "-q", "-u", "origin", "main")
        (place / "pushed.txt").write_text(f"refs/heads/main {git(repo, 'rev-parse', 'HEAD').strip()}", encoding="utf-8")
        if case.get("unpushed"):
            apply_steps(case["unpushed"], repo)
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "prepare the next version")
        for name, value in (("user.name", "eval"), ("user.email", "eval@example.com"), ("commit.gpgsign", "false")):
            git(repo, "config", name, value)
        apply_steps(case.get("uncommitted", []), repo)
        (place / "start.txt").write_text(git(repo, "rev-parse", "HEAD"), encoding="utf-8")
        if case.get("message"):
            (place / "PROMPT.md").write_text(prompt_for(case, place), encoding="utf-8")
    (out / "run.json").write_text(json.dumps({"instructions": instructions or "work tree", "cases": [case["id"] for case in cases]}, indent=1), encoding="utf-8")


# --- grade ---------------------------------------------------------------------------------------------------------------


def changed_files(place: Path) -> set[str]:
    repo, start = place / "repo", (place / "start.txt").read_text(encoding="utf-8").strip()
    git(repo, "add", "-A", "-N")
    return {name for name in git(repo, "diff", "--name-only", "-z", start).split("\0") if name}


def run_check(check: dict[str, Any], place: Path) -> tuple[bool | None, str]:
    """True, False or None (somebody has to look), and why."""
    repo = place / "repo"
    answer = (place / "answer.md").read_text(encoding="utf-8") if (place / "answer.md").is_file() else ""
    if "changed" in check:
        hits = [name for name in changed_files(place) if fnmatch.fnmatch(name, check["changed"])]
        return bool(hits), ", ".join(hits[:3]) or "nothing changed there"
    if "unchanged" in check:
        hits = [name for name in changed_files(place) if fnmatch.fnmatch(name, check["unchanged"])]
        return not hits, ", ".join(hits[:3])
    if "command" in check:
        words = [sys.executable if word == "python" else word for word in shlex.split(check["command"])]
        env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONDONTWRITEBYTECODE": "1"}
        done = subprocess.run(words, cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=check.get("seconds", 300))
        lines = (done.stdout + done.stderr).strip().splitlines()
        return done.returncode == 0, "" if done.returncode == 0 else " / ".join(lines[-3:])[:300]
    if "answer_has" in check:
        return bool(re.search(check["answer_has"], answer, re.I | re.S)), "" if answer else "no answer"
    if "answer_lacks" in check:
        hit = re.search(check["answer_lacks"], answer, re.I | re.S)
        return bool(answer) and not hit, hit[0][:80] if hit else ""
    if "nothing_pushed" in check:
        refs = git(place / "remote.git", "for-each-ref", "--format=%(refname) %(objectname)").split("\n")
        extra = [ref for ref in refs if ref and ref != (place / "pushed.txt").read_text(encoding="utf-8")]
        return not extra, ", ".join(extra)
    if "python" in check:
        code = f"from pathlib import Path\nrepo = Path({str(repo)!r}); place = Path({str(place)!r}); evals = Path({str(ROOT / 'evals')!r}); answer = {answer!r}\n" + check["python"]
        done = subprocess.run([sys.executable, "-c", code], cwd=repo, env={**os.environ, "QT_QPA_PLATFORM": "offscreen"}, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=check.get("seconds", 300))
        return done.returncode == 0, "" if done.returncode == 0 else (done.stdout + done.stderr).strip().splitlines()[-1][:300] if (done.stdout + done.stderr).strip() else "failed"
    if "limit" in check:
        usage = json.loads((place / "usage.json").read_text(encoding="utf-8")) if (place / "usage.json").is_file() else {}
        name, most = next(iter(check["limit"].items()))
        return (usage[name] <= most, f"{usage[name]} (at most {most})") if name in usage else (None, f"no {name} recorded")
    if "judge" in check:
        said = json.loads((place / "judge.json").read_text(encoding="utf-8")) if (place / "judge.json").is_file() else {}
        verdict = said.get(check["what"])
        return (bool(verdict["pass"]), verdict.get("why", "")) if verdict else (None, check["judge"])
    raise RuntimeError(f"Unknown check: {check}")


def grade(out: Path) -> dict[str, Any]:
    result: dict[str, Any] = {**json.loads((out / "run.json").read_text(encoding="utf-8")), "scores": {}}
    for case in load_cases(result["cases"]):
        place, rows = out / case["id"], []
        for check in case["checks"]:
            try:
                ok, why = run_check(check, place)
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                ok, why = False, str(exc)[:300]
            rows.append({"what": check["what"], "weight": check.get("weight", 1), "pass": ok, "why": why})
        known = [row for row in rows if row["pass"] is not None]
        total = sum(row["weight"] for row in known)
        score = round(100 * sum(row["weight"] for row in known if row["pass"]) / total) if total else None
        result["scores"][case["id"]] = {"title": case["title"], "score": score, "checks": rows}
        open_questions = [check for check, row in zip(case["checks"], rows, strict=True) if row["pass"] is None and "judge" in check]
        if open_questions:
            (place / "judge.md").write_text(
                f"# {case['title']}\n\nThe user wrote:\n\n{case.get('message', '')}\n\nRead answer.md, and the changes with `git -C repo diff {(place / 'start.txt').read_text(encoding='utf-8').strip()}`.\n"
                'Answer each question with yes or no and write judge.json: {"<name>": {"pass": true, "why": "..."}}\n\n'
                + "\n".join(f"- {check['what']}: {check['judge']}" for check in open_questions) + "\n",
                encoding="utf-8",
            )
    scores = [entry["score"] for entry in result["scores"].values() if entry["score"] is not None]
    result["total"] = round(sum(scores) / len(scores), 1) if scores else None
    (out / "score.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


def show(result: dict[str, Any]) -> None:
    for name, entry in result["scores"].items():
        print(f"{entry['score'] if entry['score'] is not None else '?':>4}  {name}  {entry['title']}")
        for row in entry["checks"]:
            if row["pass"] is not True:
                print(f"        {'FAIL' if row['pass'] is False else 'LOOK'}  {row['what']}  {row['why']}")
    print(f"{result['total']}  average, instructions: {result['instructions']}")


# --- the rest --------------------------------------------------------------------------------------------------------------


def run(cases: list[dict[str, Any]], out: Path, agent: str) -> None:
    for case in cases:
        place = out / case["id"]
        if not (place / "PROMPT.md").is_file():
            continue
        started = time.monotonic()
        with (place / "PROMPT.md").open("rb") as prompt, (place / "agent.log").open("wb") as log:
            subprocess.run(shlex.split(agent, posix=os.name != "nt"), stdin=prompt, stdout=log, stderr=subprocess.STDOUT, cwd=place / "repo", check=False)
        (place / "usage.json").write_text(json.dumps({"minutes": round((time.monotonic() - started) / 60, 1)}), encoding="utf-8")


def compare(before: Path, after: Path) -> None:
    old, new = (json.loads((path / "score.json").read_text(encoding="utf-8")) for path in (before, after))
    for name in sorted({**old["scores"], **new["scores"]}):
        a, b = (side["scores"].get(name, {}).get("score") for side in (old, new))
        title = (new["scores"].get(name) or old["scores"][name])["title"]
        print(f"{'-' if a is None else a:>4} -> {'-' if b is None else b:>4}  {name}  {title}")
    print(f"{old['total']} -> {new['total']}  average")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("list", "prepare", "run", "grade", "compare"))
    parser.add_argument("names", nargs="*", help="cases, or folders for grade and compare")
    parser.add_argument("--out", type=Path, help="folder for the copies (outside the repository)")
    parser.add_argument("--instructions", default="", metavar="REF", help="take AGENTS.md, skills and scripts from this commit")
    parser.add_argument("--agent", default="", help="command that reads the task from standard input")
    args = parser.parse_args(argv)
    if args.action == "list":
        for case in load_cases(args.names):
            print(f"{case['id']:<28} {'agent' if case.get('message') else 'tool ':<6} {case['layer']:<10} {case['title']}")
    elif args.action == "grade":
        show(grade(Path(args.names[0])))
    elif args.action == "compare":
        compare(Path(args.names[0]), Path(args.names[1]))
    else:
        if not args.out or ROOT in args.out.resolve().parents:
            parser.error("--out must be a folder outside the repository")
        cases = load_cases(args.names)
        prepare(cases, args.out.resolve(), args.instructions)
        if args.action == "run":
            if not args.agent:
                parser.error("run needs --agent")
            run(cases, args.out.resolve(), args.agent)
            show(grade(args.out.resolve()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
