import { useEffect, useState } from "react";
import { ApiError } from "../api";
import { fetchLlmConfig } from "../llm/llmApi";
import type { LlmConfigInfo } from "../llm/llmTypes";

const OFFLINE_KEY = "workbench.startOffline.v1";

/** What the start screen is for right now. Only the server says whether a model is connected. */
export type StartPhase = "checking" | "choose" | "offline" | "connected";

export function errorText(error: unknown): string {
  if (error instanceof ApiError) return `[HTTP ${error.status}] ${error.message}`;
  if (error instanceof Error) return error.message;
  return "The request failed";
}

function choseOffline(): boolean {
  try {
    return localStorage.getItem(OFFLINE_KEY) === "1";
  } catch {
    return false;
  }
}

export interface StartState {
  phase: StartPhase;
  config: LlmConfigInfo | null;
  configError: string | null;
  workOffline: () => void;
}

export function useStartState(agentEnabled: boolean, returning: boolean): StartState {
  const [config, setConfig] = useState<LlmConfigInfo | null>(null);
  const [configError, setConfigError] = useState<string | null>(null);
  const [offline, setOffline] = useState(choseOffline);

  useEffect(() => {
    if (!agentEnabled) return;
    let live = true;
    fetchLlmConfig()
      .then((info) => live && setConfig(info))
      .catch((error: unknown) => live && setConfigError(errorText(error)));
    return () => {
      live = false;
    };
  }, [agentEnabled]);

  function workOffline() {
    setOffline(true);
    try {
      localStorage.setItem(OFFLINE_KEY, "1");
    } catch {
      return;
    }
  }

  const phase: StartPhase = !agentEnabled || configError ? "offline"
    : !config ? "checking"
    : config.configured ? "connected"
    : offline || returning ? "offline"
    : "choose";
  return { phase, config, configError, workOffline };
}

const HOURS = {
  morning: ["Good morning", "Morning. What's up next?"],
  afternoon: ["Good afternoon", "Afternoon. What's up next?"],
  evening: ["Good evening", "Evening. What's up next?"],
  night: ["Still up?", "Working late?"],
};
const WEEKEND = ["Weekend research?"];
const RETURNING = ["Welcome back", "Where were we?", "What's up next?"];
const FIRST = ["What shall we study?", "Let's find something out"];
const CONNECTED = ["How can I help?", "What can I look into?", "What are we testing today?"];

function hourLines(hour: number): string[] {
  if (hour >= 5 && hour < 12) return HOURS.morning;
  if (hour >= 12 && hour < 18) return HOURS.afternoon;
  if (hour >= 18 && hour < 23) return HOURS.evening;
  return HOURS.night;
}

/** One line that fits the hour, the day, the user's projects and whether an Agent can answer. */
export function greetingFor(
  phase: StartPhase,
  scene: { now: Date; returning: boolean; roll: number },
): string {
  if (phase === "checking") return "";
  if (phase === "choose") return "Welcome to Arboris";
  const day = scene.now.getDay();
  const lines = [
    ...hourLines(scene.now.getHours()),
    ...(day === 0 || day === 6 ? WEEKEND : []),
    ...(scene.returning ? RETURNING : FIRST),
    ...(phase === "connected" ? CONNECTED : []),
  ];
  return lines[Math.min(lines.length - 1, Math.floor(scene.roll * lines.length))];
}
