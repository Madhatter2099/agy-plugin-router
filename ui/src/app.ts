import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";

type TabId = "plugins" | "mcps" | "skills" | "settings";
type StatusFilter = "all" | "on" | "off";

interface PluginItem {
  dir: string;
  dirVerified?: boolean;
  name: string;
  displayName: string;
  description: string;
  enabled: boolean;
  isBuiltin: boolean;
  isGlobal: boolean;
  isSelf: boolean;
  canToggle: boolean;
  toggleBlockedReason?: string;
  routed: boolean;
  mcpCount: number;
  mcpNames: string[];
  skillCount: number;
  skillNames: string[];
  customizationLink: string;
}

interface StandaloneMcpItem {
  id?: string;
  name: string;
  displayName?: string;
  description?: string;
  scope: string;
  transport: string;
  target: string;
  disabled: boolean;
  configPath: string;
  shadowsGlobal?: boolean;
  canToggle: boolean;
  toggleBlockedReason?: string;
  discoverySource?: string;
  routedByHooks?: boolean;
  routed: boolean;
  toolCount?: number;
  toolSummaries?: string[];
}

interface BundledMcpItem {
  name: string;
  fullName: string;
  pluginDir: string;
  pluginDisplayName: string;
  enabled: boolean;
  canTogglePlugin: boolean;
  customizationLink: string;
}

interface BundledSkillItem {
  name: string;
  description: string;
  pluginDir: string;
  pluginDisplayName: string;
  enabled: boolean;
  canTogglePlugin: boolean;
  customizationLink: string;
}

interface StandaloneSkillItem {
  name: string;
  dir: string;
  description: string;
  scope: string;
  path: string;
  canToggle: boolean;
}

interface UpdateCheckInfo {
  ok: boolean;
  repo: string;
  channel: string;
  currentVersion: string;
  latestVersion: string;
  processVersion?: string;
  diskVersion?: string;
  reloadRequired?: boolean;
  validationPerformed?: boolean;
  tagName?: string;
  updateAvailable: boolean;
  status: string;
  releaseName?: string;
  releaseNotes?: string;
  htmlUrl?: string;
  checkedAt?: string;
  fromCache?: boolean;
  isGitCheckout?: boolean;
  canApply?: boolean;
  applyBlockedReason?: string;
  error?: string;
}

interface Snapshot {
  updatedAt: string;
  pluginVersion?: string;
  diskPluginVersion?: string;
  reloadRequired?: boolean;
  clientSupportsUi?: boolean;
  discoverySource: string;
  workspacePaths?: string[];
  agyAvailable: boolean;
  notice?: string;
  noticeLevel?: "info" | "success" | "warning" | "error";
  update?: {
    repo: string;
    channel: "auto" | "release" | "main";
    autoCheckOnOpen: boolean;
  };
  effectiveUpdate?: {
    repo: string;
    channel: "auto" | "release" | "main";
    autoCheckOnOpen: boolean;
  };
  summary: {
    pluginsTotal: number;
    pluginsOn: number;
    pluginsOff: number;
    mcpsTotal: number;
    mcpsOn: number;
    mcpsOff: number;
    skillsTotal: number;
    skillsOn: number;
    skillsOff: number;
  };
  plugins: PluginItem[];
  standaloneMcps: StandaloneMcpItem[];
  bundledMcps: BundledMcpItem[];
  bundledSkills: BundledSkillItem[];
  standaloneSkills: StandaloneSkillItem[];
  config: {
    configPath: string;
    mode: "auto" | "native" | "classifier";
    effectiveMode: string;
    effectiveProvider: string;
    envOverrides?: Record<string, string>;
    native: {
      refreshIntervalSteps: number;
      includeBuiltin: boolean;
    };
    classifier: {
      provider: "auto" | "gemini" | "openai" | "ollama";
      apiKeySet: boolean;
      apiKeyMasked: string;
      baseUrl: string;
      model: string;
      ollamaUrl: string;
      ollamaModel: string;
      confidenceThreshold: number;
      renderUserMarkdown: boolean;
      fallbackToNativeOnError: boolean;
    };
    guard: {
      enabled: boolean;
    };
    excludeDirs: string[];
    excludeMcps?: string[];
  };
}

interface FormDraft {
  mode: "auto" | "native" | "classifier";
  provider: "auto" | "gemini" | "openai" | "ollama";
  apiKey: string;
  clearApiKey: boolean;
  baseUrl: string;
  model: string;
  ollamaUrl: string;
  ollamaModel: string;
  confidenceThreshold: number;
  refreshIntervalSteps: number;
  renderUserMarkdown: boolean;
  guardEnabled: boolean;
  includeBuiltin: boolean;
  updateChannel: "auto" | "release" | "main";
  updateAutoCheck: boolean;
}

type DirtyResetSpec = "all" | Partial<Record<keyof FormDraft, number>> | null;

const app = new App({ name: "Plugin Router", version: "0.2.3" }, {});

const state = {
  snapshot: null as Snapshot | null,
  pendingSnapshot: null as Snapshot | null,
  workspacePaths: null as string[] | null,
  hostDeliveredSnapshot: false,
  snapshotSeq: 0,
  lastAppliedSeq: 0,
  lastUpdateContextKey: "" as string,
  bootError: "" as string,
  activeTab: "plugins" as TabId,
  search: "",
  statusFilter: "all" as StatusFilter,
  mcpPluginFilter: "all" as string,
  skillPluginFilter: "all" as string,
  busyKey: null as string | null,
  updateBusy: false,
  updateCheckTriggered: false,
  updateBannerDismissed: false,
  updateInfo: null as UpdateCheckInfo | null,
  lastUpdateHint: "" as string,
  toastText: "" as string,
  toastLevel: "info" as "info" | "success" | "warning" | "error",
  form: null as FormDraft | null,
  dirtyFields: new Set<keyof FormDraft>(),
  fieldRevisions: {} as Partial<Record<keyof FormDraft, number>>,
  testPrompt: "帮我排查当前页面上的 Console 报错和 LCP 性能",
  testMode: "auto" as "auto" | "native" | "classifier",
  testOutput: null as Record<string, unknown> | null,
};

function esc(value: unknown): string {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function isTypingInForm(): boolean {
  const active = document.activeElement;
  if (!active) return false;
  const tag = active.tagName.toLowerCase();
  return tag === "input" || tag === "textarea" || tag === "select";
}

function withWorkspace(args: Record<string, unknown>): Record<string, unknown> {
  if (args.workspace_paths === undefined && state.workspacePaths && state.workspacePaths.length > 0) {
    return { ...args, workspace_paths: state.workspacePaths };
  }
  return args;
}

function buildFormDefaults(snap: Snapshot): FormDraft {
  return {
    mode: snap.config.mode,
    provider: snap.config.classifier.provider,
    apiKey: "",
    clearApiKey: false,
    baseUrl: snap.config.classifier.baseUrl || "",
    model: snap.config.classifier.model || "",
    ollamaUrl: snap.config.classifier.ollamaUrl || "",
    ollamaModel: snap.config.classifier.ollamaModel || "",
    confidenceThreshold: snap.config.classifier.confidenceThreshold ?? 0.72,
    refreshIntervalSteps: snap.config.native.refreshIntervalSteps ?? 20,
    renderUserMarkdown: snap.config.classifier.renderUserMarkdown !== false,
    guardEnabled: snap.config.guard.enabled !== false,
    includeBuiltin: Boolean(snap.config.native.includeBuiltin),
    updateChannel: snap.update?.channel || "auto",
    updateAutoCheck: snap.update?.autoCheckOnOpen !== false,
  };
}

function syncFormFromSnapshot(snap: Snapshot, dirtyReset: DirtyResetSpec = null): void {
  const fresh = buildFormDefaults(snap);
  if (dirtyReset === "all" || !state.form) {
    state.form = fresh;
    state.dirtyFields.clear();
    return;
  }
  if (dirtyReset && typeof dirtyReset === "object") {
    for (const [k, rev] of Object.entries(dirtyReset)) {
      const key = k as keyof FormDraft;
      if ((state.fieldRevisions[key] || 0) === rev) {
        state.dirtyFields.delete(key);
      }
    }
  }
  const merged: FormDraft = { ...fresh };
  for (const key of state.dirtyFields) {
    (merged as Record<string, unknown>)[key] = (state.form as Record<string, unknown>)[key];
  }
  state.form = merged;
}

function getEffectiveUpdateConfig(snap: Snapshot): { repo: string; channel: string; autoCheckOnOpen: boolean } {
  const upd = snap.effectiveUpdate || snap.update;
  return {
    repo: upd?.repo || "Ni0kk-BOT2099/agy-plugin-router",
    channel: upd?.channel || "auto",
    autoCheckOnOpen: upd?.autoCheckOnOpen !== false,
  };
}

function getUpdateContextKey(snap: Snapshot): string {
  const eff = getEffectiveUpdateConfig(snap);
  const diskVer = snap.diskPluginVersion || snap.pluginVersion || "0.2.3";
  return `${eff.repo}|${eff.channel}|${diskVer}`;
}

function applySnapshot(
  raw: unknown,
  dirtyReset: DirtyResetSpec = null,
  sourceSeq = 0,
  fromHostResult = false
): void {
  if (!raw || typeof raw !== "object") return;
  const snap = raw as Snapshot;
  if (!Array.isArray(snap.plugins)) return;
  if (!fromHostResult && sourceSeq > 0 && sourceSeq < state.lastAppliedSeq) return;
  if (fromHostResult) {
    state.hostDeliveredSnapshot = true;
    state.lastAppliedSeq = Math.max(state.lastAppliedSeq, state.snapshotSeq + 1);
  } else if (sourceSeq > 0) {
    state.lastAppliedSeq = Math.max(state.lastAppliedSeq, sourceSeq);
  }

  state.bootError = "";
  state.snapshot = snap;
  if (Array.isArray(snap.workspacePaths)) {
    state.workspacePaths = [...snap.workspacePaths];
  }
  state.pendingSnapshot = null;
  if (snap.notice) {
    state.toastText = snap.notice;
    state.toastLevel = snap.noticeLevel || "info";
  }

  const nextUpdateKey = getUpdateContextKey(snap);
  const updateCtxChanged = Boolean(state.lastUpdateContextKey && state.lastUpdateContextKey !== nextUpdateKey);
  state.lastUpdateContextKey = nextUpdateKey;
  if (updateCtxChanged) {
    state.updateInfo = null;
    state.updateBannerDismissed = false;
  }

  syncFormFromSnapshot(snap, dirtyReset);
  render();

  const effUpd = getEffectiveUpdateConfig(snap);
  if ((!state.updateCheckTriggered || updateCtxChanged) && effUpd.autoCheckOnOpen) {
    state.updateCheckTriggered = true;
    void checkUpdate(updateCtxChanged, true);
  }
}

function showToast(text: string, level: "info" | "success" | "warning" | "error" = "info"): void {
  state.toastText = text;
  state.toastLevel = level;
  render();
}

async function callTool(
  name: string,
  args: Record<string, unknown>,
  busyKey: string,
  dirtyReset: DirtyResetSpec = null
): Promise<void> {
  if (state.busyKey) return;
  state.busyKey = busyKey;
  const reqSeq = ++state.snapshotSeq;
  render();
  try {
    const res = await app.callServerTool({ name, arguments: withWorkspace(args) });
    if (res?.structuredContent) {
      const sc = res.structuredContent as Record<string, unknown>;
      if (sc.plugins) {
        applySnapshot(sc, dirtyReset, reqSeq, false);
      } else if (sc.error) {
        showToast(String(sc.error), "error");
      } else {
        state.testOutput = sc;
        render();
      }
    } else if (res?.isError) {
      const txt = res.content?.map((c) => ("text" in c ? c.text : "")).join(" ") || "操作失败";
      showToast(txt, "error");
    }
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    if (!state.snapshot) {
      state.bootError = msg;
    } else {
      showToast(msg, "error");
    }
  } finally {
    state.busyKey = null;
    render();
  }
}

async function checkUpdate(force: boolean, silent: boolean): Promise<void> {
  if (state.updateBusy) return;
  state.updateBusy = true;
  if (!silent) render();
  try {
    const res = await app.callServerTool({
      name: "router_check_update",
      arguments: withWorkspace({ force }),
    });
    const sc = (res?.structuredContent || {}) as UpdateCheckInfo;
    if (sc && typeof sc === "object" && "ok" in sc) {
      state.updateInfo = sc;
      if (sc.updateAvailable) {
        state.updateBannerDismissed = false;
      }
      if (!silent) {
        if (!sc.ok) {
          showToast(sc.error || "检查更新失败", "warning");
        } else if (sc.updateAvailable) {
          showToast(`发现新版本 v${sc.latestVersion}（当前 v${sc.currentVersion}）`, "info");
        } else if (sc.status === "ahead") {
          showToast(`本地版本 v${sc.currentVersion} 领先远端 v${sc.latestVersion}`, "info");
        } else {
          showToast(`当前已是最新版本 v${sc.currentVersion}`, "success");
        }
      }
    }
  } catch (err) {
    if (!silent) {
      const msg = err instanceof Error ? err.message : String(err);
      showToast(`检查更新失败：${msg}`, "warning");
    }
  } finally {
    state.updateBusy = false;
    render();
  }
}

async function applyCloudUpdate(): Promise<void> {
  if (state.busyKey || state.updateBusy) return;
  state.busyKey = "apply-update";
  state.updateBusy = true;
  render();
  try {
    const applyArgs: Record<string, unknown> = {};
    if (state.updateInfo?.ok) {
      if (state.updateInfo.latestVersion) applyArgs.expected_version = state.updateInfo.latestVersion;
      if (state.updateInfo.repo) applyArgs.expected_repo = state.updateInfo.repo;
      if (state.updateInfo.channel) applyArgs.expected_channel = state.updateInfo.channel;
    }
    const res = await app.callServerTool({
      name: "router_apply_update",
      arguments: withWorkspace(applyArgs),
    });
    const sc = (res?.structuredContent || {}) as Record<string, unknown>;
    if (sc.check && typeof sc.check === "object") {
      state.updateInfo = sc.check as UpdateCheckInfo;
    }
    if (sc.ok && sc.updated) {
      state.lastUpdateHint = String(sc.restartHint || "已更新至最新版本，请重开控制中心面板以加载新版界面。");
      state.updateBannerDismissed = false;
      if (state.snapshot && sc.newVersion) {
        state.snapshot.diskPluginVersion = String(sc.newVersion);
        state.snapshot.reloadRequired = Boolean(sc.reloadRequired ?? (String(sc.newVersion) !== (state.snapshot.pluginVersion || "")));
      }
      const level = sc.validationPerformed === false ? "warning" : "success";
      showToast(`已更新到 v${String(sc.newVersion || "")}${sc.validationPerformed === false ? "（未执行 agy 严格校验）" : ""}`, level);
    } else if (sc.ok && sc.alreadyUpToDate) {
      showToast(`当前已是最新版本 v${String(sc.currentVersion || "")}`, "success");
    } else {
      showToast(String(sc.error || "更新失败"), "error");
    }
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    showToast(`应用更新失败：${msg}`, "error");
  } finally {
    state.busyKey = null;
    state.updateBusy = false;
    render();
  }
}

async function copyText(text: string, label: string): Promise<void> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
    }
    showToast(`已复制 ${label}：${text}`, "success");
  } catch {
    showToast(`请手动复制：${text}`, "warning");
  }
}

function getPluginFilterOptions(
  tab: "mcps" | "skills",
  snap: Snapshot
): Array<{ value: string; label: string }> {
  const groups = new Map<string, { dir: string; displayName: string; count: number }>();
  const items = tab === "mcps" ? snap.bundledMcps : snap.bundledSkills;
  for (const item of items) {
    const existing = groups.get(item.pluginDir);
    if (existing) {
      existing.count += 1;
    } else {
      groups.set(item.pluginDir, {
        dir: item.pluginDir,
        displayName: item.pluginDisplayName || item.pluginDir,
        count: 1,
      });
    }
  }
  const sortedPlugins = Array.from(groups.values()).sort((a, b) => {
    const cmp = a.displayName.toLowerCase().localeCompare(b.displayName.toLowerCase());
    return cmp !== 0 ? cmp : a.dir.localeCompare(b.dir);
  });

  if (tab === "mcps") {
    return [
      { value: "all", label: `全部插件 / 来源（${snap.standaloneMcps.length + snap.bundledMcps.length}）` },
      { value: "__standalone__", label: `仅独立 MCP（${snap.standaloneMcps.length}）` },
      ...sortedPlugins.map((p) => ({
        value: `plugin:${p.dir}`,
        label: `插件：${p.displayName}（${p.count}）`,
      })),
    ];
  }

  return [
    { value: "all", label: `全部插件 / 来源（${snap.bundledSkills.length + snap.standaloneSkills.length}）` },
    { value: "__standalone__", label: `仅独立散装 Skills（${snap.standaloneSkills.length}）` },
    ...sortedPlugins.map((p) => ({
      value: `plugin:${p.dir}`,
      label: `插件：${p.displayName}（${p.count}）`,
    })),
  ];
}

function resolveActivePluginFilter(tab: "mcps" | "skills", snap: Snapshot): string {
  const options = getPluginFilterOptions(tab, snap);
  const current = tab === "mcps" ? state.mcpPluginFilter : state.skillPluginFilter;
  if (options.some((opt) => opt.value === current)) {
    return current;
  }
  if (tab === "mcps") {
    state.mcpPluginFilter = "all";
  } else {
    state.skillPluginFilter = "all";
  }
  return "all";
}

function matchesSearchAndStatus(parts: string[], enabled: boolean): boolean {
  if (state.statusFilter === "on" && !enabled) return false;
  if (state.statusFilter === "off" && enabled) return false;
  const q = state.search.trim().toLowerCase();
  if (!q) return true;
  return parts.some((p) => p.toLowerCase().includes(q));
}

function renderPluginsTab(snap: Snapshot): string {
  const filtered = snap.plugins.filter((p) =>
    matchesSearchAndStatus([p.displayName, p.dir, p.description, ...p.skillNames, ...p.mcpNames], p.enabled)
  );
  if (!filtered.length) {
    return `<div class="empty">没有匹配的插件。</div>`;
  }
  return `<div class="list">${filtered
    .map((p) => {
      const busyPlugin = state.busyKey === `plugin:${p.dir}`;
      const busyRoute = state.busyKey === `route:${p.dir}`;
      const dirVerified = p.dirVerified !== false;
      const lockReason = p.toggleBlockedReason || (
        p.isSelf
          ? "Plugin Router 自身不可在面板内关闭"
          : p.isBuiltin
            ? "内置插件请在 Customizations 页面管理"
            : !dirVerified
              ? "未验证真实目录名，暂不可通过 CLI 切换"
              : !p.isGlobal
                ? "项目级插件暂不支持通过 CLI 直接切换"
                : ""
      );
      return `
        <div class="item-card">
          <div class="item-head">
            <div class="item-main">
              <div class="item-title-row">
                <span class="item-title">${esc(p.displayName)}</span>
                <span class="mono">${esc(p.dir)}</span>
                <span class="badge ${p.enabled ? "on" : "off"}">${p.enabled ? "已开启" : "已关闭"}</span>
                ${p.isSelf ? `<span class="badge accent">本插件</span>` : ""}
                ${p.isBuiltin ? `<span class="badge warn">内置</span>` : ""}
                ${!dirVerified ? `<span class="badge warn">未验证目录</span>` : ""}
              </div>
              <div class="item-desc">${esc(p.description || "无简介")}</div>
            </div>
            <div class="controls">
              <button
                type="button"
                class="switch ${p.enabled ? "checked" : ""}"
                data-action="toggle-plugin"
                data-dir="${esc(p.dir)}"
                data-next="${p.enabled ? "false" : "true"}"
                ${!p.canToggle || Boolean(state.busyKey) ? "disabled" : ""}
                title="${esc(lockReason || (p.enabled ? "关闭插件" : "开启插件"))}"
              ><span class="switch-knob"></span></button>
            </div>
          </div>
          <div class="meta-row">
            <div class="badges">
              <span class="badge">MCP ${p.mcpCount}</span>
              <span class="badge">Skills ${p.skillCount}</span>
              ${p.isSelf ? "" : `<span class="badge">${p.routed ? "参与按需路由" : "已排除路由"}</span>`}
            </div>
            <div class="controls">
              ${
                p.isSelf
                  ? ""
                  : `<label class="switch-label" title="处于关闭状态时是否纳入自动路由提醒">
                      <span>按需路由</span>
                      <button
                        type="button"
                        class="switch ${p.routed ? "checked" : ""}"
                        data-action="toggle-routing"
                        data-dir="${esc(p.dir)}"
                        data-next="${p.routed ? "false" : "true"}"
                        ${Boolean(state.busyKey) || busyRoute || busyPlugin ? "disabled" : ""}
                      ><span class="switch-knob"></span></button>
                    </label>`
              }
              <button
                type="button"
                class="btn sm"
                data-action="copy-text"
                data-text="${esc(p.customizationLink)}"
                data-label="直达链接"
                ${!p.customizationLink ? "disabled title=\"未验证真实目录名，暂无直达链接\"" : ""}
              >复制直达链接</button>
            </div>
          </div>
        </div>
      `;
    })
    .join("")}</div>`;
}

function renderMcpsTab(snap: Snapshot): string {
  const filterVal = resolveActivePluginFilter("mcps", snap);
  const isStandaloneOnly = filterVal === "__standalone__";
  const selectedPluginDir = filterVal.startsWith("plugin:") ? filterVal.slice(7) : "";

  const standalone = snap.standaloneMcps.filter((m) =>
    matchesSearchAndStatus(
      [m.name, m.displayName || "", m.description || "", m.target, m.scope, m.transport, ...(m.toolSummaries || [])],
      !m.disabled
    )
  );
  const bundled = snap.bundledMcps.filter(
    (m) =>
      (!selectedPluginDir || m.pluginDir === selectedPluginDir) &&
      matchesSearchAndStatus([m.name, m.fullName, m.pluginDisplayName, m.pluginDir], m.enabled)
  );
  const selectedPluginName = selectedPluginDir
    ? snap.bundledMcps.find((m) => m.pluginDir === selectedPluginDir)?.pluginDisplayName || selectedPluginDir
    : "";

  const standaloneHtml = `
    <div class="section-head">
      <span class="section-title">独立 MCP 服务（全局条目可在面板切换；项目条目只读展示，${standalone.length} 项）</span>
    </div>
    ${
      standalone.length
        ? `<div class="list">${standalone
            .map((m) => {
              const enabled = !m.disabled;
              const isFallback = m.discoverySource === "cli_fallback";
              const toggleHint = !m.canToggle
                ? m.toggleBlockedReason || "当前作用域暂不支持 CLI 切换"
                : enabled
                  ? "停用此独立 MCP"
                  : "启用此独立 MCP";
              const routeKey = m.scope === "workspace" && m.id ? m.id : m.name;
              const routeHint =
                m.scope === "workspace"
                  ? "停用时是否按当前工作区实例单独纳入或排除按需路由"
                  : "停用时是否纳入按需路由提醒";
              return `
                <div class="item-card">
                  <div class="item-head">
                    <div class="item-main">
                      <div class="item-title-row">
                        <span class="item-title">${esc(m.name)}</span>
                        <span class="badge ${enabled ? "on" : "off"}">${enabled ? "已启用" : "已停用"}</span>
                        <span class="badge">${esc(m.scope)}</span>
                        <span class="badge">${esc(m.transport)}</span>
                        ${m.shadowsGlobal ? `<span class="badge warn">工作区覆盖全局</span>` : ""}
                        ${isFallback ? `<span class="badge warn">CLI 兜底（未参与 Hook 路由）</span>` : ""}
                        ${m.toolCount ? `<span class="badge">工具 ${m.toolCount}</span>` : ""}
                      </div>
                      ${m.description ? `<div class="item-desc">${esc(m.description)}</div>` : ""}
                      <div class="item-desc mono">${esc(m.target || m.configPath)}</div>
                    </div>
                    <div class="controls">
                      <button
                        type="button"
                        class="switch ${enabled ? "checked" : ""}"
                        data-action="toggle-mcp"
                        data-name="${esc(m.name)}"
                        data-next="${enabled ? "false" : "true"}"
                        ${!m.canToggle || Boolean(state.busyKey) ? "disabled" : ""}
                        title="${esc(toggleHint)}"
                      ><span class="switch-knob"></span></button>
                    </div>
                  </div>
                  <div class="meta-row">
                    <div class="badges">
                      <span class="badge">${m.routed ? "参与按需路由" : "已排除路由"}</span>
                      <span class="mono">${esc(m.configPath)}</span>
                    </div>
                    <div class="controls">
                      <label class="switch-label" title="${esc(routeHint)}">
                        <span>按需路由</span>
                        <button
                          type="button"
                          class="switch ${m.routed ? "checked" : ""}"
                          data-action="toggle-mcp-routing"
                          data-name="${esc(routeKey)}"
                          data-next="${m.routed ? "false" : "true"}"
                          ${Boolean(state.busyKey) ? "disabled" : ""}
                        ><span class="switch-knob"></span></button>
                      </label>
                    </div>
                  </div>
                </div>
              `;
            })
            .join("")}</div>`
        : `<div class="empty">当前没有匹配的独立 MCP 服务（位于 mcp_config.json）。</div>`
    }
  `;

  const bundledSectionTitle = selectedPluginDir
    ? `插件「${esc(selectedPluginName)}」内置 MCP 服务（${bundled.length} 项）`
    : `插件内置 MCP 服务（随所属插件统一开关，${bundled.length} 项）`;

  const bundledHtml = `
    <div class="section-head">
      <span class="section-title">${bundledSectionTitle}</span>
    </div>
    ${
      bundled.length
        ? `<div class="list">${bundled
            .map(
              (m) => `
              <div class="item-card">
                <div class="item-head">
                  <div class="item-main">
                    <div class="item-title-row">
                      <span class="item-title">${esc(m.name)}</span>
                      <span class="mono">${esc(m.fullName)}</span>
                      <span class="badge ${m.enabled ? "on" : "off"}">${m.enabled ? "随插件启用" : "随插件关闭"}</span>
                      <span class="badge accent">所属插件：${esc(m.pluginDisplayName)}</span>
                    </div>
                  </div>
                  <div class="controls">
                    <label class="switch-label">
                      <span>插件开关</span>
                      <button
                        type="button"
                        class="switch ${m.enabled ? "checked" : ""}"
                        data-action="toggle-plugin"
                        data-dir="${esc(m.pluginDir)}"
                        data-next="${m.enabled ? "false" : "true"}"
                        ${!m.canTogglePlugin || Boolean(state.busyKey) ? "disabled" : ""}
                      ><span class="switch-knob"></span></button>
                    </label>
                  </div>
                </div>
              </div>
            `
            )
            .join("")}</div>`
        : `<div class="empty">没有匹配的插件内置 MCP。</div>`
    }
  `;

  if (isStandaloneOnly) {
    return standalone.length
      ? standaloneHtml
      : `<div class="empty">没有匹配的独立 MCP。${(state.search || state.statusFilter !== "all" || filterVal !== "all") ? ` <button type="button" class="btn sm" data-action="clear-filters">清除筛选</button>` : ""}</div>`;
  }
  if (selectedPluginDir) {
    return bundled.length
      ? bundledHtml
      : `<div class="empty">插件「${esc(selectedPluginName)}」下没有匹配的 MCP。${(state.search || state.statusFilter !== "all" || filterVal !== "all") ? ` <button type="button" class="btn sm" data-action="clear-filters">清除筛选</button>` : ""}</div>`;
  }
  return `${standaloneHtml}${bundledHtml}`;
}

function renderSkillsTab(snap: Snapshot): string {
  const filterVal = resolveActivePluginFilter("skills", snap);
  const isStandaloneOnly = filterVal === "__standalone__";
  const selectedPluginDir = filterVal.startsWith("plugin:") ? filterVal.slice(7) : "";

  const bundled = snap.bundledSkills.filter(
    (s) =>
      (!selectedPluginDir || s.pluginDir === selectedPluginDir) &&
      matchesSearchAndStatus([s.name, s.description, s.pluginDisplayName, s.pluginDir], s.enabled)
  );
  const standalone = snap.standaloneSkills.filter((s) =>
    matchesSearchAndStatus([s.name, s.description, s.scope, s.path], true)
  );
  const selectedPluginName = selectedPluginDir
    ? snap.bundledSkills.find((s) => s.pluginDir === selectedPluginDir)?.pluginDisplayName || selectedPluginDir
    : "";

  const bundledSectionTitle = selectedPluginDir
    ? `插件「${esc(selectedPluginName)}」内置 Skills（${bundled.length} 项）`
    : `插件内置 Skills（随所属插件统一开关，${bundled.length} 项）`;

  const bundledHtml = `
    <div class="section-head">
      <span class="section-title">${bundledSectionTitle}</span>
    </div>
    ${
      bundled.length
        ? `<div class="list">${bundled
            .map(
              (s) => `
              <div class="item-card">
                <div class="item-head">
                  <div class="item-main">
                    <div class="item-title-row">
                      <span class="item-title">${esc(s.name)}</span>
                      <span class="badge ${s.enabled ? "on" : "off"}">${s.enabled ? "随插件启用" : "随插件关闭"}</span>
                      <span class="badge accent">插件：${esc(s.pluginDisplayName)}</span>
                    </div>
                    ${s.description ? `<div class="item-desc">${esc(s.description)}</div>` : ""}
                  </div>
                  <div class="controls">
                    <label class="switch-label">
                      <span>插件开关</span>
                      <button
                        type="button"
                        class="switch ${s.enabled ? "checked" : ""}"
                        data-action="toggle-plugin"
                        data-dir="${esc(s.pluginDir)}"
                        data-next="${s.enabled ? "false" : "true"}"
                        ${!s.canTogglePlugin || Boolean(state.busyKey) ? "disabled" : ""}
                      ><span class="switch-knob"></span></button>
                    </label>
                  </div>
                </div>
              </div>
            `
            )
            .join("")}</div>`
        : `<div class="empty">没有匹配的插件内置 Skill。</div>`
    }
  `;

  const standaloneHtml = `
    <div class="section-head">
      <span class="section-title">独立散装 Skills（Antigravity 无独立 CLI 开关，只读展示，${standalone.length} 项）</span>
    </div>
    ${
      standalone.length
        ? `<div class="list">${standalone
            .map(
              (s) => `
              <div class="item-card">
                <div class="item-head">
                  <div class="item-main">
                    <div class="item-title-row">
                      <span class="item-title">${esc(s.name)}</span>
                      <span class="badge on">已发现（只读）</span>
                      <span class="badge">${esc(s.scope)}</span>
                    </div>
                    ${s.description ? `<div class="item-desc">${esc(s.description)}</div>` : ""}
                    <div class="item-desc mono">${esc(s.path)}</div>
                  </div>
                </div>
              </div>
            `
            )
            .join("")}</div>`
        : `<div class="empty">当前没有匹配的独立 Skill。</div>`
    }
  `;

  if (isStandaloneOnly) {
    return standalone.length
      ? standaloneHtml
      : `<div class="empty">没有匹配的独立 Skill。${(state.search || state.statusFilter !== "all" || filterVal !== "all") ? ` <button type="button" class="btn sm" data-action="clear-filters">清除筛选</button>` : ""}</div>`;
  }
  if (selectedPluginDir) {
    return bundled.length
      ? bundledHtml
      : `<div class="empty">插件「${esc(selectedPluginName)}」下没有匹配的 Skill。${(state.search || state.statusFilter !== "all" || filterVal !== "all") ? ` <button type="button" class="btn sm" data-action="clear-filters">清除筛选</button>` : ""}</div>`;
  }
  return `${bundledHtml}${standaloneHtml}`;
}

function renderSettingsTab(snap: Snapshot): string {
  const f = state.form!;
  const isResetting = state.busyKey === "reset-config";
  const formDisabledAttr = isResetting ? "disabled" : "";
  const envKeys = Object.entries(snap.config.envOverrides || {});
  const envNotice = envKeys.length
    ? `<div class="toast warning"><span>检测到环境变量覆盖（本次保存不会把环境变量写入磁盘）：${esc(envKeys.map(([k, v]) => `${k}=${v}`).join("，"))}</span></div>`
    : "";

  const effUpd = getEffectiveUpdateConfig(snap);
  return `
    ${envNotice}
    <div class="item-card">
      <div class="item-title-row">
        <span class="item-title">路由模式、更新通道与后端配置</span>
        <span class="badge accent">当前生效：${esc(snap.config.effectiveMode)} (${esc(snap.config.effectiveProvider)})</span>
        <span id="dirty-badge" class="badge warn" style="${state.dirtyFields.size ? "" : "display:none"}">未保存修改 ${state.dirtyFields.size} 项</span>
      </div>
      <div class="item-desc mono">配置文件：${esc(snap.config.configPath)} · 生效更新源：${esc(effUpd.repo)}（${esc(effUpd.channel)}）</div>

      <div class="form-grid">
        <div class="field">
          <label for="cfg-mode">运行模式（mode）</label>
          <select id="cfg-mode" ${formDisabledAttr}>
            <option value="auto" ${f.mode === "auto" ? "selected" : ""}>auto（自动：配 Key/Ollama 用 B，否则用 A）</option>
            <option value="native" ${f.mode === "native" ? "selected" : ""}>native（模式 A：零配置主模型路由）</option>
            <option value="classifier" ${f.mode === "classifier" ? "selected" : ""}>classifier（模式 B：独立分类器）</option>
          </select>
        </div>

        <div class="field">
          <label for="cfg-provider">分类器后端（provider）</label>
          <select id="cfg-provider" ${formDisabledAttr}>
            <option value="auto" ${f.provider === "auto" ? "selected" : ""}>auto（自动识别）</option>
            <option value="gemini" ${f.provider === "gemini" ? "selected" : ""}>gemini（Gemini REST API）</option>
            <option value="openai" ${f.provider === "openai" ? "selected" : ""}>openai（OpenAI 兼容接口）</option>
            <option value="ollama" ${f.provider === "ollama" ? "selected" : ""}>ollama（本地 Ollama）</option>
          </select>
        </div>

        <div class="field">
          <label for="cfg-apikey">API Key（留空保留现有：${snap.config.classifier.apiKeySet ? esc(snap.config.classifier.apiKeyMasked) : "未设置"}）</label>
          <input id="cfg-apikey" type="password" ${formDisabledAttr} value="${esc(f.apiKey)}" placeholder="${snap.config.classifier.apiKeySet ? "已保存密钥，输入新密钥可覆盖" : "AIza... 或 sk-..."}" />
        </div>

        <div class="field">
          <label for="cfg-model">云端模型名（留空使用默认）</label>
          <input id="cfg-model" type="text" ${formDisabledAttr} value="${esc(f.model)}" placeholder="gemini-2.5-flash-lite / gpt-4o-mini" />
        </div>

        <div class="field">
          <label for="cfg-baseurl">自定义 Base URL（可选）</label>
          <input id="cfg-baseurl" type="text" ${formDisabledAttr} value="${esc(f.baseUrl)}" placeholder="https://api.openai.com/v1" />
        </div>

        <div class="field">
          <label for="cfg-ollama-url">Ollama 地址（本地模式）</label>
          <input id="cfg-ollama-url" type="text" ${formDisabledAttr} value="${esc(f.ollamaUrl)}" placeholder="http://127.0.0.1:11434" />
        </div>

        <div class="field">
          <label for="cfg-ollama-model">Ollama 模型</label>
          <input id="cfg-ollama-model" type="text" ${formDisabledAttr} value="${esc(f.ollamaModel)}" placeholder="qwen2.5:3b" />
        </div>

        <div class="field">
          <label for="cfg-threshold">模式 B 置信度阈值（${f.confidenceThreshold.toFixed(2)}）</label>
          <input id="cfg-threshold" type="range" min="0.0" max="1.0" step="0.01" ${formDisabledAttr} value="${f.confidenceThreshold}" />
        </div>

        <div class="field">
          <label for="cfg-refresh">模式 A 刷新间隔步数</label>
          <input id="cfg-refresh" type="number" min="1" max="200" ${formDisabledAttr} value="${f.refreshIntervalSteps}" />
        </div>

        <div class="field">
          <label for="cfg-update-channel">GitHub 云端更新通道</label>
          <select id="cfg-update-channel" ${formDisabledAttr}>
            <option value="auto" ${f.updateChannel === "auto" ? "selected" : ""}>auto（优先 Release，无 Release 时检查 main）</option>
            <option value="release" ${f.updateChannel === "release" ? "selected" : ""}>release（仅检查正式 Release）</option>
            <option value="main" ${f.updateChannel === "main" ? "selected" : ""}>main（直接跟踪 main 分支）</option>
          </select>
        </div>
      </div>

      <div class="inline-checks">
        <label class="inline-check">
          <input id="cfg-md" type="checkbox" ${formDisabledAttr} ${f.renderUserMarkdown ? "checked" : ""} />
          <span>模式 B 渲染聊天内联横幅（user_markdown）</span>
        </label>
        <label class="inline-check">
          <input id="cfg-guard" type="checkbox" ${formDisabledAttr} ${f.guardEnabled ? "checked" : ""} />
          <span>启用 PreToolUse 防绕行守卫</span>
        </label>
        <label class="inline-check">
          <input id="cfg-builtin" type="checkbox" ${formDisabledAttr} ${f.includeBuiltin ? "checked" : ""} />
          <span>列表包含 Antigravity 内置插件</span>
        </label>
        <label class="inline-check">
          <input id="cfg-update-autocheck" type="checkbox" ${formDisabledAttr} ${f.updateAutoCheck ? "checked" : ""} />
          <span>打开面板时自动检查 GitHub 更新（6 小时缓存）</span>
        </label>
        ${
          snap.config.classifier.apiKeySet
            ? `<label class="inline-check">
                <input id="cfg-clear-key" type="checkbox" ${formDisabledAttr} ${f.clearApiKey ? "checked" : ""} />
                <span>清除已保存 API Key</span>
              </label>`
            : ""
        }
      </div>

      <div class="controls">
        <button type="button" class="btn primary" data-action="save-config" ${Boolean(state.busyKey) ? "disabled" : ""}>保存配置</button>
        <button type="button" class="btn" data-action="reset-config" ${Boolean(state.busyKey) ? "disabled" : ""}>重置默认</button>
      </div>
    </div>

    <div class="item-card">
      <div class="item-title-row">
        <span class="item-title">路由效果演练（Dry-Run）</span>
        <span class="badge">模拟 PreInvocation</span>
      </div>
      <div class="form-grid">
        <div class="field">
          <label for="test-prompt">输入模拟用户消息</label>
          <input id="test-prompt" type="text" value="${esc(state.testPrompt)}" />
        </div>
        <div class="field">
          <label for="test-mode">测试模式</label>
          <select id="test-mode">
            <option value="auto" ${state.testMode === "auto" ? "selected" : ""}>auto</option>
            <option value="native" ${state.testMode === "native" ? "selected" : ""}>native</option>
            <option value="classifier" ${state.testMode === "classifier" ? "selected" : ""}>classifier</option>
          </select>
        </div>
      </div>
      <div class="controls">
        <button type="button" class="btn primary" data-action="run-test" ${Boolean(state.busyKey) ? "disabled" : ""}>运行路由测试</button>
      </div>
      ${state.testOutput ? `<pre class="pre-box">${esc(JSON.stringify(state.testOutput, null, 2))}</pre>` : ""}
    </div>
  `;
}

function renderUpdateBanner(): string {
  if (state.updateBannerDismissed) return "";
  if (state.lastUpdateHint) {
    return `
      <div class="update-banner">
        <div class="update-banner-head">
          <div class="item-title-row">
            <span class="badge on">云端更新已应用</span>
            <span>${esc(state.lastUpdateHint)}</span>
          </div>
          <button type="button" class="btn sm" data-action="dismiss-update-banner">知道了</button>
        </div>
      </div>
    `;
  }
  const u = state.updateInfo;
  if (!u || !u.ok || !u.updateAvailable) return "";
  const blocked = u.canApply === false;
  return `
    <div class="update-banner">
      <div class="update-banner-head">
        <div class="item-title-row">
          <span class="badge accent">发现新版本 v${esc(u.latestVersion)}</span>
          <span>当前版本 v${esc(u.currentVersion)} · 来源：${esc(u.channel === "release" ? "GitHub Release" : "main 分支")}</span>
        </div>
        <div class="controls">
          <button
            type="button"
            class="btn primary sm"
            data-action="apply-update"
            ${blocked || Boolean(state.busyKey) || state.updateBusy ? "disabled" : ""}
            title="${esc(blocked ? u.applyBlockedReason || "当前安装形态不可一键覆盖" : "从 GitHub 安全下载、严格校验并替换当前插件")}"
          >${state.busyKey === "apply-update" ? "更新中…" : "一键更新"}</button>
          <button type="button" class="btn sm" data-action="dismiss-update-banner">忽略</button>
        </div>
      </div>
      ${u.releaseNotes ? `<pre class="update-notes">${esc(u.releaseNotes)}</pre>` : ""}
      ${u.htmlUrl ? `<div class="mono">发布地址：${esc(u.htmlUrl)}</div>` : ""}
    </div>
  `;
}

function render(): void {
  const root = document.getElementById("app");
  if (!root) return;

  if (!state.snapshot) {
    if (state.bootError) {
      root.innerHTML = `
        <div class="shell">
          <div class="toast error"><span>连接 Plugin Router 失败：${esc(state.bootError)}</span></div>
          <div class="controls"><button type="button" class="btn primary" data-action="retry-boot">重试连接</button></div>
        </div>
      `;
      return;
    }
    root.innerHTML = `<div class="shell"><div class="empty">正在连接 Plugin Router 服务并读取本机状态…</div></div>`;
    return;
  }

  const snap = state.snapshot;
  const s = snap.summary;
  const currentVer = snap.pluginVersion || "0.2.3";
  const reloadNeeded = Boolean(snap.reloadRequired && snap.diskPluginVersion);
  const u = state.updateInfo;
  const pluginFilterHtml =
    state.activeTab === "mcps" || state.activeTab === "skills"
      ? (() => {
          const activeFilter = resolveActivePluginFilter(state.activeTab, snap);
          const opts = getPluginFilterOptions(state.activeTab, snap);
          return `
            <select id="plugin-filter-select" class="filter-select" aria-label="按插件筛选">
              ${opts
                .map(
                  (opt) =>
                    `<option value="${esc(opt.value)}" ${opt.value === activeFilter ? "selected" : ""}>${esc(opt.label)}</option>`
                )
                .join("")}
            </select>
          `;
        })()
      : "";

  const searchBarHtml =
    state.activeTab === "settings"
      ? ""
      : `
      <div class="toolbar">
        <input id="search-box" class="search-input" type="search" value="${esc(state.search)}" placeholder="搜索名称、目录、技能或 MCP…" />
        ${pluginFilterHtml}
        <div class="filter-group">
          <button type="button" class="chip-btn ${state.statusFilter === "all" ? "active" : ""}" data-action="set-filter" data-filter="all">全部</button>
          <button type="button" class="chip-btn ${state.statusFilter === "on" ? "active" : ""}" data-action="set-filter" data-filter="on">已开启</button>
          <button type="button" class="chip-btn ${state.statusFilter === "off" ? "active" : ""}" data-action="set-filter" data-filter="off">已关闭</button>
        </div>
      </div>
    `;

  let bodyHtml = "";
  if (state.activeTab === "plugins") bodyHtml = renderPluginsTab(snap);
  else if (state.activeTab === "mcps") bodyHtml = renderMcpsTab(snap);
  else if (state.activeTab === "skills") bodyHtml = renderSkillsTab(snap);
  else bodyHtml = renderSettingsTab(snap);

  const updateBadge = reloadNeeded
    ? `<span class="badge warn">待重载（磁盘 v${esc(snap.diskPluginVersion)}）</span>`
    : u && u.ok
      ? u.updateAvailable
        ? `<span class="badge accent">新版本 v${esc(u.latestVersion)}</span>`
        : u.status === "ahead"
          ? `<span class="badge warn">本地领先（v${esc(u.currentVersion)}）</span>`
          : `<span class="badge on">已是最新</span>`
      : "";

  root.innerHTML = `
    <div class="shell">
      <div class="topbar">
        <div class="brand">
          <span class="brand-icon">PR</span>
          <div>
            <div class="brand-title">
              Plugin Router 控制中心
              <span class="version-pill">v${esc(currentVer)}</span>
              ${updateBadge}
            </div>
            <div class="brand-sub">模式：${esc(snap.config.effectiveMode)} (${esc(snap.config.effectiveProvider)}) · 发现源：${esc(snap.discoverySource)}${snap.agyAvailable ? "" : " · 未检测到 agy CLI"}</div>
          </div>
        </div>
        <div class="top-actions">
          <button type="button" class="btn" data-action="check-update" ${state.updateBusy || Boolean(state.busyKey) ? "disabled" : ""}>${state.updateBusy ? "检查中…" : "检查更新"}</button>
          ${
            u && u.ok && u.updateAvailable
              ? `<button
                  type="button"
                  class="btn primary"
                  data-action="apply-update"
                  ${u.canApply === false || Boolean(state.busyKey) || state.updateBusy ? "disabled" : ""}
                  title="${esc(u.canApply === false ? u.applyBlockedReason || "当前安装形态不可一键覆盖" : "一键更新至 v" + u.latestVersion)}"
                >${state.busyKey === "apply-update" ? "更新中…" : "一键更新"}</button>`
              : ""
          }
          <button type="button" class="btn" data-action="refresh" ${Boolean(state.busyKey) ? "disabled" : ""}>${state.busyKey && state.busyKey !== "apply-update" ? "处理中…" : "刷新状态"}</button>
        </div>
      </div>

      ${renderUpdateBanner()}

      ${
        state.toastText
          ? `<div class="toast ${esc(state.toastLevel)}">
              <span>${esc(state.toastText)}</span>
              <button type="button" class="btn sm" data-action="dismiss-toast">关闭</button>
            </div>`
          : ""
      }

      <div class="stats-row">
        <div class="stat-card">
          <span class="stat-label">插件（Plugins）</span>
          <span class="stat-value">${s.pluginsOn} 开 / ${s.pluginsOff} 关</span>
          <span class="stat-sub">共 ${s.pluginsTotal} 个</span>
        </div>
        <div class="stat-card">
          <span class="stat-label">MCP 服务</span>
          <span class="stat-value">${s.mcpsOn} 开 / ${s.mcpsOff} 关</span>
          <span class="stat-sub">独立 ${snap.standaloneMcps.length} · 插件 ${snap.bundledMcps.length}</span>
        </div>
        <div class="stat-card">
          <span class="stat-label">Skills 技能</span>
          <span class="stat-value">${s.skillsOn} 启用 / ${s.skillsOff} 未启</span>
          <span class="stat-sub">插件 ${snap.bundledSkills.length} · 独立 ${snap.standaloneSkills.length}</span>
        </div>
      </div>

      <div class="tabs">
        <button type="button" class="tab-btn ${state.activeTab === "plugins" ? "active" : ""}" data-action="set-tab" data-tab="plugins">
          插件管理 <span class="tab-count">${s.pluginsTotal}</span>
        </button>
        <button type="button" class="tab-btn ${state.activeTab === "mcps" ? "active" : ""}" data-action="set-tab" data-tab="mcps">
          MCP 管理 <span class="tab-count">${s.mcpsTotal}</span>
        </button>
        <button type="button" class="tab-btn ${state.activeTab === "skills" ? "active" : ""}" data-action="set-tab" data-tab="skills">
          Skill 管理 <span class="tab-count">${s.skillsTotal}</span>
        </button>
        <button type="button" class="tab-btn ${state.activeTab === "settings" ? "active" : ""}" data-action="set-tab" data-tab="settings">
          路由配置与测试
        </button>
      </div>

      ${searchBarHtml}
      ${bodyHtml}
    </div>
  `;
}

function updateDirtyIndicatorDom(): void {
  const badge = document.getElementById("dirty-badge");
  if (!badge) return;
  if (state.dirtyFields.size > 0) {
    badge.style.display = "";
    badge.textContent = `未保存修改 ${state.dirtyFields.size} 项`;
  } else {
    badge.style.display = "none";
  }
}

function setFormField<K extends keyof FormDraft>(key: K, val: FormDraft[K]): void {
  if (!state.form) return;
  state.form[key] = val;
  state.dirtyFields.add(key);
  state.fieldRevisions[key] = (state.fieldRevisions[key] || 0) + 1;
  updateDirtyIndicatorDom();
}

document.addEventListener("input", (ev) => {
  const target = ev.target as HTMLElement | null;
  if (!target) return;
  if (target.id === "search-box") {
    state.search = (target as HTMLInputElement).value;
    const cursor = (target as HTMLInputElement).selectionStart;
    render();
    const box = document.getElementById("search-box") as HTMLInputElement | null;
    if (box) {
      box.focus();
      if (cursor !== null) box.setSelectionRange(cursor, cursor);
    }
    return;
  }
  if (target.id === "test-prompt") {
    state.testPrompt = (target as HTMLInputElement).value;
    return;
  }
  if (!state.form) return;
  if (target.id === "cfg-apikey") setFormField("apiKey", (target as HTMLInputElement).value);
  if (target.id === "cfg-model") setFormField("model", (target as HTMLInputElement).value);
  if (target.id === "cfg-baseurl") setFormField("baseUrl", (target as HTMLInputElement).value);
  if (target.id === "cfg-ollama-url") setFormField("ollamaUrl", (target as HTMLInputElement).value);
  if (target.id === "cfg-ollama-model") setFormField("ollamaModel", (target as HTMLInputElement).value);
  if (target.id === "cfg-refresh") setFormField("refreshIntervalSteps", Number((target as HTMLInputElement).value || 20));
  if (target.id === "cfg-threshold") {
    const num = Number((target as HTMLInputElement).value || 0.72);
    setFormField("confidenceThreshold", num);
    const lbl = document.querySelector('label[for="cfg-threshold"]');
    if (lbl) lbl.textContent = `模式 B 置信度阈值（${num.toFixed(2)}）`;
  }
});

document.addEventListener("change", (ev) => {
  const target = ev.target as HTMLElement | null;
  if (!target) return;
  if (target.id === "plugin-filter-select") {
    const val = (target as HTMLSelectElement).value || "all";
    if (state.activeTab === "mcps") state.mcpPluginFilter = val;
    else if (state.activeTab === "skills") state.skillPluginFilter = val;
    render();
    return;
  }
  if (target.id === "test-mode") {
    state.testMode = (target as HTMLSelectElement).value as "auto" | "native" | "classifier";
    return;
  }
  if (!state.form) return;
  if (target.id === "cfg-mode") setFormField("mode", (target as HTMLSelectElement).value as FormDraft["mode"]);
  if (target.id === "cfg-provider") setFormField("provider", (target as HTMLSelectElement).value as FormDraft["provider"]);
  if (target.id === "cfg-md") setFormField("renderUserMarkdown", (target as HTMLInputElement).checked);
  if (target.id === "cfg-guard") setFormField("guardEnabled", (target as HTMLInputElement).checked);
  if (target.id === "cfg-builtin") setFormField("includeBuiltin", (target as HTMLInputElement).checked);
  if (target.id === "cfg-clear-key") setFormField("clearApiKey", (target as HTMLInputElement).checked);
  if (target.id === "cfg-update-channel") {
    setFormField("updateChannel", (target as HTMLSelectElement).value as FormDraft["updateChannel"]);
  }
  if (target.id === "cfg-update-autocheck") {
    setFormField("updateAutoCheck", (target as HTMLInputElement).checked);
  }
});

document.addEventListener("focusout", () => {
  if (!state.pendingSnapshot) return;
  window.setTimeout(() => {
    if (!isTypingInForm() && state.pendingSnapshot) {
      applySnapshot(state.pendingSnapshot);
    }
  }, 50);
});

document.addEventListener("click", (ev) => {
  const target = (ev.target as HTMLElement | null)?.closest("[data-action]") as HTMLElement | null;
  if (!target) return;
  const action = target.dataset.action;

  if (action === "dismiss-toast") {
    state.toastText = "";
    render();
  } else if (action === "dismiss-update-banner") {
    state.updateBannerDismissed = true;
    state.lastUpdateHint = "";
    render();
  } else if (action === "retry-boot") {
    state.bootError = "";
    void boot();
  } else if (action === "set-tab") {
    state.activeTab = (target.dataset.tab as TabId) || "plugins";
    render();
  } else if (action === "clear-filters") {
    state.search = "";
    state.statusFilter = "all";
    if (state.activeTab === "mcps") state.mcpPluginFilter = "all";
    else if (state.activeTab === "skills") state.skillPluginFilter = "all";
    render();
  } else if (action === "set-filter") {
    state.statusFilter = (target.dataset.filter as StatusFilter) || "all";
    render();
  } else if (action === "refresh") {
    void callTool("router_get_snapshot", {}, "refresh");
  } else if (action === "check-update") {
    void checkUpdate(true, false);
  } else if (action === "apply-update") {
    void applyCloudUpdate();
  } else if (action === "toggle-plugin") {
    const dir = target.dataset.dir || "";
    const enabled = target.dataset.next === "true";
    void callTool("router_toggle_plugin", { plugin_dir: dir, enabled }, `plugin:${dir}`);
  } else if (action === "toggle-mcp") {
    const name = target.dataset.name || "";
    const enabled = target.dataset.next === "true";
    void callTool("router_toggle_mcp", { server_name: name, enabled }, `mcp:${name}`);
  } else if (action === "toggle-routing") {
    const dir = target.dataset.dir || "";
    const routed = target.dataset.next === "true";
    void callTool("router_toggle_routing", { plugin_dir: dir, routed }, `route:${dir}`);
  } else if (action === "toggle-mcp-routing") {
    const name = target.dataset.name || "";
    const routed = target.dataset.next === "true";
    void callTool("router_toggle_mcp_routing", { server_name: name, routed }, `mcp-route:${name}`);
  } else if (action === "copy-text") {
    void copyText(target.dataset.text || "", target.dataset.label || "内容");
  } else if (action === "save-config" && state.form) {
    const f = state.form;
    const patch: Record<string, unknown> = {};
    const submittedRevs: Partial<Record<keyof FormDraft, number>> = {};
    for (const k of state.dirtyFields) {
      submittedRevs[k] = state.fieldRevisions[k] || 0;
    }
    if (state.dirtyFields.has("mode")) patch.mode = f.mode;
    if (state.dirtyFields.has("provider")) patch.provider = f.provider;
    if (state.dirtyFields.has("apiKey") && f.apiKey.trim()) patch.api_key = f.apiKey.trim();
    if (state.dirtyFields.has("clearApiKey") && f.clearApiKey) patch.clear_api_key = true;
    if (state.dirtyFields.has("baseUrl")) patch.base_url = f.baseUrl;
    if (state.dirtyFields.has("model")) patch.model = f.model;
    if (state.dirtyFields.has("ollamaUrl")) patch.ollama_url = f.ollamaUrl;
    if (state.dirtyFields.has("ollamaModel")) patch.ollama_model = f.ollamaModel;
    if (state.dirtyFields.has("confidenceThreshold")) patch.confidence_threshold = f.confidenceThreshold;
    if (state.dirtyFields.has("refreshIntervalSteps")) patch.refresh_interval_steps = f.refreshIntervalSteps;
    if (state.dirtyFields.has("renderUserMarkdown")) patch.render_user_markdown = f.renderUserMarkdown;
    if (state.dirtyFields.has("guardEnabled")) patch.guard_enabled = f.guardEnabled;
    if (state.dirtyFields.has("includeBuiltin")) patch.include_builtin = f.includeBuiltin;
    if (state.dirtyFields.has("updateChannel")) patch.update_channel = f.updateChannel;
    if (state.dirtyFields.has("updateAutoCheck")) patch.update_auto_check = f.updateAutoCheck;
    void callTool("router_save_config", patch, "save-config", submittedRevs);
  } else if (action === "reset-config") {
    void callTool("router_save_config", { reset: true }, "reset-config", "all");
  } else if (action === "run-test") {
    void callTool(
      "router_test_prompt",
      { prompt: state.testPrompt, mode: state.testMode },
      "run-test"
    );
  }
});

// Register handlers BEFORE connect() per MCP Apps SDK specification
app.ontoolinput = (input) => {
  const args = (input as { arguments?: Record<string, unknown> } | undefined)?.arguments;
  if (args && Array.isArray(args.workspace_paths)) {
    state.workspacePaths = args.workspace_paths.map((item) => String(item));
  }
  if (!state.snapshot) render();
};
app.ontoolresult = (result) => {
  if (!result?.structuredContent) return;
  if (isTypingInForm()) {
    state.pendingSnapshot = result.structuredContent as Snapshot;
    return;
  }
  applySnapshot(result.structuredContent, null, 0, true);
};
app.onhostcontextchanged = (ctx) => {
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
};

async function boot(): Promise<void> {
  render();
  try {
    await app.connect();
    const ctx = app.getHostContext();
    if (ctx?.theme) applyDocumentTheme(ctx.theme);
    if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
    if (!state.snapshot && !state.hostDeliveredSnapshot) {
      await callTool("router_get_snapshot", {}, "boot");
    }
  } catch (err) {
    state.bootError = err instanceof Error ? err.message : String(err);
    render();
  }
}

void boot();
