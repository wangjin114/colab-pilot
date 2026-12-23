export const ICONS = {
  brandLogo: `<svg class="brand-logo-svg" aria-hidden="true" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" fill="none">
  <defs>
    <linearGradient id="cp-tile" x1="0" y1="0" x2="0.7" y2="1">
      <stop stop-color="#382938"/><stop offset=".5" stop-color="#1d1926"/><stop offset="1" stop-color="#110f1a"/>
    </linearGradient>
    <linearGradient id="cp-ribbon" x1=".3" y1="0" x2=".6" y2="1">
      <stop stop-color="#ffdf76"/><stop offset=".38" stop-color="#ffab27"/><stop offset=".77" stop-color="#ff6726"/><stop offset="1" stop-color="#fd4637"/>
    </linearGradient>
    <linearGradient id="cp-core" x1="0" y1="0" x2=".9" y2="1">
      <stop stop-color="#fff9db"/><stop offset="1" stop-color="#ffb335"/>
    </linearGradient>
  </defs>
  <rect x="5" y="5" width="246" height="246" rx="58" fill="url(#cp-tile)" stroke="#493342" stroke-width="3"/>
  <path d="M185 53a94 94 0 1 0 0 150l-27-36a49 49 0 1 1 0-78Z" fill="url(#cp-ribbon)"/>
  <path d="M41 91a94 94 0 0 1 144-38l-27 36a49 49 0 0 0-69 9Q65 74 41 91Z" fill="url(#cp-core)" opacity=".62"/>
  <path d="M41 165a94 94 0 0 0 144 38l-27-36a49 49 0 0 1-69-9q-24 24-48 7Z" fill="#ff8832" opacity=".65"/>
  <g transform="translate(9 0)">
  <path d="M150 116h-19m19 24h-19M205 116h19m-19 24h19M166 103V88m24 15V88m-24 65v15m24-15v15" stroke="#ffca57" stroke-width="10" stroke-linecap="round"/>
  <rect x="148" y="98" width="60" height="60" rx="13" fill="url(#cp-core)"/>
  <rect x="165" y="115" width="26" height="26" rx="5" fill="#221921"/>
  </g>
</svg>`,
  gpu: `<svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="4" y="4" width="8" height="8" rx="1.5"/><rect x="6.3" y="6.3" width="3.4" height="3.4" rx="0.6"/><path d="M6 1.6v2.4M10 1.6v2.4M6 12v2.4M10 12v2.4M1.6 6H4M1.6 10H4M12 6h2.4M12 10h2.4"/></svg>`,
  cloud: `<svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4.6 12.5h7.1a2.7 2.7 0 0 0 .4-5.36A4.1 4.1 0 0 0 4.2 6.1a3.2 3.2 0 0 0 .4 6.4Z"/></svg>`,
  refresh: `<svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M13.5 8a5.5 5.5 0 1 1-1.4-3.7"/><path d="M13.5 2.5v2.8h-2.8"/></svg>`,
  theme: `<svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="8" cy="8" r="5.5"/><path d="M8 2.5a5.5 5.5 0 0 1 0 11V2.5Z" fill="currentColor"/></svg>`,
  settings: `<svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="8" cy="8" r="2.2"/><path d="M13.2 9.6a1.1 1.1 0 0 0 .22 1.21l.04.04a1.33 1.33 0 1 1-1.88 1.88l-.04-.04a1.1 1.1 0 0 0-1.21-.22 1.1 1.1 0 0 0-.67 1.01v.12a1.33 1.33 0 1 1-2.66 0v-.06a1.1 1.1 0 0 0-.72-1.01 1.1 1.1 0 0 0-1.21.22l-.04.04a1.33 1.33 0 1 1-1.88-1.88l.04-.04a1.1 1.1 0 0 0 .22-1.21 1.1 1.1 0 0 0-1.01-.67h-.12a1.33 1.33 0 1 1 0-2.66h.06a1.1 1.1 0 0 0 1.01-.72 1.1 1.1 0 0 0-.22-1.21l-.04-.04a1.33 1.33 0 1 1 1.88-1.88l.04.04a1.1 1.1 0 0 0 1.21.22h.05a1.1 1.1 0 0 0 .67-1.01v-.12a1.33 1.33 0 1 1 2.66 0v.06a1.1 1.1 0 0 0 .67 1.01 1.1 1.1 0 0 0 1.21-.22l.04-.04a1.33 1.33 0 1 1 1.88 1.88l-.04.04a1.1 1.1 0 0 0-.22 1.21v.05a1.1 1.1 0 0 0 1.01.67h.12a1.33 1.33 0 1 1 0 2.66h-.06a1.1 1.1 0 0 0-1.01.67Z"/></svg>`,
  user: `<svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="8" cy="5.2" r="2.6"/><path d="M3 13.4c.7-2.4 2.6-3.7 5-3.7s4.3 1.3 5 3.7"/></svg>`,
  play: `<svg class="ico-sm" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M4.5 3.3c0-.7.76-1.14 1.37-.78l7.02 4.18c.59.35.59 1.21 0 1.56l-7.02 4.18c-.61.36-1.37-.08-1.37-.78V3.3Z"/></svg>`,
  stop: `<svg class="ico-sm" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><rect x="3.5" y="3.5" width="9" height="9" rx="1.8"/></svg>`,
  folder: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 4.2A1.4 1.4 0 0 1 3.4 2.8h3l1.4 1.6h4.8A1.4 1.4 0 0 1 14 5.8v6a1.4 1.4 0 0 1-1.4 1.4H3.4A1.4 1.4 0 0 1 2 11.8v-7.6Z"/></svg>`,
  file: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 2.2h5.2L12.5 5.5v8.3H4V2.2Z"/><path d="M9.2 2.2v3.3h3.3"/></svg>`,
  upload: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 10.8V3.2M5.2 6 8 3.2 10.8 6"/><path d="M2.8 11.2v1.6A1.2 1.2 0 0 0 4 14h8a1.2 1.2 0 0 0 1.2-1.2v-1.6"/></svg>`,
  download: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 2.8v7.6M5.2 7.6 8 10.4l2.8-2.8"/><path d="M2.8 11.2v1.6A1.2 1.2 0 0 0 4 14h8a1.2 1.2 0 0 0 1.2-1.2v-1.6"/></svg>`,
  copy: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5.5" y="5.5" width="8" height="8" rx="1.5"/><path d="M10.5 5.5V3.7A1.2 1.2 0 0 0 9.3 2.5H3.7A1.2 1.2 0 0 0 2.5 3.7v5.6a1.2 1.2 0 0 0 1.2 1.2h1.8"/></svg>`,
  check: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m3.5 8.5 3 3 6-6.5"/></svg>`,
  trash: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 4.5h10M6 4.5V3h4v1.5M4.5 4.5l.7 8.5h5.6l.7-8.5"/></svg>`,
  shield: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 2 13 4v3.8c0 3.1-2.1 5.3-5 6.2-2.9-.9-5-3.1-5-6.2V4l5-2Z"/><path d="m6 8.2 1.4 1.4 2.8-3"/></svg>`,
  alert: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 2.2 14 13H2L8 2.2Z"/><path d="M8 6.2v3.2"/><circle cx="8" cy="11.4" r="0.6" fill="currentColor"/></svg>`,
  terminal: `<svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="1.8" y="2.5" width="12.4" height="11" rx="2"/><path d="m4.8 6 2.2 2-2.2 2"/><path d="M8.5 10h2.7"/></svg>`,
  compass: `<svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="8" cy="8" r="5.8"/><path d="m10.4 5.6-1.4 3.4-3.4 1.4 1.4-3.4 3.4-1.4Z"/></svg>`,
  server: `<svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="2.5" width="12" height="4.5" rx="1.2"/><rect x="2" y="9" width="12" height="4.5" rx="1.2"/><circle cx="4.5" cy="4.75" r="0.6" fill="currentColor"/><circle cx="4.5" cy="11.25" r="0.6" fill="currentColor"/></svg>`,
  calendar: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2.2" y="3.2" width="11.6" height="10.6" rx="1.8"/><path d="M5.2 1.8v2.6M10.8 1.8v2.6M2.2 6.8h11.6"/></svg>`,
  external: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6.5 3.5H3.8A1.3 1.3 0 0 0 2.5 4.8v7.4a1.3 1.3 0 0 0 1.3 1.3h7.4a1.3 1.3 0 0 0 1.3-1.3V9.5"/><path d="M9.5 2.5h4v4"/><path d="M13.5 2.5 7.5 8.5"/></svg>`,
  plus: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M8 3.2v9.6M3.2 8h9.6"/></svg>`,
  sliders: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true"><path d="M2.5 4.5h11M2.5 11.5h11"/><circle cx="6" cy="4.5" r="1.5" fill="var(--surface)"/><circle cx="10.5" cy="11.5" r="1.5" fill="var(--surface)"/></svg>`,
  sparkle: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 2v2.4M8 11.6V14M2 8h2.4M11.6 8H14M4 4l1.6 1.6M10.4 10.4 12 12M12 4l-1.6 1.6M5.6 10.4 4 12"/></svg>`,
  close: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8"/></svg>`,
  history: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 8a5.5 5.5 0 1 0 1.4-3.7"/><path d="M2.5 2.5v2.8h2.8"/><path d="M8 5.2V8l2 1.2"/></svg>`,
  chevronDown: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m4.5 6.3 3.5 3.4 3.5-3.4"/></svg>`,
  chevronUp: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m4.5 9.7 3.5-3.4 3.5 3.4"/></svg>`,
  bolt: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9.2 1.8 3.6 9h4.1l-.9 5.2L12.4 7H8.3l.9-5.2Z"/></svg>`,
  edit: `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M11.3 2.7a1.5 1.5 0 0 1 2.1 2.1L6.2 12l-3 .8.8-3 7.3-7.1Z"/></svg>`,
};

export function getUpdateCommand(hostOs?: string | null): string {
  const host = (hostOs || "").toLowerCase();
  const ua = (typeof navigator !== "undefined" ? navigator.userAgent : "").toLowerCase();
  const plat = (
    (typeof navigator !== "undefined"
      ? (navigator as unknown as { userAgentData?: { platform?: string } }).userAgentData?.platform ||
        navigator.platform
      : "") || ""
  ).toLowerCase();
  const isWin = host.includes("win") || plat.includes("win") || ua.includes("windows");
  if (isWin) {
    return 'git -C "$HOME\\.gemini\\config\\plugins\\colab-pilot" pull';
  }
  return "git -C ~/.gemini/config/plugins/colab-pilot pull";
}
