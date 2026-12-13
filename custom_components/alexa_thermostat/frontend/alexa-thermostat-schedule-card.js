// Weekly schedule editor for Alexa Thermostat. Served and loaded by the integration
// (card.py), so it needs no dashboard resource. No build step: plain custom elements.
//
// Config:
//   type: custom:alexa-thermostat-schedule-card
//   entity: switch.<thermostat>_schedule   (required; its `days` attribute is the schedule)
//   climate_entity: climate.<thermostat>   (optional; found through the device otherwise)
//   title: Living room schedule            (optional)

const DOMAIN = "alexa_thermostat";
const DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
const DAY_LABELS = {
  monday: "Monday",
  tuesday: "Tuesday",
  wednesday: "Wednesday",
  thursday: "Thursday",
  friday: "Friday",
  saturday: "Saturday",
  sunday: "Sunday",
};
const ACTIVITIES = ["home", "away", "sleep"];
const COPY_TARGETS = {
  weekdays: ["monday", "tuesday", "wednesday", "thursday", "friday"],
  weekend: ["saturday", "sunday"],
  all: DAYS,
};
const MAX_ENTRIES = 7; // Amazon Smart Thermostat; the service checks the real limit.

const clone = (value) => JSON.parse(JSON.stringify(value));

function normalize(days) {
  const result = {};
  for (const day of DAYS) {
    const entries = Array.isArray(days?.[day]) ? days[day] : [];
    result[day] = entries.map((entry) => ({
      time: String(entry.time ?? "00:00").slice(0, 5),
      low: entry.low,
      high: entry.high,
      activity: entry.activity ?? null,
      fan_mode: entry.fan_mode ?? null,
    }));
  }
  return result;
}

function sortDay(entries) {
  return [...entries].sort((a, b) => a.time.localeCompare(b.time));
}

// Returns an error message for the edited schedule, or null when it can be saved.
export function validate(days) {
  for (const day of DAYS) {
    const entries = days[day];
    const label = DAY_LABELS[day];
    if (entries.length > MAX_ENTRIES) {
      return `${label}: at most ${MAX_ENTRIES} periods.`;
    }
    const times = new Set();
    for (const entry of entries) {
      if (!/^\d{2}:\d{2}$/.test(entry.time)) return `${label}: every period needs a time.`;
      if (times.has(entry.time)) return `${label}: two periods start at ${entry.time}.`;
      times.add(entry.time);
      if (!Number.isFinite(entry.low) || !Number.isFinite(entry.high)) {
        return `${label}: every period needs both temperatures.`;
      }
      if (entry.low > entry.high) return `${label}: heat is above cool at ${entry.time}.`;
    }
  }
  return null;
}

// The set_schedule service data: sorted periods, no null optional fields.
export function serviceDays(days) {
  const result = {};
  for (const day of DAYS) {
    result[day] = sortDay(days[day]).map((entry) => {
      const out = { time: entry.time, low: entry.low, high: entry.high };
      if (entry.activity) out.activity = entry.activity;
      if (entry.fan_mode) out.fan_mode = entry.fan_mode;
      return out;
    });
  }
  return result;
}

const STYLE = `
  :host { display: block; }
  ha-card { padding: 16px; }
  .title { font-size: 1.2em; font-weight: 500; margin: 0 0 8px; }
  .notice { color: var(--secondary-text-color); margin: 8px 0; }
  .error { color: var(--error-color, #db4437); margin: 8px 0; }
  .day { border-top: 1px solid var(--divider-color, #e0e0e0); padding: 8px 0; }
  .day-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .day-name { font-weight: 500; flex: 1; }
  .row { display: grid; grid-template-columns: minmax(7.5em, 1.3fr) minmax(5.5em, 1fr) 1fr 1fr 2em; gap: 6px;
         align-items: center; margin: 4px 0; }
  .labels { color: var(--secondary-text-color); font-size: 0.85em; }
  input, select, button { font: inherit; color: var(--primary-text-color);
         background: var(--card-background-color, #fff); box-sizing: border-box;
         border: 1px solid var(--divider-color, #ccc); border-radius: 4px; padding: 4px; }
  input, select { width: 100%; min-width: 0; }
  button { cursor: pointer; }
  button.icon { border: none; background: none; font-size: 1.1em; padding: 0; }
  button.primary { background: var(--primary-color, #03a9f4); color: var(--text-primary-color, #fff);
         border-color: var(--primary-color, #03a9f4); }
  button:disabled { opacity: 0.5; cursor: default; }
  .actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 8px; }
  .empty { color: var(--secondary-text-color); font-size: 0.9em; margin: 4px 0; }
`;

class AlexaThermostatScheduleCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._days = null; // the edited copy
    this._source = null; // JSON of the attribute the copy started from
    this._dirty = false;
    this._saving = false;
    this._error = null;
  }

  static getStubConfig(hass) {
    const entity = Object.keys(hass.states).find(
      (id) => id.startsWith("switch.") && hass.states[id].attributes.days !== undefined,
    );
    return { entity: entity ?? "" };
  }

  static getConfigForm() {
    return {
      schema: [
        {
          name: "entity",
          required: true,
          selector: { entity: { domain: "switch", integration: DOMAIN } },
        },
        { name: "title", selector: { text: {} } },
      ],
    };
  }

  setConfig(config) {
    if (!config?.entity) throw new Error("Set entity to a thermostat's Schedule switch.");
    this._config = config;
    this._days = null;
    this._source = null;
    this._dirty = false;
    if (this._hass) this._render();
  }

  set hass(hass) {
    this._hass = hass;
    const state = hass.states[this._config?.entity];
    const source = sourceKey(state);
    if (source === this._source && this._rendered) return;
    if (!this._dirty || this._days === null) {
      this._source = source;
      this._days = state?.attributes.days ? normalize(state.attributes.days) : null;
      this._render();
    } else {
      this._source = source; // keep the user's edits; Revert shows the new schedule
    }
  }

  getCardSize() {
    return 12;
  }

  _climateEntity() {
    if (this._config.climate_entity) return this._config.climate_entity;
    const entities = this._hass.entities ?? {};
    const deviceId = entities[this._config.entity]?.device_id;
    if (!deviceId) return null;
    return (
      Object.keys(entities).find(
        (id) =>
          id.startsWith("climate.") &&
          entities[id].device_id === deviceId &&
          entities[id].platform === DOMAIN,
      ) ?? null
    );
  }

  _unit() {
    return this._hass.states[this._config.entity]?.attributes.temperature_unit ?? "°";
  }

  _step() {
    return this._unit() === "°F" ? 1 : 0.5;
  }

  _changed() {
    this._dirty = true;
    this._error = null;
    this._updateActions();
  }

  _render() {
    const root = this.shadowRoot;
    root.innerHTML = "";
    const style = document.createElement("style");
    style.textContent = STYLE;
    root.append(style);
    const card = document.createElement("ha-card");
    root.append(card);
    this._rendered = true;

    if (this._config.title) {
      card.append(el("div", { class: "title", text: this._config.title }));
    }
    const state = this._hass.states[this._config.entity];
    if (!state) {
      card.append(el("div", { class: "error", text: `Entity not found: ${this._config.entity}` }));
      return;
    }
    if (this._days === null) {
      card.append(
        el("div", {
          class: "notice",
          text: "No schedule yet. It is read within an hour while the schedule is on.",
        }),
      );
      return;
    }
    if (state.state === "off") {
      card.append(
        el("div", {
          class: "notice",
          text: "The schedule is paused (vacation or a hold). Edits are saved but not followed.",
        }),
      );
    }

    for (const day of DAYS) card.append(this._renderDay(day));

    this._errorEl = el("div", { class: "error" });
    card.append(this._errorEl);
    this._revertButton = el("button", { text: "Revert" });
    this._revertButton.addEventListener("click", () => this._revert());
    this._saveButton = el("button", { class: "primary", text: "Save" });
    this._saveButton.addEventListener("click", () => this._save());
    card.append(el("div", { class: "actions" }, [this._revertButton, this._saveButton]));
    this._updateActions();
  }

  _renderDay(day) {
    const unit = this._unit();
    const entries = this._days[day];
    const section = el("div", { class: "day" });

    const copy = el("select", { title: "Copy this day" }, [
      el("option", { value: "", text: "Copy to…" }),
      el("option", { value: "weekdays", text: "Weekdays" }),
      el("option", { value: "weekend", text: "Weekend" }),
      el("option", { value: "all", text: "All days" }),
    ]);
    copy.style.width = "auto";
    copy.addEventListener("change", () => {
      if (!copy.value) return;
      for (const target of COPY_TARGETS[copy.value]) {
        if (target !== day) this._days[target] = clone(this._days[day]);
      }
      this._changed();
      this._render();
    });
    const add = el("button", { text: "+ Period", title: "Add a period" });
    add.disabled = entries.length >= MAX_ENTRIES;
    add.addEventListener("click", () => {
      const last = sortDay(entries).at(-1);
      entries.push(
        last
          ? { ...clone(last), time: nextTime(entries) }
          : { time: "07:00", low: unit === "°F" ? 68 : 20, high: unit === "°F" ? 78 : 26,
              activity: "home", fan_mode: null },
      );
      this._changed();
      this._render();
    });
    section.append(
      el("div", { class: "day-head" }, [
        el("span", { class: "day-name", text: DAY_LABELS[day] }),
        copy,
        add,
      ]),
    );

    if (entries.length === 0) {
      section.append(el("div", { class: "empty", text: "No periods." }));
      return section;
    }
    section.append(
      el("div", { class: "row labels" }, [
        el("span", { text: "Start" }),
        el("span", { text: "Period" }),
        el("span", { text: `Heat ${unit}` }),
        el("span", { text: `Cool ${unit}` }),
        el("span"),
      ]),
    );
    entries.forEach((entry, index) => {
      const time = el("input", { type: "time", value: entry.time, "aria-label": "Start" });
      time.addEventListener("change", () => {
        entry.time = time.value;
        this._changed();
      });
      const activity = el(
        "select",
        { "aria-label": "Period" },
        [
          el("option", { value: "", text: "—" }),
          ...ACTIVITIES.map((value) =>
            el("option", { value, text: value[0].toUpperCase() + value.slice(1) }),
          ),
        ],
      );
      activity.value = entry.activity ?? "";
      activity.addEventListener("change", () => {
        entry.activity = activity.value || null;
        this._changed();
      });
      const low = this._numberInput(entry, "low", "Heat");
      const high = this._numberInput(entry, "high", "Cool");
      const remove = el("button", { class: "icon", text: "✕", title: "Remove period" });
      remove.addEventListener("click", () => {
        entries.splice(index, 1);
        this._changed();
        this._render();
      });
      section.append(el("div", { class: "row" }, [time, activity, low, high, remove]));
    });
    return section;
  }

  _numberInput(entry, key, label) {
    const input = el("input", {
      type: "number",
      step: String(this._step()),
      value: entry[key] ?? "",
      "aria-label": label,
    });
    input.addEventListener("input", () => {
      entry[key] = input.value === "" ? NaN : Number(input.value);
      this._changed();
    });
    return input;
  }

  _updateActions() {
    if (!this._saveButton) return;
    const problem = this._dirty ? validate(this._days) : null;
    this._errorEl.textContent = this._error ?? problem ?? "";
    this._saveButton.disabled = !this._dirty || this._saving || problem !== null;
    this._saveButton.textContent = this._saving ? "Saving…" : "Save";
    this._revertButton.disabled = !this._dirty || this._saving;
  }

  _revert() {
    const state = this._hass.states[this._config.entity];
    this._days = state?.attributes.days ? normalize(state.attributes.days) : null;
    this._source = sourceKey(state);
    this._dirty = false;
    this._error = null;
    this._render();
  }

  async _save() {
    const climate = this._climateEntity();
    if (!climate) {
      this._error = "Thermostat not found: set climate_entity in the card.";
      this._updateActions();
      return;
    }
    this._saving = true;
    this._error = null;
    this._updateActions();
    try {
      await this._hass.callService(
        DOMAIN,
        "set_schedule",
        { days: serviceDays(this._days) },
        { entity_id: climate },
      );
      this._dirty = false;
      this._saving = false;
      this._revert(); // show what the integration stored
    } catch (err) {
      this._saving = false;
      this._error = `Not saved: ${err?.message ?? err}`;
      this._updateActions();
    }
  }
}

function sourceKey(state) {
  if (!state) return null;
  return JSON.stringify([state.state, state.attributes.days ?? null]);
}

function nextTime(entries) {
  const used = new Set(entries.map((entry) => entry.time));
  const last = sortDay(entries).at(-1);
  let minutes = last ? Number(last.time.slice(0, 2)) * 60 + Number(last.time.slice(3)) : 420;
  for (let step = 0; step < 48; step += 1) {
    minutes = (minutes + 60) % 1440;
    const time = `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
    if (!used.has(time)) return time;
  }
  return "00:00";
}

function el(tag, attributes = {}, children = []) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (name === "text") node.textContent = value;
    else if (name === "value") node.value = value;
    else node.setAttribute(name, value);
  }
  node.append(...children);
  return node;
}

if (!customElements.get("alexa-thermostat-schedule-card")) {
  customElements.define("alexa-thermostat-schedule-card", AlexaThermostatScheduleCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "alexa-thermostat-schedule-card",
    name: "Alexa Thermostat schedule",
    description: "View and edit an Alexa thermostat's weekly schedule.",
    documentationURL: "https://github.com/nikolmedo/AlexaThermostat#weekly-schedule",
  });
}
