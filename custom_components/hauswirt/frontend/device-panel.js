import { renderControls } from "./device-controls.js";

const DOMAIN = "hauswirt";
const QUICK_ACTIONS = ["resume", "pause", "finish", "stop"];
const OVERVIEW = {
  oven: ["program", "remaining", "program_duration"],
  bread: ["program", "remaining_time", "work_time"],
  coffee: ["coffee_boiler_status", "steam_boiler_status", "steam_temperature", "grinder_status"],
};
const COPY = {
  device: ["Device page", "设备页"],
  devices: ["Devices", "设备"],
  loading: ["Loading device controls…", "正在加载设备控件…"],
  load_failed: ["Device controls are unavailable.", "设备控件暂不可用。"],
  retry: ["Retry", "重试"],
  disconnected: ["Waiting for Home Assistant to reconnect…", "正在等待 Home Assistant 重新连接…"],
  operation_failed: ["Device action failed.", "设备操作失败。"],
  actions: ["Quick controls", "快捷控制"],
  status: ["Operating state", "运行状态"],
  fault: ["Device reports a fault", "设备报告故障"],
  protected: ["Heating protected", "加热保护已开启"],
  heating_allowed: ["Heating allowed", "允许加热"],
  protection_unknown: ["Heating protection unavailable", "加热保护状态暂不可用"],
  heating: ["Heating protection", "加热保护"],
  administrator: ["An administrator can allow heating here.", "允许加热需由管理员操作。"],
  settings: ["Settings", "设置"],
  measurements: ["All readings", "全部读数"],
  live_view: ["Oven camera", "炉内直播"],
  on: ["On", "开启"],
  off: ["Off", "关闭"],
  turn_on: ["Turn on {name}", "开启{name}"],
  turn_off: ["Turn off {name}", "关闭{name}"],
  unavailable: ["Unavailable", "不可用"],
  sending: ["Sending…", "正在处理…"],
};

const STYLE = `
  :host {
    display: block; height: 100%; overflow: auto;
    background: var(--primary-background-color, #f4f6f8);
    color: var(--primary-text-color, #20242a);
    font: 400 1rem/1.5 var(--paper-font-body1_-_font-family, system-ui, sans-serif);
    --line: var(--divider-color, #cfd8e3);
    --surface: var(--ha-card-background, var(--card-background-color, #fff));
    --muted: var(--secondary-text-color, #506176);
    --accent: var(--primary-color, #036c9e);
    --accent-text: var(--text-primary-color, #fff);
    --danger: var(--error-color, #b93125);
  }
  * { box-sizing: border-box; }
  .page { max-width: 60rem; margin: 0 auto; padding: 1rem clamp(1rem, 4vw, 2rem) 2.5rem; }
  .toolbar { margin: .25rem 0 1rem; }
  a { color: var(--accent); text-decoration: none; font-weight: 600; }
  a:hover { text-decoration: underline; }
  h1, h2, h3, p { margin: 0; }
  h1 { font-size: clamp(1.5rem, 4vw, 2rem); line-height: 1.25; }
  h2, summary { font-size: 1.08rem; font-weight: 650; }
  h3 { font-size: 1rem; }
  h2 + p, h3 + p { margin-top: .4rem; }
  .overview { display: grid; gap: 1rem; }
  .heading, .badges, .actions { display: flex; align-items: center; flex-wrap: wrap; gap: .55rem; }
  .heading { justify-content: space-between; gap: .75rem 1rem; align-items: flex-start; }
  .muted, .field > small, .model { color: var(--muted); }
  .model { margin-top: .2rem; font-size: .9rem; }
  .badge {
    display: inline-flex; align-items: center; gap: .32rem; padding: .22rem .6rem;
    border: 1px solid var(--line); border-radius: .6rem; font-size: .875rem; font-weight: 550;
  }
  .badge.fault { color: var(--danger); }
  .badge.allowed { color: var(--accent); }
  .cards { display: grid; gap: .75rem; }
  .card { border: 1px solid var(--line); border-radius: 1rem; padding: 1rem; background: var(--surface); }
  .card > * + * { margin-top: .8rem; }
  .card > summary:first-child { cursor: pointer; margin-top: 0; }
  .card > summary + * { margin-top: .8rem; }
  .metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 9rem), 1fr)); gap: .65rem 1rem; margin: 0; }
  .metric { min-width: 0; }
  .metric dt { color: var(--muted); font-size: .8rem; }
  .metric dd { margin: 0; font-weight: 650; overflow-wrap: anywhere; }
  .fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 12rem), 1fr)); gap: .68rem; align-items: end; }
  form > .actions { margin-top: .8rem; }
  .field { display: grid; gap: .25rem; min-width: 0; font-weight: 550; font-size: .9rem; }
  .field input, .field select { width: 100%; }
  input:not([type=checkbox]), select {
    min-width: 0; min-height: 2.7rem; padding: .5rem .58rem; border: 1px solid var(--line);
    border-radius: .45rem; background: var(--primary-background-color, #f4f6f8); color: inherit;
  }
  input[type=checkbox] { accent-color: var(--accent); }
  input, select, button { font: inherit; }
  button {
    min-height: 2.7rem; padding: .42rem .83rem; border: 1px solid var(--line);
    border-radius: .55rem; background: var(--surface); color: inherit; font-weight: 650; cursor: pointer;
  }
  button.primary { background: var(--accent); border-color: var(--accent); color: var(--accent-text); }
  button.badge { min-height: 2.35rem; }
  button.danger { color: var(--danger); border-color: currentColor; }
  button:not(:disabled):hover { filter: brightness(.94); }
  button:disabled, input:disabled, select:disabled { opacity: .55; cursor: default; }
  :focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .notice { margin: .75rem 0; padding: .7rem .9rem; border: 1px solid var(--line); border-inline-start: 3px solid var(--accent); border-radius: .55rem; }
  .notice.error { border-inline-start-color: var(--danger); }
  .rows { display: grid; gap: .55rem; }
  .rows p { overflow-wrap: anywhere; }
  .actions > button { flex: 0 1 auto; }
  @media (max-width: 38rem) {
    input:not([type=checkbox]), select { font-size: 1rem; }
    .card { padding: .85rem; }
  }
`;

export function element(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  node.append(...children.flat(Infinity).filter((child) => child != null && child !== false));
  for (const [key, value] of Object.entries(attributes)) {
    if (value == null) continue;
    if (key in node) node[key] = value;
    else if (value !== false) node.setAttribute(key, value);
  }
  return node;
}

class HauswirtDevicePanel extends HTMLElement {
  device = null;
  drafts = {};
  _deviceId = null;
  _loading = false;
  _loadError = null;
  _actionError = null;
  _operations = new Set();
  _renderQueued = false;
  _loadGeneration = 0;
  _root = this.attachShadow({ mode: "open" });
  _page = element("main", { className: "page" });

  constructor() {
    super();
    this._root.append(element("style", {}, STYLE), this._page);
  }

  get language() {
    return this.hass?.locale?.language || this.hass?.language || "en";
  }

  get busy() {
    return this._operations.size !== 0;
  }

  t(key, vars = {}) {
    const copy = Array.isArray(key) ? key : COPY[key];
    const localized = copy?.[this.language.startsWith("zh") ? 1 : 0] ?? key;
    return localized.replace(/\{(\w+)\}/g, (token, name) => vars[name] ?? token);
  }

  connectedCallback() {
    this._loadIfReady();
    this.requestRender();
  }

  disconnectedCallback() {
    this._loadGeneration++;
    this._loading = false;
  }

  setProperties(properties) {
    const previous = this.hass;
    const previousLanguage = this.language;
    const previousRoute = this._deviceId;
    if ("hass" in properties) this.hass = properties.hass;
    if ("route" in properties) {
      const path = properties.route?.path?.split("/").filter(Boolean) || [];
      this._deviceId = path.length === 1 ? path[0] : null;
    }
    if (previousRoute !== this._deviceId) {
      this._loadGeneration++;
      this._loading = false;
      this.device = null;
      this.drafts = {};
      this._loadError = this._actionError = null;
      this._operations.clear();
    }
    if (previous?.connected === false && this.hass?.connected) {
      this.device = null;
      this._loadError = null;
    }
    this._loadIfReady();
    if (
      previousRoute !== this._deviceId || previousLanguage !== this.language
      || previous?.connected !== this.hass?.connected
      || previous?.user !== this.hass?.user || previous?.localize !== this.hass?.localize
      || this._statesChanged(previous)
    ) {
      this.requestRender();
    }
  }

  _statesChanged(previous) {
    return Object.values(this.device?.entities ?? {}).some((entities) =>
      Object.values(entities).some((id) => previous?.states?.[id] !== this.hass?.states?.[id]));
  }

  _loadIfReady() {
    if (this.isConnected && this._deviceId && this.hass?.connected
        && !this.device && !this._loading && !this._loadError) {
      void this._loadDevice();
    }
  }

  async _loadDevice() {
    const generation = ++this._loadGeneration;
    const deviceId = this._deviceId;
    this._loading = true;
    this._loadError = null;
    this.requestRender();
    try {
      const device = await this.hass.callWS({ type: `${DOMAIN}/device_panel`, device_id: deviceId });
      if (generation === this._loadGeneration) this.device = device;
    } catch (error) {
      if (generation === this._loadGeneration) this._loadError = error;
    } finally {
      if (generation === this._loadGeneration) {
        this._loading = false;
        this.requestRender();
      }
    }
  }

  entityId(domain, key) {
    return this.device?.entities[domain]?.[key] ?? null;
  }

  state(domain, key) {
    return this.hass?.states?.[this.entityId(domain, key)] ?? null;
  }

  value(domain, key) {
    const value = this.state(domain, key)?.state;
    return !value || value === "unavailable" || value === "unknown" ? null : value;
  }

  get statusAttributes() {
    return this.state("sensor", "status")?.attributes ?? {};
  }

  title(domain, key) {
    const label = this.hass.localize?.(`component.${DOMAIN}.entity.${domain}.${key}.name`);
    if (label) return label;
    const friendly = this.state(domain, key)?.attributes.friendly_name;
    const prefix = `${this.device?.name} `;
    return friendly?.startsWith(prefix) ? friendly.slice(prefix.length) : friendly || key;
  }

  option(domain, key, value) {
    const state = this.state(domain, key);
    return this.hass.localize?.(`component.${DOMAIN}.entity.${domain}.${key}.state.${value}`)
      || (state && this.hass.formatEntityState?.(state, String(value))) || String(value);
  }

  available(action, data = {}) {
    const control = this.device?.controls[action];
    const status = this.value("sensor", "status");
    if (!control || !this.hass?.connected || !status || status === "offline") return false;
    if (control.states && !control.states.includes(status)) return false;
    if (this.device.kind === "oven" && ["start_recipe", "start_multi_program"].includes(action)
        && this.statusAttributes.recipe_ready !== true) return false;
    if (!control.heating || (control.heating_unless
      && Object.entries(control.heating_unless).every(([key, value]) => data[key] === value))) return true;
    return this.value("select", "heating_protection") === "allow_heating"
      && this.value("binary_sensor", "fault") !== "on";
  }

  pending(key) {
    return [...this._operations].some((operation) => operation.safetyKey === key);
  }

  call(domain, service, data = {}, target = {}, safetyKey = null) {
    return this._request(() => this.hass.callService(domain, service, data, target, false), safetyKey);
  }

  async action(service, data = {}, returnResponse = false, safetyKey = null) {
    const entityId = this.entityId("sensor", "status");
    const result = await this._request(() => this.hass.callService(
      DOMAIN, service, data, { entity_id: entityId }, false, returnResponse), safetyKey);
    return returnResponse ? result?.response?.[entityId] : result;
  }

  async _request(run, safetyKey) {
    if (safetyKey && this.pending(safetyKey)) return;
    const operation = { safetyKey };
    const device = this.device;
    this._operations.add(operation);
    this._actionError = null;
    this.requestRender();
    try {
      if (!this.hass?.connected || !device) throw new Error(this.t("load_failed"));
      return await run();
    } catch (error) {
      if (device === this.device) {
        const notice = { message: error.message || this.t("operation_failed") };
        this._actionError = notice;
        if (error.translation_domain && error.translation_key) {
          void this._localizeError(error, notice);
        }
      }
      throw error;
    } finally {
      this._operations.delete(operation);
      this.requestRender();
    }
  }

  async _localizeError(error, notice) {
    try {
      const localize = await this.hass.loadBackendTranslation("exceptions", error.translation_domain);
      const message = localize(`component.${error.translation_domain}.exceptions.${error.translation_key}.message`,
        error.translation_placeholders);
      if (message && this._actionError === notice) {
        notice.message = message;
        this.requestRender();
      }
    } catch {
      // Keep the message returned by the service if translations are unavailable.
    }
  }

  requestRender() {
    if (this._renderQueued) return;
    this._renderQueued = true;
    queueMicrotask(() => {
      this._renderQueued = false;
      if (this.isConnected) this._render();
    });
  }

  _controlContext() {
    const panel = this;
    const device = this.device;
    const generation = this._loadGeneration;
    const isCurrent = () => panel.isConnected && panel.device === device && panel._loadGeneration === generation;
    const request = (method) => (...args) => isCurrent()
      ? panel[method](...args) : Promise.reject(new Error(panel.t("load_failed")));
    return {
      device,
      drafts: this.drafts,
      get hass() { return panel.hass; },
      get busy() { return panel.busy; },
      get language() { return panel.language; },
      get statusAttributes() { return panel.statusAttributes; },
      t: this.t.bind(this),
      pending: this.pending.bind(this),
      state: this.state.bind(this),
      value: this.value.bind(this),
      title: this.title.bind(this),
      option: this.option.bind(this),
      available: (action, data) => isCurrent() && this.available(action, data),
      call: request("call"),
      action: request("action"),
      requestRender: () => { if (isCurrent()) this.requestRender(); },
    };
  }

  _showEntity(domain, key) {
    this.dispatchEvent(new CustomEvent("hass-more-info", {
      bubbles: true, composed: true, detail: { entityId: this.entityId(domain, key) },
    }));
  }

  _displayValue(domain, key) {
    const state = this.state(domain, key);
    return state && this.hass.formatEntityState?.(state) || state?.state || this.t("unavailable");
  }

  _openProtection() {
    const settings = this._page.querySelector('[data-section="settings"]');
    if (settings) {
      settings.open = true;
      settings.querySelector("summary").focus();
    }
  }

  _metrics(entries) {
    return element("dl", { className: "metrics" }, entries.map(([domain, key]) =>
      element("div", { className: "metric" },
        element("dt", {}, this.title(domain, key)), element("dd", {}, this._displayValue(domain, key)))));
  }

  _overview() {
    const status = this._displayValue("sensor", "status");
    const active = this.device.kind === "coffee"
      || ![null, "sleeping", "standby", "offline"].includes(this.value("sensor", "status"));
    const protection = this.value("select", "heating_protection");
    const protectionLabel = { protected: "protected", allow_heating: "heating_allowed" }[protection];
    const fault = this.value("binary_sensor", "fault") === "on";
    const metrics = (active ? OVERVIEW[this.device.kind] : [])
      .filter((key) => this.value("sensor", key)).map((key) => ["sensor", key]);
    return element("section", { className: "card overview", "aria-label": this.t("status") },
      element("div", { className: "heading" },
        element("div", {}, element("h1", {}, this.device.name),
          this.device.model !== this.device.name && element("p", { className: "model" }, this.device.model)),
        element("div", { className: "badges", role: "status" },
          element("span", { className: "badge" }, status),
          this.entityId("select", "heating_protection") && element("button", {
            type: "button", onclick: () => this._openProtection(),
            className: `badge${protection === "allow_heating" ? " allowed" : ""}`,
          }, this.t(protectionLabel ?? "protection_unknown")),
          fault && element("span", { className: "badge fault" }, this.t("fault")))),
      metrics.length > 0 && this._metrics(metrics));
  }

  _quickControls() {
    const buttons = [];
    for (const key of QUICK_ACTIONS) {
      const id = this.entityId("button", key);
      const pressable = this.state("button", key);
      if (!id || !pressable || pressable.state === "unavailable" || !this.hass.connected) continue;
      const safetyKey = key === "stop" ? key : null;
      buttons.push(element("button", {
        name: key, type: "button", className: key === "stop" ? "danger" : "secondary",
        disabled: safetyKey ? this.pending(safetyKey) : this.busy,
        onclick: () => void this.call("button", "press", {}, { entity_id: id }, safetyKey).catch(() => {}),
      }, this.title("button", key)));
    }
    for (const [key, { on, off }] of Object.entries(this.device.switches ?? {})) {
      // Timers have their own schedule form and status control.
      if (key === "power_on_schedule_enabled" || key === "power_off_schedule_enabled") continue;
      const id = this.entityId("switch", key);
      const state = this.value("switch", key);
      if (!id) continue;
      const isOn = state === "on";
      const name = this.title("switch", key);
      const toggle = (targetOn, safetyKey = null) => void this.call("switch",
        targetOn ? "turn_on" : "turn_off", {}, { entity_id: id }, safetyKey).catch(() => {});
      if (this.device.controls[on]?.heating && !this.device.controls[off]?.heating) {
        // An accepted start may still be awaiting switch readback. Keep the
        // independent off command available whenever the device can accept it.
        if (state === "off") buttons.push(element("button", {
          name: `${key}_on`, type: "button", disabled: this.busy || !this.available(on),
          onclick: () => toggle(true),
        }, this.t("turn_on", { name })));
        buttons.push(element("button", {
          name: `${key}_off`, type: "button", disabled: this.pending(off) || !this.available(off),
          onclick: () => toggle(false, off),
        }, this.t("turn_off", { name })));
        continue;
      }
      if (!state) continue;
      buttons.push(element("button", {
        name: key, type: "button", className: "secondary",
        "aria-pressed": String(isOn), disabled: this.busy || !this.available(isOn ? off : on),
        onclick: () => toggle(!isOn),
      }, `${name} · ${this.t(isOn ? "on" : "off")}`));
    }
    if (this.value("camera", "oven_camera")) {
      buttons.push(element("button", {
        name: "oven_camera", type: "button", className: "secondary",
        onclick: () => this._showEntity("camera", "oven_camera"),
      }, this.t("live_view")));
    }
    return buttons.length ? element("section", { className: "card" },
      element("h2", {}, this.t("actions")), element("div", { className: "actions" }, buttons)) : null;
  }

  _settings() {
    const key = "heating_protection";
    const id = this.entityId("select", key);
    if (!id) return null;
    const value = this.value("select", key);
    const administrator = this.hass.user?.is_admin === true;
    const select = element("select", {
      name: key, disabled: !this.hass.connected || !value,
      value: value ?? "",
      onchange: (event) => {
        const option = event.target.value;
        event.target.value = value;
        if (option === value || (option === "allow_heating" && (!administrator || this.busy))) return;
        void this.call("select", "select_option", { option }, { entity_id: id }).catch(() => {});
      },
    }, !value && element("option", { value: "", disabled: true }, this.t("unavailable")),
    ["protected", "allow_heating"].map((option) => element("option", {
      value: option, disabled: option === "allow_heating" && (!administrator || this.busy),
    }, this.option("select", key, option))));
    return element("details", { className: "card", "data-section": "settings" },
      element("summary", {}, this.t("settings")),
      element("label", { className: "field" }, this.t("heating"), select),
      !administrator && element("p", { className: "muted" }, this.t("administrator")));
  }

  _measurements() {
    const entries = ["sensor", "binary_sensor"].flatMap((domain) =>
      Object.keys(this.device.entities[domain] ?? {})
        .filter((key) => key !== "status")
        .map((key) => [domain, key]));
    return entries.length ? element("details", { className: "card", "data-section": "readings" },
      element("summary", {}, this.t("measurements")), this._metrics(entries)) : null;
  }

  _render() {
    const sectionKey = (node) => node?.dataset.section ?? node?.querySelector("h2, summary")?.textContent;
    const openSections = new Set([...this._page.querySelectorAll("details[open]")].map(sectionKey));
    const focused = this._root.activeElement;
    const focusName = focused?.name;
    const focusSection = sectionKey(focused?.closest(".card"));
    const connectionError = this.hass?.connected === false;
    const toolbar = element("div", { className: "toolbar" }, element("a", {
      href: this._deviceId ? `/config/devices/device/${encodeURIComponent(this._deviceId)}` : "/config/devices/dashboard",
    }, `‹ ${this.t(this._deviceId ? "device" : "devices")}`));
    if (!this.device) {
      const showRetry = Boolean(this._loadError && !connectionError);
      const status = connectionError ? "disconnected" : (this._loadError || !this._deviceId ? "load_failed" : "loading");
      this._page.replaceChildren(toolbar, element("section", { className: "card", role: "status" },
        element("p", {}, this.t(status)),
        showRetry && element("button", { type: "button", onclick: () => void this._loadDevice() }, this.t("retry"))));
      return;
    }

    const notice = connectionError ? this.t("disconnected")
      : this._actionError ? this._actionError.message || this.t("operation_failed")
        : this.busy ? this.t("sending") : null;
    this._page.replaceChildren(toolbar, element("div", { className: "cards" },
      this._overview(),
      notice && element("div", {
        className: `notice${this._actionError ? " error" : ""}`,
        role: this._actionError ? "alert" : "status",
      }, notice),
      this._quickControls(), renderControls(this._controlContext()), this._settings(), this._measurements()));
    for (const details of this._page.querySelectorAll("details")) {
      if (openSections.has(sectionKey(details))) details.open = true;
      if (focused?.tagName === "SUMMARY" && focusSection && focusSection === sectionKey(details)) {
        details.querySelector("summary")?.focus({ preventScroll: true });
      }
    }
    if (focusName) {
      const next = [...this._page.querySelectorAll("[name]")].find((node) =>
        node.name === focusName && sectionKey(node.closest(".card")) === focusSection);
      next?.focus({ preventScroll: true });
      if (next?.selectionStart != null && focused.selectionStart != null) {
        next.setSelectionRange(focused.selectionStart, focused.selectionEnd);
      }
    }
  }
}

customElements.define("hauswirt-device-panel", HauswirtDevicePanel);
