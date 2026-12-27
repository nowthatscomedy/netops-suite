"""Prepare changed files for the user's Windows folder and check what arrived.

    python pc_copy.py plan   --base DIR                     changed files since the last copy, 50 a call
    python pc_copy.py pack   --base DIR --pc DIR --out DIR   copies with the line ends of the PC, in numbered folders
    python pc_copy.py verify --pc DIR                        compare what is on the PC now with this repository

--base: the state that the PC had after the last copy (a folder, for a first copy a checkout of the released version)
--pc:   the files fetched from the PC, in the same folder structure
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from scripts.guide_capture_fingerprint import picture_bytes  # noqa: E402

PER_CALL = 50
ONLY_BY_GIT = (".github/workflows/", ".claude/")  # the file bridge refuses these


def same(left: bytes, right: bytes) -> bool:
    """Equal apart from line ends, and from the proof of origin that the bridge adds to pictures."""
    if b"\0" in left[:4096] or b"\0" in right[:4096]:
        return picture_bytes(left) == picture_bytes(right)
    return left.replace(b"\r\n", b"\n") == right.replace(b"\r\n", b"\n")


def files(root: Path) -> dict[str, Path]:
    if root == ROOT:
        listing = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"], capture_output=True, text=True, encoding="utf-8", check=True
        ).stdout
        return {name: ROOT / name for name in listing.split("\0") if name and (ROOT / name).is_file()}
    return {path.relative_to(root).as_posix(): path for path in root.rglob("*") if path.is_file() and ".git" not in path.parts and "__pycache__" not in path.parts}


def changed(base: Path) -> tuple[list[str], list[str]]:
    old, new = files(base), files(ROOT)
    different = [name for name, path in new.items() if name not in old or not same(path.read_bytes(), old[name].read_bytes())]
    gone = sorted(set(old) - set(new))
    ignored = subprocess.run(["git", "-C", str(ROOT), "check-ignore", "--stdin"], input="\n".join(gone), capture_output=True, text=True, encoding="utf-8").stdout
    return sorted(different), [name for name in gone if name not in ignored.splitlines()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("plan", "pack", "verify"))
    parser.add_argument("--base", type=Path)
    parser.add_argument("--pc", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    if args.action == "verify":
        wrong = [name for name, path in files(args.pc).items() if not (ROOT / name).is_file() or not same(path.read_bytes(), (ROOT / name).read_bytes())]
        print("\n".join(f"different: {name}" for name in wrong) or f"all {len(files(args.pc))} files are the same")
        return 1 if wrong else 0

    names, removed = changed(args.base)
    by_git = [name for name in names if name.startswith(ONLY_BY_GIT)]
    names = [name for name in names if name not in by_git]
    if args.action == "plan":
        for start in range(0, len(names), PER_CALL):
            print(f"-- call {start // PER_CALL + 1}", *names[start : start + PER_CALL], sep="\n")
    else:
        own_changes = [
            name for name in names
            if (args.pc / name).is_file() and (args.base / name).is_file() and not same((args.pc / name).read_bytes(), (args.base / name).read_bytes())
        ]
        if own_changes:
            print("The user changed these files himself; ask before replacing them:", *own_changes, sep="\n  ")
            return 1
        for number, name in enumerate(names):
            target = args.out / str(number // PER_CALL + 1) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            content = (ROOT / name).read_bytes()
            there = (args.pc / name).read_bytes() if (args.pc / name).is_file() else b"\r\n"
            if b"\0" in content[:4096]:
                shutil.copy2(ROOT / name, target)
            else:
                target.write_bytes(content.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n") if b"\r\n" in there else content)
        print(f"{len(names)} files in {(len(names) - 1) // PER_CALL + 1} folders of {args.out}")
    print(*(f"deleted since the last copy: {name}" for name in removed), *(f"only with git pull: {name}" for name in by_git), sep="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
