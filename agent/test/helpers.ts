import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { PythonBridge } from "../src/python-bridge.ts";

export const repoRoot = resolve(import.meta.dirname, "..", "..");
export const pythonPath = resolve(
  repoRoot,
  ".conda",
  process.platform === "win32" ? "python.exe" : "bin/python3",
);
export const tempRoot = resolve(repoRoot, ".tmp");
mkdirSync(tempRoot, { recursive: true });

export const utf8Env = { ...process.env, PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8" };

/** A real dq workspace built by the real CLI; each test gets its own copy. */
export function makeWorkspace(t, csvText = "id,note\nA,x\nB,y\n") {
  const dir = mkdtempSync(join(tempRoot, "node-bridge-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const source = join(dir, "source.csv");
  writeFileSync(source, csvText, "utf8");
  const workspace = join(dir, "workspace");
  const output = execFileSync(
    pythonPath,
    ["-m", "dq_core.cli", "--workspace", workspace, "--json", "init", "--csv", source],
    { encoding: "utf8", env: utf8Env },
  );
  const payload = JSON.parse(output);
  assert.equal(payload.ok, true, output);
  return { workspace, head: payload.head, dir };
}

export function bridgeFor(workspace, mode = "review", extra = {}) {
  return new PythonBridge({ pythonPath, workspace, mode, ...extra });
}

export function setCellPlan(baseVersion, value = "changed") {
  return {
    plan_version: 1,
    base_version: baseVersion,
    steps: [{
      step_id: "s1",
      op: "set_cell",
      params: { column: "note", value },
      scope: { kind: "rids", rids: [1] },
      evidence_ids: [],
      preconditions: [],
    }],
    cannot_express: null,
    uncertain: null,
  };
}