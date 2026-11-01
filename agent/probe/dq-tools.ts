import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

const DOMAIN_TOOLS = ["inspect", "profile", "detect", "propose_plan", "commit_plan", "verify", "ask_user"];

export default function (pi: ExtensionAPI) {
  for (const name of DOMAIN_TOOLS) {
    pi.registerTool({
      name,
      label: name,
      description: "probe stub for " + name,
      parameters: Type.Object({ note: Type.Optional(Type.String()) }),
      async execute(_id, params) {
        return {
          content: [{ type: "text" as const, text: name + ":executed:" + JSON.stringify(params ?? {}) }],
        };
      },
    });
  }
}