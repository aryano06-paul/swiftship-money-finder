"""One command that checks everything.

    python tools/check_all.py

Prints one PASS or FAIL line per step and exits with an error if anything failed.
"""

import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from pipeline import db, ingest  # noqa: E402
from pipeline.run import build  # noqa: E402

DATA_TABLES = ["raw_records", "orders", "tracking_events", "billing_records", "rate_card", "quarantine", "exceptions"]
SECRET = re.compile(r"AKIA[0-9A-Z]{16}|gh[pousr]_\w{20,}|github_pat_\w+|sk-[\w-]{20,}|AIza[\w-]{30,}|xox[abpr]-\w+|"
                    r"-----BEGIN [A-Z ]*PRIVATE KEY|(?i:password|api_key|secret_key|access_token)\s*[:=]\s*['\"][^'\"]{6,}")
LEFTOVER = re.compile(r"\bTODO\b|\bFIXME\b|\bTBD\b|lorem ipsum|your[- ](?:name|company) here", re.IGNORECASE)
DESIGN_SAMPLES = re.compile(r"\$8,240|\$4,350|\$2,650|\$1,240|\$1,900|\$3,100|\$4,680|\$2,310|#101\b|\b7 of 22\b|\b3 of 21\b|\b1 of 17\b")
FORBIDDEN_FILES = re.compile(r"^(private/|\.claude/|\.venv/)|\.pdf$|\.db|AUTOPILOT|PROMPT\.md|design\.png")
# These files contain the search words themselves, because looking for them is their job.
SEARCHERS = {"tools/check_all.py", "tools/verify_outputs.py", "tests/test_documents.py"}
LIVE_LINK_PLACEHOLDER = "add after deployment"


def run(*command: str) -> tuple[bool, str]:
    result = subprocess.run([sys.executable, *command], cwd=config.ROOT, capture_output=True, text=True, encoding="utf-8")
    return result.returncode == 0, (result.stdout + result.stderr).strip()


def seed_is_unchanged() -> tuple[bool, str]:
    with tempfile.TemporaryDirectory() as folder:
        ok, text = run("seed/generate_seed.py", folder)
        if not ok:
            return False, text
        changed = [f.name for f in Path(folder).iterdir() if f.read_bytes() != (config.SEED_DIR / f.name).read_bytes()]
    return not changed, f"changed: {changed}" if changed else "5 files are identical"


def loading_twice_is_safe() -> tuple[bool, str]:
    def counts(conn) -> dict[str, int]:
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in DATA_TABLES}
    with tempfile.TemporaryDirectory() as folder:
        conn = db.connect(Path(folder) / "check.db")
        build(conn)
        first = counts(conn)
        results = ingest.load_folder(conn, config.SEED_DIR)
        build(conn)
        second = counts(conn)
        conn.close()
    balanced = all(r.read == r.loaded + r.skipped + r.quarantined and r.loaded == 0 for r in results)
    return first == second and balanced, ", ".join(f"{name} {count}" for name, count in second.items())


def tests_pass() -> tuple[bool, str]:
    ok, text = run("-m", "pytest", "-q")
    # A skipped test is not a passed test.
    return ok and "skipped" not in text.split("\n")[-1], text.split("\n")[-1] if ok else text


def outputs_are_true() -> tuple[bool, str]:
    ok, text = run("tools/verify_outputs.py")
    return ok, " ".join(text.split()) if ok else text


def browser_works() -> tuple[bool, str]:
    ok, text = run("tools/browser_check.py")
    return ok, " ".join(text.split()) if ok else text


def committed_files_are_clean() -> tuple[bool, str]:
    listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=config.ROOT,
                            capture_output=True, text=True, check=True).stdout.split("\n")
    files = [name for name in listed if name and (config.ROOT / name).exists()]
    problems = [f"{name} must not be committed" for name in files if FORBIDDEN_FILES.search(name)]
    placeholders = 0
    for name in files:
        for number, line in enumerate((config.ROOT / name).read_text(encoding="utf-8").split("\n"), 1):
            if SECRET.search(line):
                problems.append(f"{name}:{number} looks like a secret")
            if name in SEARCHERS:
                continue
            if found := LEFTOVER.search(line) or DESIGN_SAMPLES.search(line):
                problems.append(f"{name}:{number} contains {found.group(0)}")
            if LIVE_LINK_PLACEHOLDER in line and name != "DEPLOY.md":
                placeholders += 1
    if placeholders > 1:
        problems.append("the live link placeholder appears more than once")
    return not problems, "\n".join(problems) or f"{len(files)} files searched"


STEPS: list[tuple[str, Callable[[], tuple[bool, str]]]] = [
    ("Seed files are reproducible", seed_is_unchanged),
    ("Loading twice changes nothing", loading_twice_is_safe),
    ("All tests", tests_pass),
    ("Documents match the database", outputs_are_true),
    ("Dashboard in a real browser", browser_works),
    ("No secrets or leftovers", committed_files_are_clean),
]


def main() -> int:
    failed = 0
    for name, step in STEPS:
        try:
            ok, detail = step()
        except Exception as error:   # one broken step must not hide the others
            ok, detail = False, f"{type(error).__name__}: {error}"
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}", flush=True)
        failed += not ok
    print(f"\n{'Everything passed.' if not failed else f'{failed} of {len(STEPS)} steps failed.'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
