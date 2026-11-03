/**
 * Audit JSONL formatting shared by the recording CLI and the replayer.
 *
 * `tool.start.args` is a JSON string for human-readable logs. It is clipped at
 * 40k by default; `args_truncated` records that fact so replay can fail closed
 * instead of silently executing a partial argument set.
 */
import { createHash } from "node:crypto";

export const AUDIT_ARG_LIMIT = 40_000;
export const AUDIT_CLIP_MARKER = "\n... [ clipped ]";

function escapeForDisplay(value: string): string {
  return value
    .replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F]/g, (character) => {
      return "\\u" + character.charCodeAt(0).toString(16).padStart(4, "0");
    })
    .replace(/[\u061C\u200E\u200F\u202A-\u202E\u2066-\u2069]/g, (character) => {
      return "\\u" + character.charCodeAt(0).toString(16).padStart(4, "0");
    });
}

export function displayJson(value: unknown): string {
  try {
    return escapeForDisplay(JSON.stringify(value, null, 2) ?? String(value));
  } catch {
    return escapeForDisplay(String(value));
  }
}

export function clipAudit(value: unknown, limit = AUDIT_ARG_LIMIT): string {
  const text = displayJson(value);
  return text.length <= limit ? text : text.slice(0, limit) + AUDIT_CLIP_MARKER;
}

export function isClippedAudit(text: string): boolean {
  return text.endsWith(AUDIT_CLIP_MARKER);
}

export function sha256Json(value: unknown): string {
  return createHash("sha256").update(JSON.stringify(value ?? null)).digest("hex");
}

export function sha256Text(value: string): string {
  return createHash("sha256").update(value, "utf8").digest("hex");
}
