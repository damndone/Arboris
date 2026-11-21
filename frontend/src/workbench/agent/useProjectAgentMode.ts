import { useCallback, useEffect, useState } from "react";
import type { AgentMode } from "../../workspace/agent/AgentModeMenu";

function readPreference(key: string): AgentMode | null {
  try {
    const value = localStorage.getItem(key);
    return value === "auto" || value === "read_only" || value === "review" ? value : null;
  } catch {
    return null;
  }
}

export function useProjectAgentMode(projectRoot: string) {
  const key = `workbench:agent-mode:${projectRoot}`;
  const [state, setState] = useState(() => ({ key, preference: readPreference(key), sessionAuto: false }));
  if (state.key !== key) {
    setState({ key, preference: readPreference(key), sessionAuto: false });
  }
  useEffect(() => {
    if (!state.preference) return;
    try {
      localStorage.setItem(state.key, state.preference);
    } catch {
      // A preference still applies for this page when browser storage is unavailable.
    }
  }, [state.key, state.preference]);

  // Older projects can resume their session's mode until the user chooses a preference.
  const setSessionMode = useCallback((mode: "ask" | "auto") => {
    setState(current => ({ ...current, sessionAuto: mode === "auto" }));
  }, []);
  const setExecutionMode = useCallback((mode: "ask" | "auto") => {
    setState(current => {
      const prior = current.preference ?? (current.sessionAuto ? "auto" : "review");
      return { ...current, preference: mode === "auto" ? "auto" : prior === "review" ? "review" : "read_only" };
    });
  }, []);
  const setExecutionPolicy = useCallback((policy: "auto_read_only" | "proposal_only") => {
    setState(current => {
      const auto = current.preference ? current.preference === "auto" : current.sessionAuto;
      return { ...current, preference: policy === "proposal_only" ? "review" : auto ? "auto" : "read_only" };
    });
  }, []);
  const mode = state.preference ?? (state.sessionAuto ? "auto" : "review");
  return {
    executionMode: mode === "auto" ? "auto" as const : "ask" as const,
    executionPolicy: mode === "review" ? "proposal_only" as const : "auto_read_only" as const,
    setExecutionMode, setExecutionPolicy, setSessionMode,
  };
}
