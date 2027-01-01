import { ConnectIcon, LaptopIcon } from "../workspace/icons";
import "./launcher.css";

export function StartChoice({ onOffline, onConnect }: { onOffline: () => void; onConnect: () => void }) {
  return (
    <div className="launcher-choice" role="group" aria-label="How do you want to work?">
      <button type="button" className="launcher-choice__card" onClick={onOffline}>
        <span className="launcher-choice__icon"><LaptopIcon /></span>
        <strong>Work offline</strong>
        <span>Run every step yourself, on this computer.</span>
      </button>
      <button type="button" className="launcher-choice__card" onClick={onConnect}>
        <span className="launcher-choice__icon"><ConnectIcon /></span>
        <strong>Connect an API</strong>
        <span>Let the Agent plan and run steps with you.</span>
      </button>
    </div>
  );
}
