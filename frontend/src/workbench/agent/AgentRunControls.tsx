import { useEffect, useState } from "react";
import { agentText } from "./agentModeControls";
import { applyMode } from "../../workspace/agent/AgentModeMenu";
import { useAgentSurfaceOptional } from "./AgentSurfaceContext";

export function agentTurnActive(agent: {isSubmitting:boolean;sessionStatus:string;confirmationBusyId?:string|null}) {
  return agent.isSubmitting || agent.confirmationBusyId != null || ["running","working","cancelling"].includes(agent.sessionStatus.toLowerCase());
}
export function stopAgentTurn(abort: () => Promise<void>, input: HTMLTextAreaElement | null) {
  input?.focus({ preventScroll: true });
  void abort();
}

export function AgentRunControls() {
  const agent = useAgentSurfaceOptional();
  const [delivery,setDelivery] = useState<""|"steer"|"follow_up">("");
  const active = agent ? agentTurnActive(agent) : false;
  useEffect(() => { setDelivery(""); }, [agent?.sessionId, active]);
  if (!agent?.setExecutionMode) return null;
  const turns = agent.durableTurns ?? [];
  return <div className="wb-agent-run-controls">
    <label>{agentText("Mode", "模式")} <select aria-label={agentText("Agent execution mode", "Agent 执行模式")} value={agent.executionMode ?? "ask"} title={active ? "Mode for next turn" : undefined} onChange={e => applyMode(agent, e.target.value === "auto" ? "auto" : "review")}>
      <option value="ask">{agent.executionMode !== "auto" && agent.executionPolicy === "auto_read_only"
        ? agentText("Run read-only analyses", "自动运行只读分析") : agentText("Ask every step", "逐项确认操作")}</option>
      <option value="auto">{agentText("Auto within approved plan", "在已批准计划内自动执行")}</option>
    </select></label>
    {active && agent.queueTurnMessage && !agent.prompt.trim().startsWith("/") && <>
      <select aria-label="Active-turn message delivery" value={delivery} onChange={e => setDelivery(e.target.value as typeof delivery)}>
        <option value="">Choose message delivery…</option><option value="steer">Steer current turn</option><option value="follow_up">Queue follow-up</option>
      </select>
      <button disabled={!delivery || !agent.prompt.trim() || agent.queueMessageBusy} onClick={() => {
        if (delivery) void agent.queueTurnMessage?.(delivery,agent.prompt);
      }}>Send active-turn message</button>
    </>}
    {!active && turns.map(turn => <div key={turn.turn_id}>
      <span>Unfinished turn: {turn.status}{turn.requires_reconcile ? " · reconciliation required" : ""}</span>
      <button onClick={() => void agent.resumeTurn?.(turn.turn_id)}>Resume original turn</button>
      {agent.endTurn && ["running", "interrupted"].includes(turn.status) && <button onClick={() => void agent.endTurn?.(turn.turn_id)}>End turn</button>}
      <small>The server verifies whether the original owner is still running before recovery.</small>
    </div>)}
    {!active && turns.length > 0 && agent.sessionId && <small>Resuming starts a model request.</small>}
    {agent.queueMessageNotice && <span role="status">{agent.queueMessageNotice}</span>}
  </div>;
}
