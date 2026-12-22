import { StrictMode, useEffect, useState } from "react";
import { apiUrl } from "./api";
import { AgentAvailability } from "./workbench/featureFlags";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import { installScrollActivity } from "./theme/scrollActivity";
import "./theme/scrollbars.css";

const routerFuture = { v7_startTransition: true, v7_relativeSplatPath: true };

const root = document.getElementById("root");

function LocalWorkbench() {
  const [enabled, setEnabled] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let retry: ReturnType<typeof setTimeout>;
    let attempt = 0;
    async function loadFeatures() {
      try {
        const response = await fetch(apiUrl("/health"), { signal, cache: "no-store" });
        if (response.ok) {
          if (!signal.aborted) setEnabled(response.headers.get("X-Workbench-Agent") === "enabled");
          return;
        }
      } catch {
        if (signal.aborted) return;
      }
      if (!signal.aborted && ++attempt <= 3) retry = setTimeout(loadFeatures, 500 * attempt);
    }
    void loadFeatures();
    return () => {
      controller.abort();
      clearTimeout(retry);
    };
  }, []);
  return <AgentAvailability.Provider value={enabled}><App /></AgentAvailability.Provider>;
}

if (root) {
  installScrollActivity();
  createRoot(root).render(
    <StrictMode>
      <BrowserRouter future={routerFuture}>
        <LocalWorkbench />
      </BrowserRouter>
    </StrictMode>
  );
}
