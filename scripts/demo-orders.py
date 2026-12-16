"""Serve the five-order example locally using the real dq_core review flow."""

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import mkdtemp
from threading import Lock
from uuid import uuid4
import webbrowser

from dq_core.errors import DQError
from dq_core.host import HostControl
from dq_core.session import AgentSession
from dq_core.util import atomic_write_json, sha256_file
from dq_core.workspace import Workspace


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "tests" / "fixtures" / "a2-small.csv"
PAGE = ROOT / "demo" / "orders.html"
OUTPUT = ROOT / ".tmp" / "order-demo"
PROTECTED = ["order_id", "order_date", "country", "status"]


def normalize(column, operations):
    return {
        "step_id": f"normalize_{column}",
        "op": "normalize_text",
        "params": {"column": column, "operations": operations},
        "scope": {"kind": "all"},
    }


class OrderDemo:
    def __init__(self):
        self.id = uuid4().hex
        self.root = Path(mkdtemp(prefix="run-", dir=OUTPUT))
        self.workspace = Workspace.create(self.root / "workspace", SOURCE, protected_columns=PROTECTED)
        self.session = AgentSession(self.workspace, autonomy="review")
        self.host = HostControl(self.workspace)
        self.base = self.workspace.current_head()
        self.columns = [column for column in self.workspace.load_version(self.base).columns if column != "_rid"]
        self.original = self.rows(self.base)
        self.stage = "source"
        self.preview = None
        self.decisions = []
        self.committed = None
        self.result = None

    def rows(self, version):
        return self.workspace.load_version(version).frame[self.columns].to_dict("records")

    def snapshot(self):
        return {
            "run": self.id,
            "stage": self.stage,
            "columns": self.columns,
            "rows": self.original if self.result is None else self.result["rows"],
            "preview": self.preview,
            "decisions": self.decisions,
            "result": self.result,
        }

    def build_preview(self, stage):
        steps = [normalize("email", ["strip", "casefold"])]
        if stage == "wide":
            steps.append(normalize("customer_name", ["casefold"]))
        proposal = self.session.propose_plan({"plan_version": 1, "base_version": self.base, "steps": steps})
        view = self.host.diff_view(self.session, proposal["proposal_id"])
        self.preview = {
            "id": proposal["proposal_id"],
            "hash": view["preview_hash"],
            "changes": [
                {**change, "order": self.original[change["rid"] - 1]["order_id"]}
                for change in view["diff_rows"]
            ],
        }
        self.stage = stage

    def action(self, action, code):
        if action == "preview" and self.stage == "source":
            self.build_preview("wide")
        elif action == "reject" and self.stage == "wide":
            rejected = self.preview
            self.build_preview("narrow")
            self.decisions.append({"proposal": rejected["id"], "decision": "rejected", "head": self.base})
        elif action == "approve" and self.stage == "narrow":
            if not isinstance(code, str) or code.strip().lower() != self.preview["hash"][:6]:
                raise ValueError("审批码不匹配，请核对卡片上的 6 位字符。")
            self.finish()
        else:
            raise ValueError("当前步骤已更新，请按页面上的操作继续。")
        return self.snapshot()

    def finish(self):
        if self.committed is None:
            self.committed = self.host.approve_and_commit(
                self.session, self.preview["id"], expected_preview_hash=self.preview["hash"],
            )
        version = self.committed["version"]
        result_rows = self.rows(version)
        expected = [{**row, "email": row["email"].strip().lower()} for row in self.original]
        verification = self.session.verify([
            {"kind": "row_delta_eq", "value": 0},
            {"kind": "columns_exist", "columns": self.columns},
            {"kind": "protected_unchanged", "columns": [*PROTECTED, "customer_name"]},
        ], version=version)
        patch = self.host.patch_summary(version)
        if (
            not verification["ok"]
            or result_rows != expected
            or patch["cell_count"] != len(self.preview["changes"])
            or sha256_file(SOURCE) != self.workspace.source_sha256()
        ):
            raise ValueError("本次结果未通过样例核对，请重新开始。")
        report = {
            "case": "five-order-email-cleanup",
            "model": "scripted",
            "input_sha256": self.workspace.source_sha256(),
            "base_version": self.base,
            "version": version,
            "decisions": [*self.decisions, {"proposal": self.preview["id"], "decision": "approved", "head": version}],
            "rows": len(result_rows),
            "columns": self.columns,
            "changes": self.preview["changes"],
            "patch": patch,
            "verification": verification,
            "matches_expected_rows": True,
        }
        csv = self.workspace.load_version(version).frame[self.columns].to_csv(index=False)
        (self.root / "orders-result.csv").write_text(csv, encoding="utf-8-sig", newline="")
        atomic_write_json(self.root / "orders-report.json", report)
        self.result = {"rows": result_rows, "report": report, "csv": csv}
        self.decisions = report["decisions"]
        self.stage = "result"
        print(f"Saved run: {self.root}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="open the demo in the default browser")
    args = parser.parse_args()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    runs = {}
    lock = Lock()

    class Handler(BaseHTTPRequestHandler):
        def send_bytes(self, status, content, content_type):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(content)

        def send_json(self, status, data):
            self.send_bytes(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def do_GET(self):
            if self.path == "/":
                self.send_bytes(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path not in ("/api/start", "/api/action"):
                self.send_error(404)
                return
            if self.headers.get_content_type() != "application/json":
                self.send_error(415)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 2048:
                    raise ValueError("请求大小无效。")
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError("请求格式无效。")
                with lock:
                    if self.path == "/api/start":
                        run = OrderDemo()
                        runs[run.id] = run
                        state = run.snapshot()
                    else:
                        run_id = body.get("run")
                        if not isinstance(run_id, str) or run_id not in runs:
                            raise ValueError("试用会话已结束，请重新开始。")
                        state = runs[run_id].action(body.get("action"), body.get("code"))
                    self.send_json(200, state)
            except (DQError, ValueError) as error:
                self.send_json(400, {"error": str(error)})
            except OSError as error:
                print(error, flush=True)
                self.send_json(500, {"error": "读取或保存本地文件失败，请检查启动窗口。"})

    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        print(f"Order demo: {url}", flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
