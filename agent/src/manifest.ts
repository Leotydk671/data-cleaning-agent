export const TOOL_NAMES = [
  "inspect",
  "profile",
  "detect",
  "propose_plan",
  "commit_plan",
  "verify",
  "ask_user",
] as const;

export type ToolName = (typeof TOOL_NAMES)[number];

export const EXPECTED = [...TOOL_NAMES].sort();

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