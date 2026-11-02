export const MODEL_TOOL_NAMES = [
  "inspect",
  "profile",
  "detect",
  "propose_plan",
  "verify",
  "ask_user",
] as const;

/** The model-visible inventory. `commit_plan` is deliberately absent. */
export const TOOL_NAMES = MODEL_TOOL_NAMES;

export type ToolName = (typeof MODEL_TOOL_NAMES)[number];

export const EXPECTED = [...MODEL_TOOL_NAMES].sort();

export class ToolInventoryError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ToolInventoryError";
  }
}

export function assertToolInventory(actual: readonly string[]): void {
  const sorted = [...actual].sort();
  if (sorted.length !== EXPECTED.length || sorted.some((name, i) => name !== EXPECTED[i])) {
    throw new ToolInventoryError(
      "STARTUP ASSERTION FAILED: tool inventory must be exactly [" +
        EXPECTED.join(", ") +
        "], got [" +
        sorted.join(", ") +
        "]",
    );
  }
}