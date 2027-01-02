// v1.9.0 — line icons for the workspace chrome: 16px grid, 1.5px stroke,
// currentColor, never emoji (design spec §8.5).

import type { ReactNode } from "react";

function Icon({ size = 16, children }: { size?: number; children: ReactNode }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {children}
    </svg>
  );
}

export const SidebarIcon = () => (
  <Icon>
    <rect x="1.75" y="2.75" width="12.5" height="10.5" rx="2" />
    <path d="M6 2.75v10.5" />
  </Icon>
);

export const BrandIcon = () => (
  <Icon size={18}>
    <path d="M8 14.5V7" />
    <path d="M8 10 4.5 7" />
    <path d="M8 8.5l3-2.6" />
    <circle cx="8" cy="4.4" r="1.8" />
    <circle cx="4" cy="5.8" r="1.4" />
    <circle cx="11.6" cy="4.9" r="1.4" />
  </Icon>
);

export const ResultsIcon = () => (
  <Icon size={14}>
    <rect x="2" y="2.5" width="12" height="11" rx="2" />
    <path d="M5 10.5V8M8 10.5V5.5M11 10.5V7" />
  </Icon>
);

export const LineageIcon = () => (
  <Icon size={14}>
    <circle cx="3.5" cy="8" r="1.6" />
    <circle cx="12.5" cy="4" r="1.6" />
    <circle cx="12.5" cy="12" r="1.6" />
    <path d="M5 8h3M8 8l3-3.2M8 8l3 3.2" />
  </Icon>
);

export const SearchIcon = () => (
  <Icon size={15}>
    <circle cx="7" cy="7" r="4.75" />
    <path d="M10.5 10.5 14 14" />
  </Icon>
);

export const SettingsIcon = () => (
  <Icon>
    <circle cx="8" cy="8" r="2.1" />
    <path d="M8 1.75v1.6M8 12.65v1.6M14.25 8h-1.6M3.35 8h-1.6M12.42 3.58l-1.13 1.13M4.71 11.29l-1.13 1.13M12.42 12.42l-1.13-1.13M4.71 4.71 3.58 3.58" />
    <circle cx="8" cy="8" r="4.6" />
  </Icon>
);

export const SendIcon = () => (
  <Icon>
    <path d="M8 12.75V3.5" />
    <path d="M4.25 7.25 8 3.5l3.75 3.75" />
  </Icon>
);

export const LockIcon = () => (
  <Icon size={15}>
    <rect x="3.25" y="7" width="9.5" height="6.75" rx="1.75" />
    <path d="M5.25 7V5.1a2.75 2.75 0 0 1 5.5 0V7" />
  </Icon>
);

export const LaptopIcon = () => (
  <Icon size={18}>
    <rect x="3" y="3" width="10" height="7.25" rx="1.25" />
    <path d="M1.5 12.75h13" />
  </Icon>
);

/** A plug: connect something outside. */
export const ConnectIcon = () => (
  <Icon size={18}>
    <path d="M6 1.75v3M10 1.75v3" />
    <path d="M4 4.75h8v2.5a4 4 0 0 1-8 0z" />
    <path d="M8 11.25v3" />
  </Icon>
);

/** Half light, half dark. */
export const AppearanceIcon = () => (
  <Icon>
    <circle cx="8" cy="8" r="5.75" />
    <path d="M8 2.25a5.75 5.75 0 0 1 0 11.5z" fill="currentColor" stroke="none" />
  </Icon>
);

/** Memory: a stack of kept records. */
export const MemoryIcon = () => (
  <Icon>
    <ellipse cx="8" cy="4" rx="5.25" ry="2" />
    <path d="M2.75 4v8c0 1.1 2.35 2 5.25 2s5.25-.9 5.25-2V4" />
    <path d="M2.75 8c0 1.1 2.35 2 5.25 2s5.25-.9 5.25-2" />
  </Icon>
);

export const StopIcon = () => (
  <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true" focusable="false">
    <rect x="2" y="2" width="8" height="8" rx="1.5" fill="currentColor" />
  </svg>
);

/** Two arrows chasing each other in a circle. */
export const ReloadIcon = () => (
  <Icon size={14}>
    <path d="M13.25 6.5A5.5 5.5 0 0 0 3.4 4.9L2.25 6.25" />
    <path d="M2.25 2.75v3.5h3.5" />
    <path d="M2.75 9.5a5.5 5.5 0 0 0 9.85 1.6l1.15-1.35" />
    <path d="M13.75 13.25v-3.5h-3.5" />
  </Icon>
);

export const EyeIcon = ({ crossed }: { crossed: boolean }) => (
  <Icon size={15}>
    <path d="M1.75 8S4 3.75 8 3.75 14.25 8 14.25 8 12 12.25 8 12.25 1.75 8 1.75 8z" />
    <circle cx="8" cy="8" r="1.9" />
    {crossed ? <path d="M3 13 13 3" /> : null}
  </Icon>
);

export const PlusIcon = () => (
  <Icon size={13}>
    <path d="M8 3.25v9.5M3.25 8h9.5" />
  </Icon>
);

export const AgentRailIcon = () => (
  <Icon>
    <path d="M2.75 3.25h10.5v7H7.5L4.5 13v-2.75H2.75z" />
  </Icon>
);

export const FoldRightIcon = () => (
  <Icon>
    <rect x="1.75" y="2.75" width="12.5" height="10.5" rx="2" />
    <path d="M10 2.75v10.5" />
  </Icon>
);

const CHEVRON = {
  up: "M3.5 10 8 5.5l4.5 4.5",
  down: "M3.5 6 8 10.5 12.5 6",
  left: "M10 3.5 5.5 8l4.5 4.5",
  right: "M6 3.5 10.5 8 6 12.5",
};

export const ChevronIcon = ({ direction }: { direction: keyof typeof CHEVRON }) => (
  <Icon size={14}>
    <path d={CHEVRON[direction]} />
  </Icon>
);

/** Dock into the right-hand column. */
export const DockIcon = () => (
  <Icon>
    <rect x="1.75" y="2.75" width="12.5" height="10.5" rx="2" />
    <path d="M9.75 2.75v10.5" />
    <path d="M11.5 5.5h1M11.5 7.5h1" />
  </Icon>
);

/** Lift out into a floating window. */
export const FloatIcon = () => (
  <Icon>
    <rect x="1.75" y="4.75" width="9.5" height="8.5" rx="1.75" />
    <path d="M6.5 2.75h5.25a2 2 0 0 1 2 2V10" />
  </Icon>
);

/** Fold down to the bubble. */
export const MinimizeIcon = () => (
  <Icon>
    <path d="M4.5 4.5 11 11" />
    <path d="M11 6.5V11H6.5" />
  </Icon>
);

export const GripIcon = () => (
  <svg width="10" height="16" viewBox="0 0 10 16" fill="currentColor" aria-hidden="true">
    <circle cx="3" cy="4" r="1.1" />
    <circle cx="7" cy="4" r="1.1" />
    <circle cx="3" cy="8" r="1.1" />
    <circle cx="7" cy="8" r="1.1" />
    <circle cx="3" cy="12" r="1.1" />
    <circle cx="7" cy="12" r="1.1" />
  </svg>
);

/** Transform: a wand. */
export const TransformIcon = () => (
  <Icon>
    <path d="M2.5 13.5 9.5 6.5" />
    <path d="M11 2v2M11 6v2M9 4h-2M15 4h-2" />
    <path d="M13 9.5v1.5M12.25 10.25h1.5" />
  </Icon>
);

/** Export: an arrow out of a tray. */
export const ExportIcon = () => (
  <Icon>
    <path d="M8 10V2.5M5 5.5 8 2.5l3 3" />
    <path d="M2.75 9.5v3a1 1 0 0 0 1 1h8.5a1 1 0 0 0 1-1v-3" />
  </Icon>
);

/** Sharing with AI providers: a shield. */
export const ShieldIcon = () => (
  <Icon>
    <path d="M8 1.75 13.25 3.75v4c0 3.1-2.2 5.4-5.25 6.5-3.05-1.1-5.25-3.4-5.25-6.5v-4z" />
    <path d="M5.75 8 7.4 9.6 10.5 6.4" />
  </Icon>
);

export const CloseIcon = () => (
  <Icon size={14}>
    <path d="M4 4l8 8M12 4l-8 8" />
  </Icon>
);

/** A new conversation: a page with a pen. */
export const ComposeIcon = () => (
  <Icon size={15}>
    <path d="M7.5 2.75H4.25a1.5 1.5 0 0 0-1.5 1.5v7.5a1.5 1.5 0 0 0 1.5 1.5h7.5a1.5 1.5 0 0 0 1.5-1.5V8.5" />
    <path d="M11.6 2.4a1.2 1.2 0 0 1 1.7 1.7L8.5 8.9l-2.25.55.55-2.25z" />
  </Icon>
);

export const MoreIcon = () => (
  <Icon size={14}>
    <path d="M3.5 8h.01M8 8h.01M12.5 8h.01" strokeWidth="2.25" />
  </Icon>
);

export const FolderIcon = () => (
  <Icon>
    <path d="M1.75 4.25a1.5 1.5 0 0 1 1.5-1.5h2.9l1.5 1.75h5.1a1.5 1.5 0 0 1 1.5 1.5v5.75a1.5 1.5 0 0 1-1.5 1.5H3.25a1.5 1.5 0 0 1-1.5-1.5z" />
  </Icon>
);

export const ChevronDownIcon = () => (
  <Icon size={12}>
    <path d="m4 6 4 4 4-4" />
  </Icon>
);
