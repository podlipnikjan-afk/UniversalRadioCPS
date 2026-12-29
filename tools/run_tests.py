"""Run all tests, with each real Tk window test in a fresh Python process."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--basetemp", required=True, type=Path)
    args = parser.parse_args()
    base = args.basetemp.resolve()
    base.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:warnings"]
    # Collect marked GUI tests using pytest itself, including parametrized nodes.
    result = subprocess.run(command + ["--collect-only", "-m", "gui", "tests"],
                            cwd=ROOT, env=env, capture_output=True, encoding="utf-8",
                            errors="replace")
    if result.returncode:
        print(result.stdout, flush=True)
        print(result.stderr, file=sys.stderr, flush=True)
        raise SystemExit(result.returncode)
    nodes = [line.strip() for line in result.stdout.splitlines()
             if line.strip().startswith("tests/") and "::" in line]
    if not nodes or len(nodes) != len(set(nodes)):
        raise SystemExit("Failed to collect unique GUI test nodes; refusing incomplete test run.")
    print(f"Running non-GUI tests, then {len(nodes)} isolated GUI tests.", flush=True)
    subprocess.run(command + ["--basetemp", str(base / "unit"), "-m", "not gui", "tests"],
                   cwd=ROOT, env=env, check=True)
    for index, node in enumerate(nodes):
        print(f"GUI {index+1}/{len(nodes)}: {node}", flush=True)
        subprocess.run(command + ["--basetemp", str(base / f"gui-{index}"), node],
                       cwd=ROOT, env=env, check=True)
    print("All test groups passed.", flush=True)


if __name__ == "__main__":
    main()
