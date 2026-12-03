import { element } from "./device-panel.js";

const MINUTES = ["min", "分钟"];
const LOAD = ["Load", "加载"];
const COUNTS = {
  grind_count: ["Grinding", "研磨"],
  grind_single_count: ["Single-dose grinding", "单份研磨"],
  grind_double_count: ["Double-dose grinding", "双份研磨"],
  extraction_count: ["Extraction", "萃取"],
  espresso_single_count: ["Single espresso", "单份浓缩"],
  espresso_double_count: ["Double espresso", "双份浓缩"],
  americano_single_count: ["Single Americano", "单份美式"],
  americano_double_count: ["Double Americano", "双份美式"],
  hot_water_count: ["Hot water", "热水"],
  steam_count: ["Steam", "蒸汽"],
};

function card(ui, title, children, collapsed = false) {
  if (!children.some(Boolean)) return null;
  return collapsed
    ? element("details", { className: "card", "data-section": title[0] }, element("summary", {}, ui.t(title)), children)
    : element("section", { className: "card" }, element("h2", {}, ui.t(title)), children);
}

function group(children) {
  return element("div", { className: "fields" }, children);
}

function actions(children) {
  return element("div", { className: "actions" }, children);
}

function field(label, control) {
  return element("label", { className: "field" }, element("span", {}, label), control);
}

function draft(ui, key) {
  return (ui.drafts[key] ??= {});
}

function setDraft(ui, state, key, value, render = false) {
  state[key] = value;
  if (render) ui.requestRender();
}

function choose(name, options, value, change, attrs = {}) {
  const control = element(
    "select",
    { name, onchange: (event) => change(event.target.value), ...attrs },
    options.map(([key, label]) => element("option", { value: String(key) }, label)),
  );
  control.value = value == null ? "" : String(value);
  return control;
}

function number(name, value, limits, change, attrs = {}) {
  return element("input", {
    type: "number", name, value: value ?? "", min: limits?.minimum ?? "",
    max: limits?.maximum ?? "", step: limits?.step ?? 1,
    oninput: (event) => change(event.target.value), ...attrs,
  });
}

function button(ui, label, run, enabled = true, primary = false, safetyKey = null) {
  return element("button", {
    type: "button", className: primary ? "primary" : "secondary",
    disabled: (safetyKey ? ui.pending(safetyKey) : ui.busy) || !ui.hass.connected || !enabled,
    onclick: () => Promise.resolve().then(run).catch(() => {}),
  }, ui.t(label));
}

function form(ui, fields, label, enabled, submit) {
  return element(
    "form",
    {
      onkeydown: (event) => {
        // An edit must not implicitly submit a heating command.
        if (event.key === "Enter" && event.target.tagName === "INPUT") event.preventDefault();
      },
      onsubmit: (event) => {
        event.preventDefault();
        if (ui.busy || !ui.hass.connected || !enabled) return;
        const payload = new FormData(event.currentTarget);
        Promise.resolve().then(() => submit(payload)).catch(() => {});
      },
    },
    group(fields),
    actions([element("button", {
      type: "submit", className: "primary", disabled: ui.busy || !ui.hass.connected || !enabled,
    }, ui.t(label))]),
  );
}

function inputNumbers(payload, keys) {
  return Object.fromEntries(keys.flatMap((key) => {
    const value = payload.get(key);
    return value == null || value === "" ? [] : [[key, Number(value)]];
  }));
}

function callEntity(ui, domain, service, key, data = {}, safetyKey = null) {
  return ui.call(domain, service, data, { entity_id: ui.device.entities[domain][key] }, safetyKey);
}

function timerSwitch(ui, key, canEnable) {
  const spec = ui.device.switches?.[key];
  if (!spec || !ui.device.entities.switch?.[key]) return null;
  const value = ui.value("switch", key);
  const safetyKey = `${key}_disable`;
  return actions([
    value === "off" && button(ui, ["Enable saved timer", "启用已保存定时"],
      () => callEntity(ui, "switch", "turn_on", key), canEnable && ui.available(spec.on)),
    button(ui, ["Disable timer", "停用定时"],
      () => callEntity(ui, "switch", "turn_off", key, {}, safetyKey),
      ui.available(spec.off), false, safetyKey),
  ]);
}

function nativeSetting(ui, domain, key) {
  const state = ui.state(domain, key);
  if (!state) return null;
  const available = state.state !== "unavailable";
  const reported = available ? state : ui.state("sensor", key);
  const value = available ? ui.value(domain, key) : ui.value("sensor", key);
  const attrs = { disabled: ui.busy || !available || !ui.hass.connected };
  const edits = draft(ui, "entitySettings");
  const source = JSON.stringify([value, ui.value("sensor", "status"), ui.value("sensor", "program"),
    state.attributes.min, state.attributes.max, state.attributes.options]);
  if (edits[key]?.source !== source) delete edits[key];
  const initial = edits[key]?.value ?? value;
  const service = domain === "select" ? "select_option" : "set_value";
  const update = async (input) => {
    if (input.value === "" || input.value === value || !input.reportValidity()) return;
    const data = domain === "select" ? { option: input.value } : { value: input.valueAsNumber };
    await callEntity(ui, domain, service, key, data);
    if (edits[key]?.value === input.value) delete edits[key];
    ui.requestRender();
  };
  const save = button(ui, ["Save", "保存"], () => update(input), !attrs.disabled);
  const changed = (next) => {
    edits[key] = { source, value: next };
    save.disabled = attrs.disabled || next === "" || next === value;
  };
  let input;
  let label = ui.title(domain, key);
  if (domain === "select") {
    const options = (state.attributes.options ?? []).map((option) => [
      option, ui.option(domain, key, option),
    ]);
    if (value == null) options.unshift(["", ui.t(["Select", "请选择"])]);
    input = choose(key, options, initial, changed, attrs);
  } else {
    const { min, max, step } = state.attributes;
    const unit = reported?.attributes.unit_of_measurement;
    const converted = unit && unit !== ui.device.number_units?.[key];
    if (unit) label = `${label} (${unit})`;
    // HA converts the range and value, while the number's step stays native.
    input = number(key, initial, { minimum: min, maximum: max, step: converted ? "any" : step }, changed, attrs);
  }
  save.disabled = attrs.disabled || !input.value || input.value === value;
  save.setAttribute("aria-label", ui.t([`Save ${label}`, `保存${label}`]));
  return element("div", { className: "field" }, field(label, input), save);
}

function zoneFields(ui, program, values, required = true, defaults = {}) {
  const zones = program.linked_temperatures ? program.zones.slice(0, 1) : program.zones;
  const limits = { minimum: program.min, maximum: program.max, step: program.step };
  return zones.map((key) => {
    const label = program.linked_temperatures
      ? ui.t(["Upper and lower temperature", "上下管联动温度"])
      : ui.title("sensor", key);
    return field(`${label} (°C)`, number(
      key, values[key] ?? defaults[key], limits,
      (value) => setDraft(ui, values, key, value), { required, disabled: ui.busy },
    ));
  });
}

function durationField(ui, values, options, limits, defaultValue) {
  const label = `${ui.t(["Duration", "时长"])} (${ui.t(MINUTES)})`;
  const current = values.duration ?? defaultValue ?? "";
  const change = (value) => setDraft(ui, values, "duration", value);
  const attrs = { required: true, disabled: ui.busy };
  if (!options) return field(label, number("duration", current, limits, change, attrs));
  const choices = options.map((value) => [value, String(value)]);
  if (current === "") choices.unshift(["", ui.t(["Select", "请选择"])]);
  return field(label, choose("duration", choices, current, change, attrs));
}

function ovenManual(ui, context) {
  const state = draft(ui, "ovenManual");
  const choices = [["", ui.t(["Select a mode", "选择模式"])]];
  choices.push(...ui.device.programs.map((item) => {
    const label = ui.option("sensor", "program", item.key);
    return [item.key, label === item.key ? item.name : label];
  }));
  const program = ui.device.programs.find((item) => item.key === state.program);
  const selector = field(ui.t(["Mode", "模式"]), choose("program", choices, state.program, (key) => {
    ui.drafts.ovenManual = { program: key };
    ui.requestRender();
  }, { disabled: ui.busy }));
  if (!program) return group([selector]);
  return form(ui, [
    selector, ...zoneFields(ui, program, state, true, Object.fromEntries(
      program.zones.map((zone) => [zone, program.temperature]))),
    durationField(ui, state, program.duration_options,
      { minimum: program.min_duration, maximum: program.max_duration }, program.duration),
  ], ["Start programme", "启动程序"], ui.available("start_oven_program"), (payload) =>
    ui.action("start_oven_program", {
      program: program.key, ...inputNumbers(payload, [...program.zones, "duration"]),
      ...(context && { expected_program_context: context }),
    }));
}

function activeDraft(ui, key, context) {
  if (ui.drafts[key]?.context !== context) ui.drafts[key] = { context };
  return ui.drafts[key];
}

function ovenActive(ui, status, standalone, i7) {
  const { context, mode, source, setpoints } = ui.statusAttributes.active_program ?? {};
  if (!context || standalone) {
    delete ui.drafts.ovenActive;
    return null;
  }
  const program = ui.device.programs.find((item) => item.key === mode);
  const skip = !i7 && ["manual", "recipe", "multi_stage"].includes(source)
    && ui.device.controls.skip_preheat?.states?.includes(status) ? actions([button(ui,
      ["Skip preheat", "跳过预热"], () => ui.action("skip_preheat", { expected_program_context: context }),
      ui.available("skip_preheat"))]) : null;
  const skipping = i7 && status === "preheating";
  const extending = !i7 && status === "finished";
  const action = skipping ? "skip_preheat" : extending ? "extend_oven_program" : "adjust_oven_program";
  if (!program || !ui.device.controls[action]?.states?.includes(status)
      || (action === "adjust_oven_program" && status !== "preheating" && source === "preset")) {
    delete ui.drafts.ovenActive;
    return skip ? [skip] : null;
  }
  const state = activeDraft(ui, "ovenActive", context);
  const limits = extending ? { minimum: 1, maximum: 10 }
    : { minimum: program.min_duration, maximum: program.max_duration };
  const label = skipping ? ["Skip preheat", "跳过预热"]
    : extending ? ["Extend baking", "追加烘烤"] : ["Apply baking settings", "应用烘烤参数"];
  return [skip, form(ui, [
    ...zoneFields(ui, program, state, i7, setpoints),
    durationField(ui, state, extending ? null : program.duration_options, limits,
      skipping ? setpoints?.duration : undefined),
  ], label,
  ui.available(action), (payload) =>
    ui.action(action, { ...inputNumbers(payload, [...program.zones, "duration"]),
      expected_program_context: context }))];
}

function preheat(ui, context) {
  const state = draft(ui, "preheat");
  return form(ui, [field(ui.t(["Preheat temperature (°C)", "预热温度 (°C)"]),
    number("temperature", state.temperature, { minimum: 60, maximum: 230, step: 5 },
      (value) => setDraft(ui, state, "temperature", value), { required: true, disabled: ui.busy }),
  )], ["Start preheating", "开始预热"], ui.available("preheat_oven"),
  (payload) => ui.action("preheat_oven", { ...inputNumbers(payload, ["temperature"]),
    ...(context && { expected_program_context: context }) }));
}

function collection(ui, source, { title, action, parameter, key = "id", paginated = true }) {
  const state = draft(ui, source);
  const page = state.page ?? 1;
  const validPage = Number.isInteger(Number(page)) && Number(page) >= 1 && Number(page) <= ui.device.max_page;
  const rows = state.loadedPage === Number(page) ? state.rows : null;
  const controls = [
    group([
      paginated && field(ui.t(["Page", "页码"]), number(`${source}_page`, page,
        { minimum: 1, maximum: ui.device.max_page }, (value) =>
          setDraft(ui, state, "page", value, true), { disabled: ui.busy })),
      actions([button(ui, LOAD, async () => {
        const result = await ui.action("list_programs", { source, page: Number(page) }, true);
        if (!Array.isArray(result?.programs)) return;
        state.rows = result.programs;
        state.loadedPage = Number(page);
        if (!state.rows.some((row) => String(row.id) === state.selected)) {
          delete state.selected;
        }
        ui.requestRender();
      }, validPage)]),
    ]),
  ];
  if (rows?.length) {
    if (!action) {
      controls.push(element("ul", {}, rows.map((row) =>
        element("li", {}, row.name || String(row.id)))));
    } else {
      const choice = rows.find((row) => String(row.id) === state.selected);
      controls.push(group([field(ui.t(["Programme", "程序"]), choose(`${source}_selection`, [
        ["", ui.t(["Select", "请选择"])], ...rows.map((row) => [row.id, row.name || String(row.id)]),
      ], state.selected, (value) => setDraft(ui, state, "selected", value, true), { disabled: ui.busy }))]));
      controls.push(actions([button(ui, ["Start selection", "启动所选程序"], () =>
        ui.action(action, { [parameter]: choice[key],
          ...(key === "slot" && { expected_custom_id: choice.id }) }),
        !!choice && ui.available(action), true)]));
    }
  } else if (rows) {
    controls.push(element("p", { className: "muted" }, ui.t(["No programmes on this page.", "本页没有程序。"])));
  }
  return card(ui, title, controls, true);
}

function ovenControls(ui) {
  const status = ui.value("sensor", "status");
  const active = ui.statusAttributes.active_program;
  const standalone = active?.standalone === true;
  const i7 = ui.device.product_id === 5;
  const canStage = ui.device.controls.start_oven_program?.states?.includes(status)
    && (["sleeping", "standby"].includes(status)
      || (!i7 && standalone && ["preheating", "preheated"].includes(status)));
  const context = standalone ? active.context : ui.statusAttributes.ready_context;
  const live = ovenActive(ui, status, standalone, i7);
  return [
    live && card(ui, ["Current programme", "当前程序调整"], live),
    canStage && card(ui, ["New programme", "新建程序"], [ovenManual(ui, context)]),
    !i7 && (canStage || standalone) && card(ui, ["Standalone preheat", "单独预热"], [preheat(ui, context)], true),
    collection(ui, "recipes", {
      title: ["Cloud recipes", "云端食谱"], action: "start_recipe", parameter: "recipe_id",
    }),
    ui.device.controls.start_multi_program && collection(ui, "saved", {
      title: ["Saved multi-stage programmes", "已保存的多段程序"], action: "start_multi_program",
      parameter: "multi_bake_id",
    }),
    !i7 && history(ui),
  ];
}

function breadManual(ui) {
  const state = draft(ui, "breadManual");
  const menu = ui.device.programs.find((item) => String(item.id) === state.menu);
  const selector = field(ui.t(["Menu", "菜单"]), choose("menu", [
    ["", ui.t(["Select a menu", "选择菜单"])], ...ui.device.programs.map((item) => [item.id, item.name]),
  ], state.menu, (value) => {
    ui.drafts.breadManual = { menu: value };
    ui.requestRender();
  }, { disabled: ui.busy }));
  if (!menu) return group([selector]);
  const fields = [selector];
  const options = [
    ["crust", menu.crust_options, menu.default_crust, ["standard", "dark", "light"]],
    ["ingredients", menu.ingredient_options, menu.default_ingredients, ["none", "manual", "automatic"]],
    ["gear_level", menu.gear_levels, menu.default_gear_level],
  ];
  for (const [key, choices, initial, translations] of options) {
    if (!choices?.length) continue;
    const label = key === "gear_level" ? ui.t(["Gear", "档位"]) : ui.title("sensor", key);
    fields.push(field(label, choose(key, choices.map((choice) => [
      choice, translations ? ui.option("sensor", key, translations[choice]) : String(choice),
    ]), state[key] ?? initial, (value) => {
      if (key === "gear_level") delete state.duration;
      setDraft(ui, state, key, value, key === "gear_level");
    }, { disabled: ui.busy })));
  }
  const gear = state.gear_level ?? menu.default_gear_level;
  const timing = menu.gear_duration_overrides?.[gear] ?? menu;
  if (menu.finish_in_limits_minutes) {
    fields.push(field(ui.t(["Finish", "完成方式"]), choose("appointment", [
      ["now", ui.t(["Start now", "立即启动"])], ["later", ui.t(["Schedule finish", "预约完成"])],
    ], state.appointment ?? "now",
    (value) => setDraft(ui, state, "appointment", value, true), { disabled: ui.busy })));
  }
  if (state.appointment === "later") {
    fields.push(field(`${ui.t(["Finish in", "距完成"])} (${ui.t(MINUTES)})`,
      number("finish_in", state.finish_in, menu.finish_in_limits_minutes,
        (value) => setDraft(ui, state, "finish_in", value), { required: true, disabled: ui.busy })));
  } else if (timing.duration_limits_minutes) {
    fields.push(durationField(ui, state, null, timing.duration_limits_minutes, timing.duration_minutes));
  }
  const contents = [form(ui, fields,
    state.appointment === "later" ? ["Schedule programme", "预约程序"] : ["Start programme", "启动程序"],
    ui.available("start_bread"), (payload) =>
      ui.action("start_bread", inputNumbers(payload, ["menu", "crust", "ingredients", "gear_level", "finish_in", "duration"])),
  )];
  if (state.appointment !== "later" && !timing.duration_limits_minutes) {
    contents.unshift(element("p", { className: "muted" },
      `${ui.t(["Programme duration", "程序时长"])} ${timing.duration_minutes} ${ui.t(MINUTES)}`));
  }
  return contents;
}

function breadControls(ui) {
  const status = ui.value("sensor", "status");
  const { context, menu: activeMenu, extensions_remaining: extensions } = ui.statusAttributes.active_program ?? {};
  const menu = ui.device.programs.find((item) => item.id === activeMenu);
  const canExtend = context && menu && extensions > 0
    && ui.device.controls.extend_baking?.states?.includes(status);
  const state = activeDraft(ui, "breadExtension", context);
  return [
    canExtend && card(ui, ["Extend baking", "追加烘烤"], [form(ui, [
      durationField(ui, state, null, menu.extension_limits_minutes, menu.default_extension_minutes),
    ], ["Extend baking", "追加烘烤"], ui.available("extend_baking"), (payload) =>
      ui.action("extend_baking", { ...inputNumbers(payload, ["duration"]),
        expected_program_context: context }))]),
    ui.device.controls.start_bread?.states?.includes(status)
      && card(ui, ["New programme", "新建程序"], [breadManual(ui)]),
    ui.device.controls.start_custom_bread && collection(ui, "saved", {
      title: ["Saved programmes", "已保存程序"], action: "start_custom_bread", parameter: "custom_slot",
      key: "slot", paginated: false,
    }),
    collection(ui, "recipes", { title: ["Cloud recipes", "云端食谱"] }),
  ];
}

function timerTime(ui, state, key) {
  return field(ui.t(["Time", "时间"]), element("input", {
    type: "time", name: key, value: state.time ?? ui.value("sensor", key) ?? "",
    required: true, disabled: ui.busy, oninput: (event) => setDraft(ui, state, "time", event.target.value),
  }));
}

function clockTime(payload, key) {
  const [hour, minute] = payload.get(key).split(":").map(Number);
  return { hour, minute };
}

function coffeeTimer(ui, direction) {
  const preheatSchedule = !direction;
  const prefix = preheatSchedule ? "preheat_schedule" : `power_${direction}_schedule`;
  const repeatKey = `${prefix}_repeat`;
  const timeKey = `${prefix}_time`;
  const maskKey = `${prefix}_days_mask`;
  const state = draft(ui, prefix);
  const action = preheatSchedule ? "set_coffee_preheat" : "set_coffee_power_schedule";
  const cancel = preheatSchedule ? action : "clear_coffee_power_schedule";
  const cancelData = preheatSchedule ? { repeat: "off" } : { power: direction };
  const modes = preheatSchedule ? ["once", "daily"] : ["daily", "weekdays", "weekends", "custom"];
  const reported = ui.value("sensor", repeatKey);
  const reportedTime = ui.value("sensor", timeKey);
  const reportedMask = Number(ui.value("sensor", maskKey));
  const enabled = preheatSchedule ? (reported == null ? null : modes.includes(reported))
    : ui.value("switch", `${prefix}_enabled`);
  const saved = modes.includes(reported) && reportedTime
    && (reported !== "custom" || (Number.isInteger(reportedMask) && reportedMask >= 1 && reportedMask <= 127));
  const status = enabled == null ? ["Timer status unavailable", "定时状态暂不可用"]
    : enabled === true || enabled === "on" ? ["Timer enabled", "定时已启用"] : ["Timer disabled", "定时已停用"];
  const summary = [ui.t(status), ...(saved ? [ui.option("sensor", repeatKey, reported), reportedTime] : [])];
  const safetyKey = `${prefix}_cancel`;
  const repeat = state.repeat ?? (modes.includes(reported) ? reported : modes[0]);
  const custom = repeat === "custom";
  const fields = [
    field(ui.t(["Repeat", "重复"]), choose(repeatKey, modes.map((key) => [
      key, ui.option("sensor", repeatKey, key),
    ]), repeat, (value) => setDraft(ui, state, "repeat", value, true), { disabled: ui.busy })),
    timerTime(ui, state, timeKey),
  ];
  if (custom) {
    fields.push(field(ui.t(["Weekday bitmask", "星期位图"]), number(maskKey,
      state.days_mask ?? ui.value("sensor", maskKey),
      { minimum: 1, maximum: 127 }, (value) => setDraft(ui, state, "days_mask", value),
      { required: true, disabled: ui.busy })));
  }
  return [
    element("p", { className: "muted" }, summary.join(" · ")),
    form(ui, fields, ["Save and enable timer", "保存并启用定时"], ui.available(action, { repeat }), (payload) => ui.action(action, {
      ...(!preheatSchedule && { power: direction }), repeat, ...clockTime(payload, timeKey),
      ...(custom && { days_mask: Number(payload.get(maskKey)) }),
    })),
    !preheatSchedule && timerSwitch(ui, `${prefix}_enabled`, saved),
    actions([button(ui, preheatSchedule ? ["Cancel timer", "取消定时"] : ["Clear timer", "清除定时"],
      () => ui.action(cancel, cancelData, false, safetyKey), ui.available(cancel, cancelData), false, safetyKey)]),
  ];
}

function coffeeControls(ui) {
  const settings = Object.entries(ui.device.entities).flatMap(([domain, entries]) => {
    if (domain !== "number" && domain !== "select") return [];
    return Object.keys(entries).filter((key) => key !== "heating_protection")
      .map((key) => [domain, key]);
  });
  const grouped = [
    [["Temperature and boilers", "温度与锅炉"], (key) => (key.includes("temperature") && !key.startsWith("milk_")) || key === "priority_mode"],
    [["Grinding and extraction", "研磨与萃取"], (key) => /^(grind|espresso|americano|preinfusion)_/.test(key)],
    [["Water and milk", "热水与牛奶"], (key) => /^(hot_water|milk)_/.test(key)],
    [["Standby settings", "待机设置"], (key) => key === "sleep_minutes"],
  ];
  const ungrouped = settings.filter(([, key]) => !grouped.some(([, matches]) => matches(key)))
    .map(([domain, key]) => nativeSetting(ui, domain, key));
  const sections = grouped.map(([title, matches]) => {
    const fields = settings.filter(([, key]) => matches(key))
      .map(([domain, key]) => nativeSetting(ui, domain, key));
    return fields.some(Boolean) && card(ui, title, [group(fields)], true);
  });
  return [
    ...sections,
    ungrouped.some(Boolean) && card(ui, ["More settings", "更多设置"], [group(ungrouped)], true),
    ui.device.controls.set_coffee_preheat && card(ui, ["Preheat timer", "预热定时"], coffeeTimer(ui), true),
    ui.device.controls.set_coffee_power_schedule && [
      card(ui, ["Power-on timer", "开机定时"], coffeeTimer(ui, "on"), true),
      card(ui, ["Power-off timer", "关机定时"], coffeeTimer(ui, "off"), true),
    ],
    [9, 11].includes(ui.device.product_id) && statistics(ui),
  ];
}

function history(ui) {
  const state = draft(ui, "history");
  const page = state.page ?? 1;
  const records = state.pageLoaded === Number(page) ? state.records : null;
  return card(ui, ["Baking history", "烘焙历史"], [
    group([field(ui.t(["Page", "页码"]), number("historyPage", page,
      { minimum: 1, maximum: ui.device.max_page },
      (value) => setDraft(ui, state, "page", value, true), { disabled: ui.busy }))]),
    actions([button(ui, LOAD, async () => {
      const result = await ui.action("get_baking_history", { page: Number(page) }, true);
      if (!Array.isArray(result?.records)) return;
      state.records = result.records;
      state.pageLoaded = Number(page);
      ui.requestRender();
    }, Number.isInteger(Number(page)) && Number(page) >= 1 && Number(page) <= ui.device.max_page)]),
    records?.length ? element("ul", {}, records.map((record) =>
      element("li", {}, record.title || record.id))) : records && element("p", { className: "muted" },
      ui.t(["No records on this page.", "本页没有记录。"])),
  ], true);
}

function statistics(ui) {
  const state = draft(ui, "statistics");
  const now = new Date();
  const currentMonth = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
  const month = state.month ?? currentMonth;
  const result = month === state.monthLoaded ? state.result : null;
  const counts = Object.entries(result?.counts ?? {}).filter(([key]) => COUNTS[key]);
  return card(ui, ["Coffee statistics", "咖啡统计"], [
    form(ui, [field(ui.t(["Month", "月份"]), element("input", {
      type: "month", name: "month", required: true, value: month, disabled: ui.busy,
      oninput: (event) => setDraft(ui, state, "month", event.target.value),
    }))], LOAD, true, async (payload) => {
      const requested = payload.get("month");
      const response = await ui.action("get_coffee_statistics", { month: requested }, true);
      if (!response) return;
      state.result = response;
      state.monthLoaded = requested;
      ui.requestRender();
    }),
    counts.length > 0 && element("h3", {}, ui.t(["Cumulative counts", "累计次数"])),
    counts.length > 0 && element("dl", { className: "metrics" },
      counts.map(([key, count]) => element("div", { className: "metric" },
        element("dt", {}, ui.t(COUNTS[key])), element("dd", {}, String(count))))),
    result && element("p", { className: "muted" }, (result.dates ?? []).join(" · ")
      || ui.t(["No activity this month.", "本月没有活动记录。"])),
  ], true);
}

export function renderControls(ui) {
  const render = { oven: ovenControls, bread: breadControls, coffee: coffeeControls }[ui.device.kind];
  return render ? render(ui).flat().filter(Boolean) : [];
}
