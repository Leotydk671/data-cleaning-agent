/** Shared CLI error classes so the terminal layer and shell agree on EOF and usage errors. */

export class CliEofError extends Error {
  constructor() {
    super("terminal input ended");
    this.name = "CliEofError";
  }
}

export class CliUsageError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "CliUsageError";
  }
}
