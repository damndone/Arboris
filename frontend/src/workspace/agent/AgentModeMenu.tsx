// v1.9.1 — one control for how far the Agent may go on its own. It replaces the
// "Mode" select (ask / auto) and the "Review first" toggle (proposal_only /
// auto_read_only), which together had three meaningful states. Shift+Tab in the
// composer cycles them, as in Claude Code.

import { useId } from "react";
import { InfoHint } from "../../theme/InfoHint";
import { agentText } from "../../workbench/agent/agentModeControls";
import { ComposerMenu } from "./ComposerMenu";

export type AgentMode = "review" | "read_only" | "auto";
type ExecutionMode = "ask" | "auto";
type ExecutionPolicy = "auto_read_only" | "proposal_only";

export const AGENT_MODES: { id: AgentMode; name: string; short: string; description: string }[] = [
  { id: "review", name: "Review every step", short: "Review", description: "Every step waits for your OK." },
  { id: "read_only", name: "Run read-only analyses", short: "Read-only", description: "Analyses that change nothing run at once; changes wait for your OK." },
  { id: "auto", name: "Auto within approved plan", short: "Auto", description: "Runs routine steps in the approved plan. Changes to raw data, exports, external transfers and high-risk actions each require individual confirmation." },
];

const chineseModeText: Record<AgentMode, { name: string; short: string; description: string }> = {
  review: { name: "逐步确认", short: "逐步确认", description: "每一步都等待你确认后再执行。" },
  read_only: { name: "自动执行只读分析", short: "只读", description: "只读分析立即执行，涉及更改的步骤等待你确认。" },
  auto: { name: "按已批准计划自动执行", short: "自动", description: "自动执行已批准计划中的常规步骤。修改原始数据、导出、外发和高风险操作仍需逐次确认。" },
};

export interface ModeControls {
  executionMode?: ExecutionMode;
  executionPolicy?: ExecutionPolicy;
  setExecutionMode?: (mode: ExecutionMode) => void;
  setExecutionPolicy?: (policy: ExecutionPolicy) => void;
}

export function currentMode(agent: ModeControls): AgentMode {
  if (agent.executionMode === "auto" && agent.executionPolicy !== "proposal_only") return "auto";
  return agent.executionPolicy === "auto_read_only" ? "read_only" : "review";
}

/** The modes this conversation offers: auto needs an execution mode, read-only a policy. */
export function availableModes(agent: ModeControls): AgentMode[] {
  return AGENT_MODES.map((mode) => mode.id).filter((id) =>
    id === "auto" ? Boolean(agent.setExecutionMode) : id === "read_only" ? Boolean(agent.setExecutionPolicy) : true);
}

export function applyMode(agent: ModeControls, mode: AgentMode): void {
  if (mode === "auto") {
    agent.setExecutionMode?.("auto");
    agent.setExecutionPolicy?.("auto_read_only");
    return;
  }
  agent.setExecutionMode?.("ask");
  agent.setExecutionPolicy?.(mode === "read_only" ? "auto_read_only" : "proposal_only");
}

export function cycleMode(agent: ModeControls): void {
  const modes = availableModes(agent);
  if (modes.length < 2) return;
  applyMode(agent, modes[(modes.indexOf(currentMode(agent)) + 1) % modes.length]);
}

export function AgentModeMenu({ agent, disabled }: { agent: ModeControls; disabled?: boolean }) {
  const hintBase = useId();
  const modes = availableModes(agent);
  if (modes.length < 2) return null;
  const mode = currentMode(agent);
  const active = AGENT_MODES.find((item) => item.id === mode)!;
  return (
    <ComposerMenu
      label={<span className="ws-menu__label-main" data-mode={mode}>{agentText(active.short, chineseModeText[mode].short)}</span>}
      title={agentText(`Mode: ${active.name} (Shift+Tab to switch)`, `模式：${chineseModeText[mode].name}（Shift+Tab 切换）`)}
      disabled={disabled}
      className="ws-mode-menu"
    >
      {(close) => (
        <div className="ws-menu__section" role="radiogroup" aria-label={agentText("Mode", "模式")}>
          {AGENT_MODES.filter((item) => modes.includes(item.id)).map((item) => {
            const name = agentText(item.name, chineseModeText[item.id].name);
            const hintId = `${hintBase}-${item.id}`;
            return (
              <div key={item.id} className="ws-menu__mode">
                <button
                  type="button"
                  role="radio"
                  aria-checked={item.id === mode}
                  aria-describedby={hintId}
                  className="ws-menu__item"
                  onClick={() => {
                    applyMode(agent, item.id);
                    close();
                  }}
                >
                  <span className="ws-menu__check" aria-hidden="true">{item.id === mode ? "✓" : ""}</span>
                  <span className="ws-menu__item-name">{name}</span>
                </button>
                <InfoHint id={hintId} label={agentText(`About ${item.name}`, `关于${chineseModeText[item.id].name}`)}>
                  {agentText(item.description, chineseModeText[item.id].description)}
                </InfoHint>
              </div>
            );
          })}
        </div>
      )}
    </ComposerMenu>
  );
}
