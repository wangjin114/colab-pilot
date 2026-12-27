import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";

declare global {
  interface Window {
    __CPILOT_WEB__?: boolean;
    __CPILOT_WEB_TOKEN__?: string;
  }
}

export class WorkbenchTransport {
  public readonly mode: "web" | "mcp-app";
  private app: App | null = null;
  private onSnapshot: ((snap: any) => void) | null = null;

  // Existing stdio processes can still serve the previous loopback bridge until restarted.
  private legacyToken = location.hostname === "127.0.0.1" && !window.__CPILOT_WEB__
    ? window.__CPILOT_WEB_TOKEN__ : undefined;

  constructor() {
    this.mode = window.__CPILOT_WEB__ || this.legacyToken ? "web" : "mcp-app";
  }

  public async connect(onSnapshot: (snap: any) => void): Promise<void> {
    this.onSnapshot = onSnapshot;
    if (this.mode === "web") {
      // Keep an open standalone window alive even when automatic refresh is disabled.
      window.setInterval(() => void fetch("/health", { cache: "no-store" }).catch(() => {}), 60000);
      return;
    }

    const app = new App({ name: "ColabPilot", version: "1.3.0" }, {});
    this.app = app;

    app.ontoolresult = (result: any) => {
      const sc = result?.structuredContent;
      if (sc && sc.local && sc.cloud && this.onSnapshot) {
        this.onSnapshot(sc);
      }
    };

    app.onhostcontextchanged = (ctx: any) => {
      if (ctx?.theme) {
        applyDocumentTheme(ctx.theme);
        document.documentElement.dataset.theme = ctx.theme;
      }
      if (ctx?.styles?.variables) {
        applyHostStyleVariables(ctx.styles.variables);
      }
    };

    await app.connect();
    const hostCtx = app.getHostContext();
    if (hostCtx?.theme) {
      applyDocumentTheme(hostCtx.theme);
      document.documentElement.dataset.theme = hostCtx.theme;
    }
    if (hostCtx?.styles?.variables) {
      applyHostStyleVariables(hostCtx.styles.variables);
    }
  }

  public async callTool(name: string, args: Record<string, any> = {}): Promise<any> {
    if (this.mode === "web") {
      const resp = await fetch("/api/tool", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...(this.legacyToken ? { "X-CPilot-Token": this.legacyToken } : {}),
        },
        body: JSON.stringify({ name, arguments: args }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (data && data.ok === false && data.error && !data.requires_confirmation && !(name === "app_console_job" && data.job_id && data.finished)) {
        throw new Error(String(data.error));
      }
      return data;
    }

    if (!this.app) throw new Error("MCP App 尚未连接");
    const res: any = await this.app.callServerTool({ name, arguments: args });
    const sc = res?.structuredContent;
    if (res?.isError) {
      throw new Error(String(sc?.error || res?.content?.[0]?.text || "调用失败"));
    }
    return sc ?? res;
  }

  public async openExternal(url: string): Promise<void> {
    if (!url) return;
    if (this.mode === "mcp-app" && this.app) {
      try {
        const caps = this.app.getHostCapabilities();
        if (caps?.openLinks) {
          await this.app.openLink({ url });
          return;
        }
      } catch {
        // Fallback to window.open below
      }
    }
    window.open(url, "_blank", "noopener,noreferrer");
  }
}
