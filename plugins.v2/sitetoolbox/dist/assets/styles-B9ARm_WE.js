import { importShared } from './__federation_fn_import-JrT3xvdd.js';

/** 宿主负责鉴权，组件不读取或保存用户凭据。 */
function createClient(api, pluginId = "sitetoolbox") {
  const base = `plugin/${pluginId}`;
  const iconCache = new Map();
  function unwrap(value) {
    if (value && typeof value === "object" && "success" in value) return value;
    return { success: true, data: value, message: "" };
  }
  async function get(path, params) {
    return unwrap(
      await api.get(`${base}${path}`, { feedback: "silent", params }),
    );
  }
  return {
    get,
    async post(path, body = {}) {
      // 部分宿主注入的实例 API 缺少 post；全局 API 是宿主提供的兼容入口。
      const post = typeof api.post === "function"
        ? api.post.bind(api)
        : globalThis.MoviePilotAPI?.post?.bind(globalThis.MoviePilotAPI);
      if (!post) throw new Error("当前 MoviePilot 前端未提供 POST 接口，请更新前端后重试");
      return unwrap(
        await post(`${base}${path}`, body, { feedback: "silent" }),
      );
    },
    async settings() {
      const response = unwrap(await api.get(base, { feedback: "silent" }));
      if (!response.success)
        throw new Error(response.message || "读取配置失败");
      return response.data || {};
    },
    async saveSettings(changes) {
      // 运行结果不属于设置表单；保存前重新读取，保留服务器上的最新结果和未知配置。
      const current = await this.settings();
      if (
        Object.values(current.latest_job_states || {}).some(
          (job) => job.status === "running",
        )
      )
        throw new Error("检测正在运行，请完成后再保存设置");
      return unwrap(
        await api.put(base, { ...current, ...changes }, { feedback: "silent" }),
      );
    },
    async icon(id) {
      if (!iconCache.has(id))
        iconCache.set(
          id,
          Promise.resolve(api.get(`site/icon/${id}`, { feedback: "silent" }))
            .then(unwrap)
            .then((r) => r.data?.icon || "")
            .catch(() => ""),
        );
      return iconCache.get(id);
    },
  };
}

const MODULES = {
  rss: "RSS 检测",
  userdata: "用户数据",
  missing: "缺失种子与未启动辅种",
  mteam: "馒头登录检查",
  cookie: "Cookie 有效性",
};
const STATES = {
  success: { label: "正常", icon: "mdi-check-circle", color: "success" },
  pending: { label: "待观察", icon: "mdi-eye-outline", color: "pending" },
  offline: { label: "连接失败", icon: "mdi-lan-disconnect", color: "offline" },
  error: { label: "已确认异常", icon: "mdi-alert-circle", color: "error" },
  warning: {
    label: "已确认异常",
    icon: "mdi-alert-circle-outline",
    color: "error",
  },
  unknown: {
    label: "未检测",
    icon: "mdi-help-circle-outline",
    color: "unknown",
  },
};
const DEFAULTS = {
  enabled: true,
  monitor_enabled: true,
  // Cookie 续期默认不参与统一监控，需要时在设置里勾选。
  monitor_modules: Object.keys(MODULES).filter((key) => key !== "cookie"),
  monitor_start: "08:00",
  monitor_end: "23:00",
  monitor_mode: "interval",
  monitor_interval: 120,
  monitor_times: ["08:00"],
  monitor_failure_days: 3,
  site_ids: [],
  timeout: 20,
  auto_discover: true,
  save_discovered: false,
  patch_userdata: true,
  site_conf: "",
  cleanup_downloader_names: [],
  cleanup_delete_files: false,
  cleanup_auto_cleanup: false,
  cleanup_stalled_tag: "keep_iyuu",
  cleanup_stalled_days: 7,
  cleanup_stalled_auto: false,
  error_retention_days: 3,
  mteam_site_ids: [],
  mteam_warning_days: 25,
  userdata_stale_days: 2,
  cookie_login_enabled: false,
  cookie_login_cron: "0 */4 * * *",
  cookie_login_headless: true,
  captcha_base_url: "https://api.minimaxi.com/v1",
  captcha_model: "MiniMax-M3",
};
function stateInfo(state) {
  return STATES[state] || STATES.unknown;
}
function matchesSite(site, query, filter) {
  const text = String(query || "")
    .trim()
    .toLowerCase();
  if (text && !`${site.name} ${site.domain}`.toLowerCase().includes(text))
    return false;
  return (
    filter === "all" ||
    (filter === "confirmed" ? Boolean(site.confirmed) : site.state === filter)
  );
}
function sortedSites(sites, key = "attention", ascending = true) {
  const priorities = {
    error: 0,
    warning: 0,
    pending: 1,
    offline: 2,
    unknown: 3,
    success: 4,
  };
  return [...sites].sort((a, b) => {
    let compared;
    if (key === "attention")
      compared = (priorities[a.state] ?? 3) - (priorities[b.state] ?? 3);
    else if (key === "failure_days")
      compared = Number(a.failure_days || 0) - Number(b.failure_days || 0);
    else
      compared = String(a[key] || "").localeCompare(
        String(b[key] || ""),
        "zh-CN",
        { numeric: true },
      );
    // 同状态保留宿主站点优先级，复测和刷新时不打乱熟悉的顺序。
    return compared * (ascending ? 1 : -1);
  });
}
function shortTime(value) {
  if (!value) return "尚未检测";
  const today = new Date().toLocaleDateString("sv-SE");
  return value.startsWith(today)
    ? `今天 ${value.slice(11, 16)}`
    : value.slice(0, 16);
}
function sizeText(value) {
  const number = Number(value || 0);
  if (!number) return "0 B";
  const exponent = Math.min(4, Math.floor(Math.log(number) / Math.log(1024)));
  return `${(number / 1024 ** exponent).toFixed(exponent ? 1 : 0)} ${["B", "KB", "MB", "GB", "TB"][exponent]}`;
}
function planSummary(plan = {}) {
  const interval = Number(plan.monitor_interval || 120);
  const cadence =
    plan.monitor_mode === "fixed"
      ? (plan.monitor_times || []).join("、")
      : `每 ${interval % 60 ? `${interval} 分钟` : `${interval / 60} 小时`}`;
  return {
    window: `${plan.monitor_start || "08:00"} – ${plan.monitor_end || "23:00"}`,
    cadence,
  };
}
function normalizeAccounts(accounts) {
  const list = Array.isArray(accounts) ? accounts : [];
  return list
    .filter((item) => item && typeof item === "object")
    .map((item) => ({
      domain: String(item.domain || "").trim().toLowerCase(),
      username: String(item.username || "").trim(),
      password: String(item.password || ""),
      two_step: String(item.two_step || ""),
      enabled: item.enabled !== false,
    }))
    .filter((item) => item.domain);
}
function validateAccounts(accounts) {
  const errors = [];
  const seen = new Set();
  for (const account of normalizeAccounts(accounts)) {
    if (seen.has(account.domain))
      errors.push(`站点 ${account.domain} 重复配置`);
    seen.add(account.domain);
    if (!account.username) errors.push(`站点 ${account.domain} 缺少用户名`);
  }
  return errors;
}
function validateSettings(config) {
  const errors = [];
  const clock = (value) => /^([01]\d|2[0-3]):[0-5]\d$/.test(String(value));
  if (!clock(config.monitor_start) || !clock(config.monitor_end))
    errors.push("请填写有效的执行时段");
  for (const [key, label, min, max] of [
    ["monitor_failure_days", "异常确认天数", 1, 365],
    ["monitor_interval", "检测间隔", 5, 1440],
    ["timeout", "请求超时", 5, 120],
    ["mteam_warning_days", "登录记录最长间隔", 1, 365],
    ["userdata_stale_days", "数据过期天数", 1, 365],
    ["cleanup_stalled_days", "辅种最少添加天数", 1, 365],
  ]) {
    const n = Number(config[key]);
    if (!Number.isInteger(n) || n < min || n > max)
      errors.push(`${label}需要是 ${min}–${max} 的整数`);
  }
  if (config.monitor_enabled && !config.monitor_modules?.length)
    errors.push("请至少选择一个检测模块");
  if (config.monitor_mode === "fixed") {
    const times = Array.isArray(config.monitor_times)
      ? config.monitor_times
      : String(config.monitor_times || "")
          .replaceAll("，", ",")
          .split(",")
          .map((v) => v.trim());
    if (!times.length || times.some((time) => !clock(time)))
      errors.push("固定时刻请使用 HH:MM，多个时刻以逗号分隔");
    else if (clock(config.monitor_start) && clock(config.monitor_end)) {
      const minutes = (time) =>
        Number(time.slice(0, 2)) * 60 + Number(time.slice(3));
      const start = minutes(config.monitor_start),
        duration = (minutes(config.monitor_end) - start + 1440) % 1440 || 1440;
      if (
        times.some((time) => (minutes(time) - start + 1440) % 1440 > duration)
      )
        errors.push("固定时刻需要位于允许执行的时段内");
    }
  }
  const tag = String(config.cleanup_stalled_tag || "").trim();
  if (!tag || /[,，]/.test(tag)) errors.push("请填写一个完整的辅种标签，不能包含逗号");
  const cron = String(config.cookie_login_cron || "").trim();
  if (config.cookie_login_enabled && !cron)
    errors.push("请填写 Cookie 自动续期的执行周期");
  else if (cron && cron.split(/\s+/).length !== 5)
    errors.push("Cookie 自动续期周期需要是 5 段的 Cron 表达式");
  const captchaUrl = String(config.captcha_base_url || "").trim();
  if (captchaUrl && !/^https?:\/\//i.test(captchaUrl))
    errors.push("多模态端点需要以 http:// 或 https:// 开头");
  const rules = String(config.site_conf || "").trim();
  if (rules) {
    try {
      if (rules.startsWith("{") || rules.startsWith("[")) JSON.parse(rules);
      else
        rules
          .split("\n")
          .filter((line) => line.trim())
          .forEach((line) => {
            const separator = line.indexOf("|");
            if (separator < 1) throw new Error("invalid rule");
            JSON.parse(atob(line.slice(separator + 1).trim()));
          });
    } catch {
      errors.push("适配规则不是有效的 JSON 或 domain|base64(JSON)");
    }
  }
  return errors;
}

const {useModel:_useModel,mergeModels:_mergeModels} = await importShared('vue');

const {resolveComponent:_resolveComponent$1,withModifiers:_withModifiers$1,withKeys:_withKeys$1,createVNode:_createVNode$1,withCtx:_withCtx$1,openBlock:_openBlock$1,createBlock:_createBlock$1} = await importShared('vue');


const {computed: computed$1,onBeforeUnmount,ref: ref$1,watch: watch$1} = await importShared('vue');



const _sfc_main$1 = {
  __name: 'SecretField',
  props: /*@__PURE__*/_mergeModels({
  label: { type: String, required: true },
  secretName: { type: String, required: true },
  hasSavedValue: Boolean,
  active: Boolean,
  disabled: Boolean,
  revealSaved: { type: Function, required: true },
}, {
    "modelValue": { type: String, required: true },
    "modelModifiers": {},
  }),
  emits: ["update:modelValue"],
  setup(__props) {

const props = __props;
const model = _useModel(__props, "modelValue");
const visible = ref$1(false);
const savedValue = ref$1("");
const loading = ref$1(false);
const error = ref$1("");
let requestId = 0;

const fieldValue = computed$1({
  get: () => model.value || savedValue.value,
  set: (value) => {
    savedValue.value = "";
    model.value = value ?? "";
  },
});
const actionLabel = computed$1(() => `${visible.value ? "隐藏" : "显示"} ${props.secretName}`);

function hide() {
  requestId++;
  visible.value = false;
  savedValue.value = "";
  loading.value = false;
  error.value = "";
}

async function toggle() {
  if (visible.value) {
    hide();
    return;
  }
  error.value = "";
  if (model.value) {
    visible.value = true;
    return;
  }
  if (!props.hasSavedValue || loading.value) return;

  const currentRequest = ++requestId;
  loading.value = true;
  try {
    const value = await props.revealSaved();
    if (currentRequest !== requestId) return;
    if (!model.value) savedValue.value = value;
    visible.value = true;
  } catch (err) {
    if (currentRequest === requestId) error.value = err?.message || "读取凭证失败";
  } finally {
    if (currentRequest === requestId) loading.value = false;
  }
}

watch$1(() => props.active && !props.disabled, (isActive) => {
  if (!isActive) hide();
});
onBeforeUnmount(hide);

return (_ctx, _cache) => {
  const _component_v_btn = _resolveComponent$1("v-btn");
  const _component_v_text_field = _resolveComponent$1("v-text-field");

  return (_openBlock$1(), _createBlock$1(_component_v_text_field, {
    modelValue: fieldValue.value,
    "onUpdate:modelValue": _cache[1] || (_cache[1] = $event => ((fieldValue).value = $event)),
    label: __props.label,
    type: visible.value ? 'text' : 'password',
    placeholder: __props.hasSavedValue ? '••••••••' : undefined,
    "persistent-placeholder": __props.hasSavedValue,
    "error-messages": error.value,
    disabled: __props.disabled,
    autocomplete: "new-password",
    variant: "outlined"
  }, {
    "append-inner": _withCtx$1(() => [
      _createVNode$1(_component_v_btn, {
        type: "button",
        icon: visible.value ? 'mdi-eye-off-outline' : 'mdi-eye-outline',
        "aria-label": actionLabel.value,
        title: actionLabel.value,
        disabled: __props.disabled || (!__props.hasSavedValue && !model.value),
        loading: loading.value,
        size: 44,
        variant: "text",
        onClick: _withModifiers$1(toggle, ["stop"]),
        onKeydown: _cache[0] || (_cache[0] = _withKeys$1(_withModifiers$1(() => {}, ["stop"]), ["enter"]))
      }, null, 8, ["icon", "aria-label", "title", "disabled", "loading"])
    ]),
    _: 1
  }, 8, ["modelValue", "label", "type", "placeholder", "persistent-placeholder", "error-messages", "disabled"]))
}
}

};

const {createElementVNode:_createElementVNode,resolveComponent:_resolveComponent,createVNode:_createVNode,createTextVNode:_createTextVNode,withCtx:_withCtx,renderList:_renderList,Fragment:_Fragment,openBlock:_openBlock,createElementBlock:_createElementBlock,toDisplayString:_toDisplayString,createBlock:_createBlock,createCommentVNode:_createCommentVNode,unref:_unref,vShow:_vShow,withDirectives:_withDirectives,withModifiers:_withModifiers,withKeys:_withKeys,normalizeClass:_normalizeClass} = await importShared('vue');


const _hoisted_1 = { class: "stb-settings-header" };
const _hoisted_2 = { class: "stb-settings-body" };
const _hoisted_3 = { class: "stb-settings-section-title" };
const _hoisted_4 = { class: "stb-form-pair" };
const _hoisted_5 = { class: "stb-module-options" };
const _hoisted_6 = { class: "stb-threshold-setting" };
const _hoisted_7 = { key: 0 };
const _hoisted_8 = { key: 0 };
const _hoisted_9 = { key: 0 };
const _hoisted_10 = { class: "stb-form-pair" };
const _hoisted_11 = { class: "stb-settings-section-title" };
const _hoisted_12 = {
  key: 2,
  class: "stb-field-note mb-3",
  role: "status"
};
const _hoisted_13 = { key: 4 };
const _hoisted_14 = {
  key: 1,
  class: "stb-field-note mb-3"
};
const _hoisted_15 = { class: "mb-3" };
const _hoisted_16 = { class: "stb-form-pair" };
const _hoisted_17 = { class: "stb-account-actions" };
const _hoisted_18 = {
  key: 2,
  class: "stb-row-actions mt-3"
};
const _hoisted_19 = { class: "stb-form-pair" };
const _hoisted_20 = { class: "stb-row-actions mt-3" };
const _hoisted_21 = { class: "stb-settings-footer" };

const {computed,nextTick,reactive,ref,watch} = await importShared('vue');

const {useTheme} = await importShared('vuetify');

const _sfc_main = {
  __name: 'SettingsPanel',
  props: {
  initial: { type: Object, default: () => ({}) },
  options: { type: Object, default: () => ({}) },
  accountClient: { type: Object, required: true },
  saving: Boolean,
  busy: Boolean,
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: "sitetoolbox" },
},
  emits: ["save", "close"],
  setup(__props, { emit: __emit }) {

const props = __props;
const emit = __emit;
const tab = ref("monitor");
const hostTheme = useTheme();
const isLight = computed(() => !hostTheme.current.value.dark);
const draft = reactive({ ...DEFAULTS });
const fixedTimes = ref("08:00");
const errors = ref([]);
const original = ref("");
const discard = ref(false);
// 站点账号列表只包含掩码状态，查看原值通过独立接口。
const accounts = ref([]);
const savedAccounts = ref("");
const selectedAccountSite = ref(null);
const accountErrors = ref([]);
const accountNotice = ref("");
const accountsLoading = ref(false);
const accountsLoaded = ref(false);
const accountsSaving = ref(false);
const accountsChanged = computed(() =>
  accountsLoaded.value && JSON.stringify(normalizeAccounts(accounts.value)) !== savedAccounts.value,
);
const accountSites = computed(() => {
  const byDomain = new Map();
  for (const site of props.options.sites || []) {
    if (site.domain && !byDomain.has(site.domain)) byDomain.set(site.domain, site);
  }
  return byDomain;
});
const availableAccountSites = computed(() => {
  const configured = new Set(accounts.value.map(({ domain }) => domain));
  return Array.from(accountSites.value.values()).filter((site) => !configured.has(site.domain));
});
const captchaKey = ref("");
const hasCaptchaKey = ref(false);
const captchaNotice = ref("");
const captchaSaving = ref(false);
const client = createClient(props.api, props.pluginId);
function setAccountRows(response, errorMessage) {
  if (!response.success || !Array.isArray(response.data?.accounts)) {
    throw new Error(response.message || errorMessage);
  }
  accounts.value = response.data.accounts.map((item) => ({ ...item, password: "" }));
  savedAccounts.value = JSON.stringify(normalizeAccounts(accounts.value));
}
async function loadAccounts() {
  if (accountsLoading.value || accountsLoaded.value) return;
  accountsLoading.value = true;
  accountErrors.value = [];
  try {
    const response = await props.accountClient.get("/accounts");
    setAccountRows(response, "读取账号失败");
    hasCaptchaKey.value = Boolean(response.data.has_api_key);
    accountsLoaded.value = true;
  } catch (e) {
    accountErrors.value = [e?.message || "读取账号失败"];
  } finally {
    accountsLoading.value = false;
  }
}
async function saveAccounts() {
  if (!accountsLoaded.value || accountsSaving.value) return;
  accountNotice.value = "";
  accountErrors.value = validateAccounts(accounts.value);
  for (const account of accounts.value) {
    if (account.isNew && !account.password.trim()) {
      accountErrors.value.push(`请填写 ${accountSites.value.get(account.domain)?.title || account.domain} 的密码`);
    }
  }
  if (accountErrors.value.length) return;
  accountsSaving.value = true;
  try {
    const response = await props.accountClient.post("/accounts", {
      accounts: normalizeAccounts(accounts.value),
    });
    setAccountRows(response, "保存账号失败");
    accountNotice.value = response.message || "账号已保存";
  } catch (e) {
    accountErrors.value = [e?.message || "保存账号失败"];
  } finally {
    accountsSaving.value = false;
  }
}
async function saveCaptcha() {
  captchaSaving.value = true;
  captchaNotice.value = "";
  try {
    const response = await client.post("/captcha/config", { api_key: captchaKey.value });
    if (!response.success) throw new Error(response.message || "保存失败");
    hasCaptchaKey.value = Boolean(response.data?.has_api_key);
    captchaNotice.value = response.message || "多模态配置已保存";
    captchaKey.value = "";
  } catch (e) {
    accountErrors.value = [e?.message || "保存失败"];
  } finally {
    captchaSaving.value = false;
  }
}
async function revealCredential(kind, domain) {
  const response = await props.accountClient.post("/credentials/reveal", { kind, domain });
  if (!response.success || !response.data?.value) {
    throw new Error(response.message || "读取凭证失败");
  }
  return response.data.value;
}
async function addAccount(domain) {
  if (!availableAccountSites.value.some((site) => site.domain === domain)) return;
  accounts.value.push({ domain, username: "", password: "", enabled: true, isNew: true });
  await nextTick();
  selectedAccountSite.value = null;
}
function removeAccount(domain) {
  accounts.value = accounts.value.filter((account) => account.domain !== domain);
}
watch(
  () => props.initial,
  (value) => {
    const next = JSON.parse(
      JSON.stringify({
        ...DEFAULTS,
        ...Object.fromEntries(
          Object.keys(DEFAULTS)
            .filter((key) => value[key] !== undefined)
            .map((key) => [key, value[key]]),
        ),
      }),
    );
    if (
      value.monitor_failure_days === undefined &&
      value.rss_failure_days !== undefined
    )
      next.monitor_failure_days = value.rss_failure_days;
    Object.assign(draft, next);
    fixedTimes.value = (
      Array.isArray(next.monitor_times)
        ? next.monitor_times
        : [next.monitor_times]
    ).join(", ");
    original.value = JSON.stringify({
      ...draft,
      monitor_times: fixedTimes.value,
    });
    errors.value = [];
  },
  { immediate: true },
);
watch(
  () => tab.value,
  (value) => {
    if (value === "accounts") loadAccounts();
  },
);
const dirty = computed(
  () =>
    JSON.stringify({ ...draft, monitor_times: fixedTimes.value }) !==
    original.value,
);
function close() {
  if (dirty.value || accountsChanged.value) discard.value = true;
  else emit("close");
}
function submit() {
  const body = {
    ...draft,
    monitor_times: fixedTimes.value
      .replaceAll("，", ",")
      .split(",")
      .map((v) => v.trim())
      .filter(Boolean),
  };
  errors.value = validateSettings(body);
  if (errors.value.length) return;
  for (const key of [
    "monitor_failure_days",
    "monitor_interval",
    "timeout",
    "mteam_warning_days",
    "userdata_stale_days",
    "cleanup_stalled_days",
    "error_retention_days",
  ])
    body[key] = Number(body[key]);
  body.cleanup_stalled_tag = String(body.cleanup_stalled_tag || "").trim();
  emit("save", body);
}

return (_ctx, _cache) => {
  const _component_v_btn = _resolveComponent("v-btn");
  const _component_v_tab = _resolveComponent("v-tab");
  const _component_v_tabs = _resolveComponent("v-tabs");
  const _component_v_alert = _resolveComponent("v-alert");
  const _component_v_switch = _resolveComponent("v-switch");
  const _component_v_text_field = _resolveComponent("v-text-field");
  const _component_v_btn_toggle = _resolveComponent("v-btn-toggle");
  const _component_v_select = _resolveComponent("v-select");
  const _component_v_checkbox = _resolveComponent("v-checkbox");
  const _component_v_autocomplete = _resolveComponent("v-autocomplete");
  const _component_v_divider = _resolveComponent("v-divider");
  const _component_v_textarea = _resolveComponent("v-textarea");
  const _component_v_form = _resolveComponent("v-form");
  const _component_v_spacer = _resolveComponent("v-spacer");
  const _component_v_card_actions = _resolveComponent("v-card-actions");
  const _component_v_card = _resolveComponent("v-card");
  const _component_v_dialog = _resolveComponent("v-dialog");

  return (_openBlock(), _createElementBlock("section", {
    class: _normalizeClass(["stb-settings", { 'stb-is-light': isLight.value }])
  }, [
    _createElementVNode("header", _hoisted_1, [
      _cache[35] || (_cache[35] = _createElementVNode("div", null, [
        _createElementVNode("h2", null, "统一监控与设置"),
        _createElementVNode("p", null, "一次配置，所有检测模块共用。")
      ], -1)),
      _createVNode(_component_v_btn, {
        "aria-label": "关闭设置",
        icon: "mdi-close",
        variant: "text",
        onClick: close
      })
    ]),
    _createVNode(_component_v_tabs, {
      modelValue: tab.value,
      "onUpdate:modelValue": _cache[0] || (_cache[0] = $event => ((tab).value = $event)),
      color: "primary",
      class: "stb-settings-tabs"
    }, {
      default: _withCtx(() => [
        _createVNode(_component_v_tab, { value: "monitor" }, {
          default: _withCtx(() => [...(_cache[36] || (_cache[36] = [
            _createTextVNode("监控计划", -1)
          ]))]),
          _: 1
        }),
        _createVNode(_component_v_tab, { value: "scope" }, {
          default: _withCtx(() => [...(_cache[37] || (_cache[37] = [
            _createTextVNode("范围与策略", -1)
          ]))]),
          _: 1
        }),
        _createVNode(_component_v_tab, { value: "accounts" }, {
          default: _withCtx(() => [...(_cache[38] || (_cache[38] = [
            _createTextVNode("站点账号", -1)
          ]))]),
          _: 1
        }),
        _createVNode(_component_v_tab, { value: "advanced" }, {
          default: _withCtx(() => [...(_cache[39] || (_cache[39] = [
            _createTextVNode("高级适配", -1)
          ]))]),
          _: 1
        })
      ]),
      _: 1
    }, 8, ["modelValue"]),
    _createVNode(_component_v_form, {
      onSubmit: _withModifiers(submit, ["prevent"])
    }, {
      default: _withCtx(() => [
        _createElementVNode("div", _hoisted_2, [
          (errors.value.length)
            ? (_openBlock(), _createBlock(_component_v_alert, {
                key: 0,
                type: "error",
                variant: "tonal",
                class: "mb-5",
                role: "alert"
              }, {
                default: _withCtx(() => [
                  (_openBlock(true), _createElementBlock(_Fragment, null, _renderList(errors.value, (error) => {
                    return (_openBlock(), _createElementBlock("div", { key: error }, _toDisplayString(error), 1))
                  }), 128))
                ]),
                _: 1
              }))
            : _createCommentVNode("", true),
          (__props.busy)
            ? (_openBlock(), _createBlock(_component_v_alert, {
                key: 1,
                type: "info",
                variant: "tonal",
                density: "compact",
                class: "mb-5"
              }, {
                default: _withCtx(() => [...(_cache[40] || (_cache[40] = [
                  _createTextVNode("检测正在运行，可以先编辑，完成后再保存设置。", -1)
                ]))]),
                _: 1
              }))
            : _createCommentVNode("", true),
          _withDirectives(_createElementVNode("div", null, [
            _createElementVNode("div", _hoisted_3, [
              _cache[41] || (_cache[41] = _createElementVNode("div", null, [
                _createElementVNode("h3", null, "统一监控计划"),
                _createElementVNode("p", null, "按服务器时间执行；手动检测不受时段限制。")
              ], -1)),
              _createVNode(_component_v_switch, {
                modelValue: draft.monitor_enabled,
                "onUpdate:modelValue": _cache[1] || (_cache[1] = $event => ((draft.monitor_enabled) = $event)),
                color: "primary",
                label: "启用定时监控",
                inset: "",
                "hide-details": ""
              }, null, 8, ["modelValue"])
            ]),
            _createElementVNode("div", _hoisted_4, [
              _createVNode(_component_v_text_field, {
                modelValue: draft.monitor_start,
                "onUpdate:modelValue": _cache[2] || (_cache[2] = $event => ((draft.monitor_start) = $event)),
                type: "time",
                label: "开始时间",
                "aria-label": "开始时间",
                variant: "outlined",
                density: "comfortable"
              }, null, 8, ["modelValue"]),
              _createVNode(_component_v_text_field, {
                modelValue: draft.monitor_end,
                "onUpdate:modelValue": _cache[3] || (_cache[3] = $event => ((draft.monitor_end) = $event)),
                type: "time",
                label: "结束时间",
                "aria-label": "结束时间",
                variant: "outlined",
                density: "comfortable"
              }, null, 8, ["modelValue"])
            ]),
            _cache[46] || (_cache[46] = _createElementVNode("p", { class: "stb-field-note" }, " 支持跨午夜，例如 22:00–06:00；开始与结束相同表示全天。 ", -1)),
            _cache[47] || (_cache[47] = _createElementVNode("h3", { class: "mt-5 mb-3" }, "执行方式", -1)),
            _createVNode(_component_v_btn_toggle, {
              modelValue: draft.monitor_mode,
              "onUpdate:modelValue": _cache[4] || (_cache[4] = $event => ((draft.monitor_mode) = $event)),
              mandatory: "",
              color: "primary",
              variant: "outlined",
              divided: "",
              class: "mb-4"
            }, {
              default: _withCtx(() => [
                _createVNode(_component_v_btn, {
                  value: "interval",
                  "prepend-icon": "mdi-timer-outline"
                }, {
                  default: _withCtx(() => [...(_cache[42] || (_cache[42] = [
                    _createTextVNode("周期执行", -1)
                  ]))]),
                  _: 1
                }),
                _createVNode(_component_v_btn, {
                  value: "fixed",
                  "prepend-icon": "mdi-clock-outline"
                }, {
                  default: _withCtx(() => [...(_cache[43] || (_cache[43] = [
                    _createTextVNode("固定时刻", -1)
                  ]))]),
                  _: 1
                })
              ]),
              _: 1
            }, 8, ["modelValue"]),
            (draft.monitor_mode === 'interval')
              ? (_openBlock(), _createBlock(_component_v_select, {
                  key: 0,
                  modelValue: draft.monitor_interval,
                  "onUpdate:modelValue": _cache[5] || (_cache[5] = $event => ((draft.monitor_interval) = $event)),
                  items: [
              { title: '每 15 分钟', value: 15 },
              { title: '每 30 分钟', value: 30 },
              { title: '每 1 小时', value: 60 },
              { title: '每 2 小时', value: 120 },
              { title: '每 4 小时', value: 240 },
              { title: '每 6 小时', value: 360 },
              { title: '每天一次', value: 1440 },
            ],
                  label: "执行周期",
                  "aria-label": "执行周期",
                  variant: "outlined",
                  hint: "周期从当天执行时段的开始时间起计算",
                  "persistent-hint": ""
                }, null, 8, ["modelValue"]))
              : (_openBlock(), _createBlock(_component_v_text_field, {
                  key: 1,
                  modelValue: fixedTimes.value,
                  "onUpdate:modelValue": _cache[6] || (_cache[6] = $event => ((fixedTimes).value = $event)),
                  label: "固定执行时刻",
                  "aria-label": "固定执行时刻",
                  placeholder: "08:00, 20:00",
                  variant: "outlined",
                  hint: "多个时刻用逗号分隔，需位于允许执行的时段内",
                  "persistent-hint": ""
                }, null, 8, ["modelValue"])),
            _cache[48] || (_cache[48] = _createElementVNode("h3", { class: "mt-6 mb-1" }, "检测模块", -1)),
            _cache[49] || (_cache[49] = _createElementVNode("p", { class: "stb-field-note" }, " 以下模块共用同一套执行计划和异常确认规则。 ", -1)),
            _createElementVNode("div", _hoisted_5, [
              (_openBlock(true), _createElementBlock(_Fragment, null, _renderList(_unref(MODULES), (label, key) => {
                return (_openBlock(), _createBlock(_component_v_checkbox, {
                  key: key,
                  modelValue: draft.monitor_modules,
                  "onUpdate:modelValue": _cache[7] || (_cache[7] = $event => ((draft.monitor_modules) = $event)),
                  value: key,
                  label: label,
                  color: "primary",
                  "hide-details": "",
                  density: "comfortable"
                }, null, 8, ["modelValue", "value", "label"]))
              }), 128))
            ]),
            _createElementVNode("div", _hoisted_6, [
              _cache[44] || (_cache[44] = _createElementVNode("div", null, [
                _createElementVNode("h3", null, "异常确认天数"),
                _createElementVNode("p", null, "连续异常达到设定天数，才确认问题并提醒。")
              ], -1)),
              _createVNode(_component_v_text_field, {
                modelValue: draft.monitor_failure_days,
                "onUpdate:modelValue": _cache[8] || (_cache[8] = $event => ((draft.monitor_failure_days) = $event)),
                type: "number",
                min: "1",
                max: "365",
                label: "所有模块共用",
                "aria-label": "异常确认天数",
                suffix: "天",
                variant: "outlined",
                "hide-details": ""
              }, null, 8, ["modelValue"])
            ]),
            _createVNode(_component_v_alert, {
              type: "info",
              variant: "tonal",
              density: "compact",
              class: "mt-4"
            }, {
              default: _withCtx(() => [...(_cache[45] || (_cache[45] = [
                _createTextVNode("同一天重复异常只计一天；任何一次成功都会清零，漏测一天重新累计。记录会在重启后保留。", -1)
              ]))]),
              _: 1
            })
          ], 512), [
            [_vShow, tab.value === 'monitor']
          ]),
          _withDirectives(_createElementVNode("div", null, [
            _cache[51] || (_cache[51] = _createElementVNode("h3", { class: "mb-2" }, "站点范围", -1)),
            _cache[52] || (_cache[52] = _createElementVNode("p", { class: "stb-field-note mb-4" }, " 不指定站点时，检测所有已启用站点。登录检查只对 M-Team 站点运行。 ", -1)),
            _createVNode(_component_v_autocomplete, {
              modelValue: draft.site_ids,
              "onUpdate:modelValue": _cache[9] || (_cache[9] = $event => ((draft.site_ids) = $event)),
              items: __props.options.sites || [],
              multiple: "",
              clearable: "",
              label: "监控站点",
              variant: "outlined",
              "menu-props": { maxHeight: 320 }
            }, {
              selection: _withCtx(({ index }) => [
                (index === 0)
                  ? (_openBlock(), _createElementBlock("span", _hoisted_7, "已选择 " + _toDisplayString(draft.site_ids.length) + " 个站点", 1))
                  : _createCommentVNode("", true)
              ]),
              _: 1
            }, 8, ["modelValue", "items"]),
            _createVNode(_component_v_text_field, {
              modelValue: draft.timeout,
              "onUpdate:modelValue": _cache[10] || (_cache[10] = $event => ((draft.timeout) = $event)),
              label: "RSS 请求超时",
              suffix: "秒",
              type: "number",
              min: "5",
              max: "120",
              variant: "outlined"
            }, null, 8, ["modelValue"]),
            _createVNode(_component_v_switch, {
              modelValue: draft.auto_discover,
              "onUpdate:modelValue": _cache[11] || (_cache[11] = $event => ((draft.auto_discover) = $event)),
              label: "未配置 RSS 时自动获取",
              color: "primary",
              "hide-details": ""
            }, null, 8, ["modelValue"]),
            _createVNode(_component_v_switch, {
              modelValue: draft.save_discovered,
              "onUpdate:modelValue": _cache[12] || (_cache[12] = $event => ((draft.save_discovered) = $event)),
              label: "将自动获取的 RSS 保存到站点",
              color: "primary",
              "hide-details": ""
            }, null, 8, ["modelValue"]),
            _createVNode(_component_v_divider, { class: "my-6" }),
            _cache[53] || (_cache[53] = _createElementVNode("h3", { class: "mb-2" }, "种子维护", -1)),
            _createVNode(_component_v_select, {
              modelValue: draft.cleanup_downloader_names,
              "onUpdate:modelValue": _cache[13] || (_cache[13] = $event => ((draft.cleanup_downloader_names) = $event)),
              items: __props.options.downloaders || [],
              multiple: "",
              clearable: "",
              label: "扫描下载器",
              variant: "outlined",
              class: "mt-4"
            }, {
              selection: _withCtx(({ index }) => [
                (index === 0)
                  ? (_openBlock(), _createElementBlock("span", _hoisted_8, "已选择 " + _toDisplayString(draft.cleanup_downloader_names.length) + " 个下载器", 1))
                  : _createCommentVNode("", true)
              ]),
              _: 1
            }, 8, ["modelValue", "items"]),
            _createVNode(_component_v_switch, {
              modelValue: draft.cleanup_auto_cleanup,
              "onUpdate:modelValue": _cache[14] || (_cache[14] = $event => ((draft.cleanup_auto_cleanup) = $event)),
              label: "自动清理已确认异常的缺失种子",
              color: "primary",
              "hide-details": ""
            }, null, 8, ["modelValue"]),
            _cache[54] || (_cache[54] = _createElementVNode("p", { class: "stb-field-note" }, " 只处理达到全局异常天数阈值的种子，删除前再次核对 missingFiles 状态。 ", -1)),
            _createVNode(_component_v_switch, {
              modelValue: draft.cleanup_delete_files,
              "onUpdate:modelValue": _cache[15] || (_cache[15] = $event => ((draft.cleanup_delete_files) = $event)),
              label: "清理时同时删除数据文件",
              color: "warning",
              "hide-details": ""
            }, null, 8, ["modelValue"]),
            (draft.cleanup_delete_files)
              ? (_openBlock(), _createBlock(_component_v_alert, {
                  key: 0,
                  type: "warning",
                  variant: "tonal",
                  density: "compact",
                  class: "mt-3"
                }, {
                  default: _withCtx(() => [...(_cache[50] || (_cache[50] = [
                    _createTextVNode("已开启删除数据文件。手动清理前会再次说明影响范围。", -1)
                  ]))]),
                  _: 1
                }))
              : _createCommentVNode("", true),
            _createVNode(_component_v_divider, { class: "my-6" }),
            _cache[55] || (_cache[55] = _createElementVNode("h3", { class: "mb-2" }, "长期未启动辅种", -1)),
            _cache[56] || (_cache[56] = _createElementVNode("p", { class: "stb-field-note mb-4" }, "仅检查带指定完整标签的暂停任务。分类相同但没有该标签的任务不会纳入。", -1)),
            _createVNode(_component_v_text_field, {
              modelValue: draft.cleanup_stalled_tag,
              "onUpdate:modelValue": _cache[16] || (_cache[16] = $event => ((draft.cleanup_stalled_tag) = $event)),
              label: "必需的辅种标签",
              variant: "outlined",
              hint: "默认 keep_iyuu；只匹配标签完整项",
              "persistent-hint": ""
            }, null, 8, ["modelValue"]),
            _createVNode(_component_v_text_field, {
              modelValue: draft.cleanup_stalled_days,
              "onUpdate:modelValue": _cache[17] || (_cache[17] = $event => ((draft.cleanup_stalled_days) = $event)),
              label: "辅种最少添加天数",
              type: "number",
              min: "1",
              max: "365",
              suffix: "天",
              variant: "outlined",
              class: "mt-4"
            }, null, 8, ["modelValue"]),
            _createVNode(_component_v_switch, {
              modelValue: draft.cleanup_stalled_auto,
              "onUpdate:modelValue": _cache[18] || (_cache[18] = $event => ((draft.cleanup_stalled_auto) = $event)),
              label: "自动清理已确认的长期未启动辅种",
              color: "primary",
              "hide-details": ""
            }, null, 8, ["modelValue"]),
            _cache[57] || (_cache[57] = _createElementVNode("p", { class: "stb-field-note" }, "默认关闭。达到全局连续异常确认天数后，复查仍未启动且同路径无正常任务才可清理；始终只删除任务记录，保留数据文件。", -1)),
            _createVNode(_component_v_divider, { class: "my-6" }),
            _cache[58] || (_cache[58] = _createElementVNode("h3", { class: "mb-2" }, "检测条件", -1)),
            _cache[59] || (_cache[59] = _createElementVNode("p", { class: "stb-field-note mb-4" }, " 这些条件决定单次检测是否异常；连续几天才确认，统一使用“异常确认天数”。 ", -1)),
            _createVNode(_component_v_autocomplete, {
              modelValue: draft.mteam_site_ids,
              "onUpdate:modelValue": _cache[19] || (_cache[19] = $event => ((draft.mteam_site_ids) = $event)),
              items: (__props.options.sites || []).filter((site) => site.mteam),
              multiple: "",
              clearable: "",
              label: "馒头检查站点",
              "aria-label": "馒头检查站点",
              variant: "outlined",
              hint: "留空沿用上方监控站点范围",
              "persistent-hint": "",
              class: "mb-4"
            }, {
              selection: _withCtx(({ index }) => [
                (index === 0)
                  ? (_openBlock(), _createElementBlock("span", _hoisted_9, "已选择 " + _toDisplayString(draft.mteam_site_ids.length) + " 个馒头站点", 1))
                  : _createCommentVNode("", true)
              ]),
              _: 1
            }, 8, ["modelValue", "items"]),
            _createElementVNode("div", _hoisted_10, [
              _createVNode(_component_v_text_field, {
                modelValue: draft.userdata_stale_days,
                "onUpdate:modelValue": _cache[20] || (_cache[20] = $event => ((draft.userdata_stale_days) = $event)),
                type: "number",
                min: "1",
                max: "365",
                label: "用户数据过期时间",
                suffix: "天",
                variant: "outlined"
              }, null, 8, ["modelValue"]),
              _createVNode(_component_v_text_field, {
                modelValue: draft.mteam_warning_days,
                "onUpdate:modelValue": _cache[21] || (_cache[21] = $event => ((draft.mteam_warning_days) = $event)),
                type: "number",
                min: "1",
                max: "365",
                label: "网页登录记录最长间隔",
                suffix: "天",
                variant: "outlined"
              }, null, 8, ["modelValue"])
            ])
          ], 512), [
            [_vShow, tab.value === 'scope']
          ]),
          _withDirectives(_createElementVNode("div", null, [
            _createElementVNode("div", _hoisted_11, [
              _cache[60] || (_cache[60] = _createElementVNode("div", null, [
                _createElementVNode("h3", null, "Cookie 自动续期"),
                _createElementVNode("p", null, "Cookie 失效时用保存的账号重新登录并写回，无需人工干预。")
              ], -1)),
              _createVNode(_component_v_switch, {
                modelValue: draft.cookie_login_enabled,
                "onUpdate:modelValue": _cache[22] || (_cache[22] = $event => ((draft.cookie_login_enabled) = $event)),
                color: "primary",
                label: "启用自动续期",
                inset: "",
                "hide-details": ""
              }, null, 8, ["modelValue"])
            ]),
            _createVNode(_component_v_text_field, {
              modelValue: draft.cookie_login_cron,
              "onUpdate:modelValue": _cache[23] || (_cache[23] = $event => ((draft.cookie_login_cron) = $event)),
              label: "自动续期周期",
              "aria-label": "自动续期周期",
              variant: "outlined",
              hint: "Cron 表达式，5 段，例如 0 */4 * * * 表示每 4 小时",
              "persistent-hint": "",
              class: "mb-4"
            }, null, 8, ["modelValue"]),
            _createVNode(_component_v_alert, {
              type: "info",
              variant: "tonal",
              density: "compact",
              class: "mb-4"
            }, {
              default: _withCtx(() => [...(_cache[61] || (_cache[61] = [
                _createTextVNode("续期使用服务器上的无头浏览器，不依赖统一监控时段；被 Cloudflare 挑战的站点只报告状态，不会反复重登。", -1)
              ]))]),
              _: 1
            }),
            _cache[66] || (_cache[66] = _createElementVNode("h3", { class: "mt-6 mb-1" }, "站点账号", -1)),
            _cache[67] || (_cache[67] = _createElementVNode("p", { class: "stb-field-note mb-4" }, " 从 MoviePilot 已有站点中选择。密码加密保存，已配置的密码留空即可保留。 ", -1)),
            (accountErrors.value.length)
              ? (_openBlock(), _createBlock(_component_v_alert, {
                  key: 0,
                  type: "error",
                  variant: "tonal",
                  density: "compact",
                  class: "mb-4",
                  role: "alert"
                }, {
                  default: _withCtx(() => [
                    (_openBlock(true), _createElementBlock(_Fragment, null, _renderList(accountErrors.value, (error) => {
                      return (_openBlock(), _createElementBlock("div", { key: error }, _toDisplayString(error), 1))
                    }), 128))
                  ]),
                  _: 1
                }))
              : _createCommentVNode("", true),
            (accountNotice.value)
              ? (_openBlock(), _createBlock(_component_v_alert, {
                  key: 1,
                  type: "success",
                  variant: "tonal",
                  density: "compact",
                  class: "mb-4",
                  role: "status"
                }, {
                  default: _withCtx(() => [
                    _createTextVNode(_toDisplayString(accountNotice.value), 1)
                  ]),
                  _: 1
                }))
              : _createCommentVNode("", true),
            (accountsLoading.value)
              ? (_openBlock(), _createElementBlock("div", _hoisted_12, "正在读取账号列表…"))
              : (!accountsLoaded.value && accountErrors.value.length)
                ? (_openBlock(), _createBlock(_component_v_btn, {
                    key: 3,
                    variant: "text",
                    onClick: loadAccounts
                  }, {
                    default: _withCtx(() => [...(_cache[62] || (_cache[62] = [
                      _createTextVNode(" 重新读取账号 ", -1)
                    ]))]),
                    _: 1
                  }))
                : _createCommentVNode("", true),
            (accountsLoaded.value)
              ? (_openBlock(), _createElementBlock("div", _hoisted_13, [
                  (availableAccountSites.value.length)
                    ? (_openBlock(), _createBlock(_component_v_autocomplete, {
                        key: 0,
                        modelValue: selectedAccountSite.value,
                        "onUpdate:modelValue": [
                          _cache[24] || (_cache[24] = $event => ((selectedAccountSite).value = $event)),
                          addAccount
                        ],
                        items: availableAccountSites.value,
                        "item-value": "domain",
                        label: "选择已有站点",
                        variant: "outlined",
                        density: "comfortable",
                        disabled: accountsSaving.value
                      }, null, 8, ["modelValue", "items", "disabled"]))
                    : (Array.isArray(__props.options.sites) && !accounts.value.length)
                      ? (_openBlock(), _createElementBlock("p", _hoisted_14, " 请先在 MoviePilot 站点管理中添加站点。 "))
                      : _createCommentVNode("", true),
                  (_openBlock(true), _createElementBlock(_Fragment, null, _renderList(accounts.value, (account) => {
                    return (_openBlock(), _createElementBlock("div", {
                      key: account.domain,
                      class: "stb-account-row"
                    }, [
                      _createElementVNode("h4", _hoisted_15, _toDisplayString(accountSites.value.get(account.domain)?.title || account.domain), 1),
                      _createElementVNode("div", _hoisted_16, [
                        _createVNode(_component_v_text_field, {
                          modelValue: account.username,
                          "onUpdate:modelValue": $event => ((account.username) = $event),
                          label: "用户名",
                          "aria-label": "用户名",
                          disabled: accountsSaving.value,
                          variant: "outlined",
                          density: "comfortable",
                          onKeydown: _withKeys(_withModifiers(saveAccounts, ["prevent"]), ["enter"])
                        }, null, 8, ["modelValue", "onUpdate:modelValue", "disabled", "onKeydown"]),
                        _createVNode(_sfc_main$1, {
                          modelValue: account.password,
                          "onUpdate:modelValue": $event => ((account.password) = $event),
                          label: account.has_password ? '密码（已配置，留空不变）' : '密码',
                          "aria-label": "密码",
                          "secret-name": "密码",
                          "has-saved-value": account.has_password,
                          active: tab.value === 'accounts',
                          "reveal-saved": () => revealCredential('password', account.domain),
                          disabled: accountsSaving.value,
                          density: "comfortable",
                          onKeydown: _withKeys(_withModifiers(saveAccounts, ["prevent"]), ["enter"])
                        }, null, 8, ["modelValue", "onUpdate:modelValue", "label", "has-saved-value", "active", "reveal-saved", "disabled", "onKeydown"])
                      ]),
                      _createElementVNode("div", _hoisted_17, [
                        _createVNode(_component_v_switch, {
                          modelValue: account.enabled,
                          "onUpdate:modelValue": $event => ((account.enabled) = $event),
                          color: "primary",
                          label: "启用",
                          "hide-details": "",
                          density: "compact",
                          disabled: accountsSaving.value
                        }, null, 8, ["modelValue", "onUpdate:modelValue", "disabled"]),
                        _createVNode(_component_v_btn, {
                          variant: "text",
                          color: "error",
                          "prepend-icon": "mdi-delete-outline",
                          "aria-label": "删除该站点账号",
                          disabled: accountsSaving.value,
                          onClick: $event => (removeAccount(account.domain))
                        }, {
                          default: _withCtx(() => [...(_cache[63] || (_cache[63] = [
                            _createTextVNode("删除", -1)
                          ]))]),
                          _: 1
                        }, 8, ["disabled", "onClick"])
                      ])
                    ]))
                  }), 128)),
                  (accounts.value.length || accountsChanged.value)
                    ? (_openBlock(), _createElementBlock("div", _hoisted_18, [
                        _createVNode(_component_v_btn, {
                          color: "primary",
                          variant: "flat",
                          "prepend-icon": "mdi-content-save-outline",
                          loading: accountsSaving.value,
                          disabled: !accountsChanged.value || accountsSaving.value,
                          onClick: saveAccounts
                        }, {
                          default: _withCtx(() => [...(_cache[64] || (_cache[64] = [
                            _createTextVNode("保存账号", -1)
                          ]))]),
                          _: 1
                        }, 8, ["loading", "disabled"])
                      ]))
                    : _createCommentVNode("", true)
                ]))
              : _createCommentVNode("", true),
            _cache[68] || (_cache[68] = _createElementVNode("h3", { class: "mt-8 mb-1" }, "验证码识别（多模态）", -1)),
            _cache[69] || (_cache[69] = _createElementVNode("p", { class: "stb-field-note mb-4" }, " 登录遇到图形验证码时，用多模态模型识别。需要 OpenAI 兼容的 chat/completions 端点。 ", -1)),
            _createElementVNode("div", _hoisted_19, [
              _createVNode(_component_v_text_field, {
                modelValue: draft.captcha_base_url,
                "onUpdate:modelValue": _cache[25] || (_cache[25] = $event => ((draft.captcha_base_url) = $event)),
                label: "接口地址",
                "aria-label": "多模态接口地址",
                variant: "outlined",
                placeholder: "https://api.example.com/v1"
              }, null, 8, ["modelValue"]),
              _createVNode(_component_v_text_field, {
                modelValue: draft.captcha_model,
                "onUpdate:modelValue": _cache[26] || (_cache[26] = $event => ((draft.captcha_model) = $event)),
                label: "模型名称",
                "aria-label": "多模态模型名称",
                variant: "outlined",
                placeholder: "支持图片输入的模型"
              }, null, 8, ["modelValue"])
            ]),
            _createVNode(_sfc_main$1, {
              modelValue: captchaKey.value,
              "onUpdate:modelValue": _cache[27] || (_cache[27] = $event => ((captchaKey).value = $event)),
              label: "API Key",
              "aria-label": "多模态 API Key",
              "secret-name": "API 密钥",
              "has-saved-value": hasCaptchaKey.value,
              active: tab.value === 'accounts',
              "reveal-saved": () => revealCredential('api_key'),
              disabled: captchaSaving.value,
              hint: "留空保留已保存的密钥",
              "persistent-hint": ""
            }, null, 8, ["modelValue", "has-saved-value", "active", "reveal-saved", "disabled"]),
            (captchaNotice.value)
              ? (_openBlock(), _createBlock(_component_v_alert, {
                  key: 5,
                  type: "success",
                  variant: "tonal",
                  density: "compact",
                  class: "mt-3"
                }, {
                  default: _withCtx(() => [
                    _createTextVNode(_toDisplayString(captchaNotice.value), 1)
                  ]),
                  _: 1
                }))
              : _createCommentVNode("", true),
            _createElementVNode("div", _hoisted_20, [
              _createVNode(_component_v_btn, {
                variant: "text",
                "prepend-icon": "mdi-content-save-outline",
                loading: captchaSaving.value,
                disabled: captchaSaving.value,
                onClick: saveCaptcha
              }, {
                default: _withCtx(() => [...(_cache[65] || (_cache[65] = [
                  _createTextVNode("保存密钥", -1)
                ]))]),
                _: 1
              }, 8, ["loading", "disabled"])
            ])
          ], 512), [
            [_vShow, tab.value === 'accounts']
          ]),
          _withDirectives(_createElementVNode("div", null, [
            _createVNode(_component_v_switch, {
              modelValue: draft.enabled,
              "onUpdate:modelValue": _cache[28] || (_cache[28] = $event => ((draft.enabled) = $event)),
              color: "primary",
              label: "启用站点工具箱",
              "hide-details": ""
            }, null, 8, ["modelValue"]),
            _createVNode(_component_v_switch, {
              modelValue: draft.patch_userdata,
              "onUpdate:modelValue": _cache[29] || (_cache[29] = $event => ((draft.patch_userdata) = $event)),
              color: "primary",
              label: "启用用户数据解析规则",
              "hide-details": ""
            }, null, 8, ["modelValue"]),
            _createVNode(_component_v_select, {
              modelValue: draft.error_retention_days,
              "onUpdate:modelValue": _cache[30] || (_cache[30] = $event => ((draft.error_retention_days) = $event)),
              items: [
              { title: '1 天', value: 1 },
              { title: '3 天', value: 3 },
              { title: '7 天', value: 7 },
            ],
              label: "系统错误保留时间",
              "aria-label": "系统错误保留时间",
              variant: "outlined",
              class: "mt-5"
            }, null, 8, ["modelValue"]),
            _cache[70] || (_cache[70] = _createElementVNode("h3", { class: "mb-2" }, "站点适配规则", -1)),
            _cache[71] || (_cache[71] = _createElementVNode("p", { class: "stb-field-note mb-4" }, " 兼容 JSON、JSON 数组和 domain|base64(JSON)。请勿将账号、Cookie 或密钥写入规则。 ", -1)),
            _createVNode(_component_v_textarea, {
              modelValue: draft.site_conf,
              "onUpdate:modelValue": _cache[31] || (_cache[31] = $event => ((draft.site_conf) = $event)),
              label: "规则内容",
              "aria-label": "规则内容",
              variant: "outlined",
              rows: "12",
              "no-resize": "",
              spellcheck: "false",
              class: "stb-code-input"
            }, null, 8, ["modelValue"])
          ], 512), [
            [_vShow, tab.value === 'advanced']
          ])
        ]),
        _createElementVNode("footer", _hoisted_21, [
          _createElementVNode("span", null, _toDisplayString(accountsChanged.value ? "账号有未保存的修改" : dirty.value ? "有未保存的修改" : "设置已同步"), 1),
          _createVNode(_component_v_btn, {
            variant: "text",
            onClick: close
          }, {
            default: _withCtx(() => [...(_cache[72] || (_cache[72] = [
              _createTextVNode("取消", -1)
            ]))]),
            _: 1
          }),
          _createVNode(_component_v_btn, {
            type: "submit",
            color: "primary",
            variant: "flat",
            "prepend-icon": "mdi-content-save-outline",
            loading: __props.saving,
            disabled: __props.busy || __props.saving || accountsChanged.value
          }, {
            default: _withCtx(() => [...(_cache[73] || (_cache[73] = [
              _createTextVNode("保存设置", -1)
            ]))]),
            _: 1
          }, 8, ["loading", "disabled"])
        ])
      ]),
      _: 1
    }),
    _createVNode(_component_v_dialog, {
      modelValue: discard.value,
      "onUpdate:modelValue": _cache[34] || (_cache[34] = $event => ((discard).value = $event)),
      "max-width": "420"
    }, {
      default: _withCtx(() => [
        _createVNode(_component_v_card, {
          title: "放弃未保存的修改？",
          text: "这次修改尚未保存，关闭后将恢复原设置。"
        }, {
          default: _withCtx(() => [
            _createVNode(_component_v_card_actions, null, {
              default: _withCtx(() => [
                _createVNode(_component_v_spacer),
                _createVNode(_component_v_btn, {
                  onClick: _cache[32] || (_cache[32] = $event => (discard.value = false))
                }, {
                  default: _withCtx(() => [...(_cache[74] || (_cache[74] = [
                    _createTextVNode("继续编辑", -1)
                  ]))]),
                  _: 1
                }),
                _createVNode(_component_v_btn, {
                  color: "primary",
                  onClick: _cache[33] || (_cache[33] = $event => {
              discard.value = false;
              emit('close');
            })
                }, {
                  default: _withCtx(() => [...(_cache[75] || (_cache[75] = [
                    _createTextVNode("放弃修改", -1)
                  ]))]),
                  _: 1
                })
              ]),
              _: 1
            })
          ]),
          _: 1
        })
      ]),
      _: 1
    }, 8, ["modelValue"])
  ], 2))
}
}

};

export { DEFAULTS as D, MODULES as M, _sfc_main as _, sortedSites as a, shortTime as b, createClient as c, sizeText as d, matchesSite as m, planSummary as p, stateInfo as s };
