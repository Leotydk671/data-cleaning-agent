"""Run the demo's local regression checks with a scripted model."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    node_name = "node.exe" if os.name == "nt" else "node"
    bundled_node = ROOT / ".tools" / "node" / node_name
    node = str(bundled_node) if bundled_node.is_file() else shutil.which("node")
    if node is None:
        print("Node.js 22.18+ was not found in .tools/node or PATH.", file=sys.stderr)
        return 1

    temp_root = ROOT / ".tmp"
    temp_root.mkdir(exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="demo-check-", dir=temp_root))
    print(f"Demo checks (local scripted model). Logs: {run_dir}", flush=True)

    env = os.environ.copy()
    env.update(DQ_PYTHON=sys.executable, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    checks = [
        (
            "Python approval cards and reports",
            ROOT,
            [
                sys.executable, "-m", "pytest", "-o", "addopts=", "-q",
                f"--basetemp={run_dir / 'pytest'}",
                "tests/test_approval_view.py", "tests/test_a2_report.py",
            ],
            "python.log",
        ),
        (
            "Agent CLI, terminal UI and approval rendering",
            ROOT / "agent",
            [
                node, "--test", "--test-reporter=tap",
                "test/cli.test.ts", "test/approval-render.test.ts",
                "test/terminal-render.test.ts", "test/terminal-ui.test.ts",
            ],
            "node.log",
        ),
    ]
    failed = False
    for label, cwd, command, log_name in checks:
        print(f"Running {label}...", flush=True)
        log_path = run_dir / log_name
        with log_path.open("wb") as log:
            result = subprocess.run(command, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT)
        if result.returncode:
            failed = True
            print(f"FAIL {label} (exit {result.returncode}). See {log_path}", flush=True)
        else:
            print(f"PASS {label}. See {log_path}", flush=True)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
