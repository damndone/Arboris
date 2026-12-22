import { apiUrl, readResponse } from "../api";
import type { Schema } from "../apiTypes";

export type LauncherMessage = Schema<"LauncherMessage">;
export type LauncherAgentReply = Schema<"LauncherAgentReply">;
export type LauncherProjectProposal = Schema<"LauncherProjectProposal">;

export async function sendLauncherTurn(
  messages: LauncherMessage[],
  signal?: AbortSignal,
): Promise<LauncherAgentReply> {
  const response = await fetch(apiUrl("/agent/launcher/turns"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ messages }),
    signal,
  });
  return readResponse<LauncherAgentReply>(response);
}
