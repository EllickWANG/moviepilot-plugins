<script setup>
import { computed, nextTick, reactive, ref, watch } from "vue";
import { useTheme } from "vuetify";
import { DEFAULTS, MODULES, normalizeAccounts, validateAccounts, validateSettings } from "../lib/model";
import { createClient } from "../lib/client";
import SecretField from "./SecretField.vue";
const props = defineProps({
  initial: { type: Object, default: () => ({}) },
  options: { type: Object, default: () => ({}) },
  accountClient: { type: Object, required: true },
  saving: Boolean,
  busy: Boolean,
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: "sitetoolbox" },
});
const emit = defineEmits(["save", "close"]);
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
</script>
<template>
  <section class="stb-settings" :class="{ 'stb-is-light': isLight }">
    <header class="stb-settings-header">
      <div>
        <h2>统一监控与设置</h2>
        <p>一次配置，所有检测模块共用。</p>
      </div>
      <v-btn
        aria-label="关闭设置"
        icon="mdi-close"
        variant="text"
        @click="close"
      />
    </header>
    <v-tabs v-model="tab" color="primary" class="stb-settings-tabs"
      ><v-tab value="monitor">监控计划</v-tab
      ><v-tab value="scope">范围与策略</v-tab
      ><v-tab value="accounts">站点账号</v-tab
      ><v-tab value="advanced">高级适配</v-tab></v-tabs
    >
    <v-form @submit.prevent="submit">
      <div class="stb-settings-body">
        <v-alert
          v-if="errors.length"
          type="error"
          variant="tonal"
          class="mb-5"
          role="alert"
          ><div v-for="error in errors" :key="error">{{ error }}</div></v-alert
        >
        <v-alert
          v-if="busy"
          type="info"
          variant="tonal"
          density="compact"
          class="mb-5"
          >检测正在运行，可以先编辑，完成后再保存设置。</v-alert
        >
        <div v-show="tab === 'monitor'">
          <div class="stb-settings-section-title">
            <div>
              <h3>统一监控计划</h3>
              <p>按服务器时间执行；手动检测不受时段限制。</p>
            </div>
            <v-switch
              v-model="draft.monitor_enabled"
              color="primary"
              label="启用定时监控"
              inset
              hide-details
            />
          </div>
          <div class="stb-form-pair">
            <v-text-field
              v-model="draft.monitor_start"
              type="time"
              label="开始时间"
              aria-label="开始时间"
              variant="outlined"
              density="comfortable"
            /><v-text-field
              v-model="draft.monitor_end"
              type="time"
              label="结束时间"
              aria-label="结束时间"
              variant="outlined"
              density="comfortable"
            />
          </div>
          <p class="stb-field-note">
            支持跨午夜，例如 22:00–06:00；开始与结束相同表示全天。
          </p>
          <h3 class="mt-5 mb-3">执行方式</h3>
          <v-btn-toggle
            v-model="draft.monitor_mode"
            mandatory
            color="primary"
            variant="outlined"
            divided
            class="mb-4"
            ><v-btn value="interval" prepend-icon="mdi-timer-outline"
              >周期执行</v-btn
            ><v-btn value="fixed" prepend-icon="mdi-clock-outline"
              >固定时刻</v-btn
            ></v-btn-toggle
          >
          <v-select
            v-if="draft.monitor_mode === 'interval'"
            v-model="draft.monitor_interval"
            :items="[
              { title: '每 15 分钟', value: 15 },
              { title: '每 30 分钟', value: 30 },
              { title: '每 1 小时', value: 60 },
              { title: '每 2 小时', value: 120 },
              { title: '每 4 小时', value: 240 },
              { title: '每 6 小时', value: 360 },
              { title: '每天一次', value: 1440 },
            ]"
            label="执行周期"
            aria-label="执行周期"
            variant="outlined"
            hint="周期从当天执行时段的开始时间起计算"
            persistent-hint
          />
          <v-text-field
            v-else
            v-model="fixedTimes"
            label="固定执行时刻"
            aria-label="固定执行时刻"
            placeholder="08:00, 20:00"
            variant="outlined"
            hint="多个时刻用逗号分隔，需位于允许执行的时段内"
            persistent-hint
          />
          <h3 class="mt-6 mb-1">检测模块</h3>
          <p class="stb-field-note">
            以下模块共用同一套执行计划和异常确认规则。
          </p>
          <div class="stb-module-options">
            <v-checkbox
              v-for="(label, key) in MODULES"
              :key="key"
              v-model="draft.monitor_modules"
              :value="key"
              :label="label"
              color="primary"
              hide-details
              density="comfortable"
            />
          </div>
          <div class="stb-threshold-setting">
            <div>
              <h3>异常确认天数</h3>
              <p>连续异常达到设定天数，才确认问题并提醒。</p>
            </div>
            <v-text-field
              v-model="draft.monitor_failure_days"
              type="number"
              min="1"
              max="365"
              label="所有模块共用"
              aria-label="异常确认天数"
              suffix="天"
              variant="outlined"
              hide-details
            />
          </div>
          <v-alert type="info" variant="tonal" density="compact" class="mt-4"
            >同一天重复异常只计一天；任何一次成功都会清零，漏测一天重新累计。记录会在重启后保留。</v-alert
          >
        </div>
        <div v-show="tab === 'scope'">
          <h3 class="mb-2">站点范围</h3>
          <p class="stb-field-note mb-4">
            不指定站点时，检测所有已启用站点。登录检查只对 M-Team 站点运行。
          </p>
          <v-autocomplete
            v-model="draft.site_ids"
            :items="options.sites || []"
            multiple
            clearable
            label="监控站点"
            variant="outlined"
            :menu-props="{ maxHeight: 320 }"
            ><template #selection="{ index }"
              ><span v-if="index === 0"
                >已选择 {{ draft.site_ids.length }} 个站点</span
              ></template
            ></v-autocomplete
          >
          <v-text-field
            v-model="draft.timeout"
            label="RSS 请求超时"
            suffix="秒"
            type="number"
            min="5"
            max="120"
            variant="outlined"
          />
          <v-switch
            v-model="draft.auto_discover"
            label="未配置 RSS 时自动获取"
            color="primary"
            hide-details
          /><v-switch
            v-model="draft.save_discovered"
            label="将自动获取的 RSS 保存到站点"
            color="primary"
            hide-details
          />
          <v-divider class="my-6" />
          <h3 class="mb-2">种子维护</h3>
          <v-select
            v-model="draft.cleanup_downloader_names"
            :items="options.downloaders || []"
            multiple
            clearable
            label="扫描下载器"
            variant="outlined"
            class="mt-4"
            ><template #selection="{ index }"
              ><span v-if="index === 0"
                >已选择
                {{ draft.cleanup_downloader_names.length }} 个下载器</span
              ></template
            ></v-select
          >
          <v-switch
            v-model="draft.cleanup_auto_cleanup"
            label="自动清理已确认异常的缺失种子"
            color="primary"
            hide-details
          />
          <p class="stb-field-note">
            只处理达到全局异常天数阈值的种子，删除前再次核对 missingFiles 状态。
          </p>
          <v-switch
            v-model="draft.cleanup_delete_files"
            label="清理时同时删除数据文件"
            color="warning"
            hide-details
          /><v-alert
            v-if="draft.cleanup_delete_files"
            type="warning"
            variant="tonal"
            density="compact"
            class="mt-3"
            >已开启删除数据文件。手动清理前会再次说明影响范围。</v-alert
          >
          <v-divider class="my-6" />
          <h3 class="mb-2">长期未启动辅种</h3>
          <p class="stb-field-note mb-4">仅检查带指定完整标签的暂停任务。分类相同但没有该标签的任务不会纳入。</p>
          <v-text-field v-model="draft.cleanup_stalled_tag" label="必需的辅种标签" variant="outlined" hint="默认 keep_iyuu；只匹配标签完整项" persistent-hint />
          <v-text-field v-model="draft.cleanup_stalled_days" label="辅种最少添加天数" type="number" min="1" max="365" suffix="天" variant="outlined" class="mt-4" />
          <v-switch v-model="draft.cleanup_stalled_auto" label="自动清理已确认的长期未启动辅种" color="primary" hide-details />
          <p class="stb-field-note">默认关闭。达到全局连续异常确认天数后，复查仍未启动且同路径无正常任务才可清理；始终只删除任务记录，保留数据文件。</p>
          <v-divider class="my-6" />
          <h3 class="mb-2">检测条件</h3>
          <p class="stb-field-note mb-4">
            这些条件决定单次检测是否异常；连续几天才确认，统一使用“异常确认天数”。
          </p>
          <v-autocomplete
            v-model="draft.mteam_site_ids"
            :items="(options.sites || []).filter((site) => site.mteam)"
            multiple
            clearable
            label="馒头检查站点"
            aria-label="馒头检查站点"
            variant="outlined"
            hint="留空沿用上方监控站点范围"
            persistent-hint
            class="mb-4"
            ><template #selection="{ index }"
              ><span v-if="index === 0"
                >已选择 {{ draft.mteam_site_ids.length }} 个馒头站点</span
              ></template
            ></v-autocomplete
          >
          <div class="stb-form-pair">
            <v-text-field
              v-model="draft.userdata_stale_days"
              type="number"
              min="1"
              max="365"
              label="用户数据过期时间"
              suffix="天"
              variant="outlined"
            /><v-text-field
              v-model="draft.mteam_warning_days"
              type="number"
              min="1"
              max="365"
              label="网页登录记录最长间隔"
              suffix="天"
              variant="outlined"
            />
          </div>
        </div>
        <div v-show="tab === 'accounts'">
          <div class="stb-settings-section-title">
            <div>
              <h3>Cookie 自动续期</h3>
              <p>Cookie 失效时用保存的账号重新登录并写回，无需人工干预。</p>
            </div>
            <v-switch
              v-model="draft.cookie_login_enabled"
              color="primary"
              label="启用自动续期"
              inset
              hide-details
            />
          </div>
          <v-text-field
            v-model="draft.cookie_login_cron"
            label="自动续期周期"
            aria-label="自动续期周期"
            variant="outlined"
            hint="Cron 表达式，5 段，例如 0 */4 * * * 表示每 4 小时"
            persistent-hint
            class="mb-4"
          />
          <v-alert type="info" variant="tonal" density="compact" class="mb-4"
            >续期使用服务器上的无头浏览器，不依赖统一监控时段；被 Cloudflare 挑战的站点只报告状态，不会反复重登。</v-alert
          >
          <h3 class="mt-6 mb-1">站点账号</h3>
          <p class="stb-field-note mb-4">
            从 MoviePilot 已有站点中选择。密码加密保存，已配置的密码留空即可保留。
          </p>
          <v-alert
            v-if="accountErrors.length"
            type="error"
            variant="tonal"
            density="compact"
            class="mb-4"
            role="alert"
            ><div v-for="error in accountErrors" :key="error">{{ error }}</div></v-alert
          >
          <v-alert
            v-if="accountNotice"
            type="success"
            variant="tonal"
            density="compact"
            class="mb-4"
            role="status"
            >{{ accountNotice }}</v-alert
          >
          <div v-if="accountsLoading" class="stb-field-note mb-3" role="status">正在读取账号列表…</div>
          <v-btn v-else-if="!accountsLoaded && accountErrors.length" variant="text" @click="loadAccounts">
            重新读取账号
          </v-btn>
          <div v-if="accountsLoaded">
            <v-autocomplete
              v-if="availableAccountSites.length"
              v-model="selectedAccountSite"
              :items="availableAccountSites"
              item-value="domain"
              label="选择已有站点"
              variant="outlined"
              density="comfortable"
              :disabled="accountsSaving"
              @update:model-value="addAccount"
            />
            <p v-else-if="Array.isArray(options.sites) && !accounts.length" class="stb-field-note mb-3">
              请先在 MoviePilot 站点管理中添加站点。
            </p>
            <div v-for="account in accounts" :key="account.domain" class="stb-account-row">
              <h4 class="mb-3">{{ accountSites.get(account.domain)?.title || account.domain }}</h4>
              <div class="stb-form-pair">
                <v-text-field
                  v-model="account.username"
                  label="用户名"
                  aria-label="用户名"
                  :disabled="accountsSaving"
                  variant="outlined"
                  density="comfortable"
                  @keydown.enter.prevent="saveAccounts"
                /><SecretField
                  v-model="account.password"
                  :label="account.has_password ? '密码（已配置，留空不变）' : '密码'"
                  aria-label="密码"
                  secret-name="密码"
                  :has-saved-value="account.has_password"
                  :active="tab === 'accounts'"
                  :reveal-saved="() => revealCredential('password', account.domain)"
                  :disabled="accountsSaving"
                  density="comfortable"
                  @keydown.enter.prevent="saveAccounts"
                />
              </div>
              <div class="stb-account-actions">
                <v-switch
                  v-model="account.enabled"
                  color="primary"
                  label="启用"
                  hide-details
                  density="compact"
                  :disabled="accountsSaving"
                /><v-btn
                  variant="text"
                  color="error"
                  prepend-icon="mdi-delete-outline"
                  aria-label="删除该站点账号"
                  :disabled="accountsSaving"
                  @click="removeAccount(account.domain)"
                  >删除</v-btn
                >
              </div>
            </div>
            <div v-if="accounts.length || accountsChanged" class="stb-row-actions mt-3">
              <v-btn
                color="primary"
                variant="flat"
                prepend-icon="mdi-content-save-outline"
                :loading="accountsSaving"
                :disabled="!accountsChanged || accountsSaving"
                @click="saveAccounts"
                >保存账号</v-btn
              >
            </div>
          </div>
          <h3 class="mt-8 mb-1">验证码识别（多模态）</h3>
          <p class="stb-field-note mb-4">
            登录遇到图形验证码时，用多模态模型识别。需要 OpenAI 兼容的 chat/completions 端点。
          </p>
          <div class="stb-form-pair">
            <v-text-field
              v-model="draft.captcha_base_url"
              label="接口地址"
              aria-label="多模态接口地址"
              variant="outlined"
              placeholder="https://api.example.com/v1"
            /><v-text-field
              v-model="draft.captcha_model"
              label="模型名称"
              aria-label="多模态模型名称"
              variant="outlined"
              placeholder="支持图片输入的模型"
            />
          </div>
          <SecretField
            v-model="captchaKey"
            label="API Key"
            aria-label="多模态 API Key"
            secret-name="API 密钥"
            :has-saved-value="hasCaptchaKey"
            :active="tab === 'accounts'"
            :reveal-saved="() => revealCredential('api_key')"
            :disabled="captchaSaving"
            hint="留空保留已保存的密钥"
            persistent-hint
          />
          <v-alert
            v-if="captchaNotice"
            type="success"
            variant="tonal"
            density="compact"
            class="mt-3"
            >{{ captchaNotice }}</v-alert
          >
          <div class="stb-row-actions mt-3">
            <v-btn
              variant="text"
              prepend-icon="mdi-content-save-outline"
              :loading="captchaSaving"
              :disabled="captchaSaving"
              @click="saveCaptcha"
              >保存密钥</v-btn
            >
          </div>
        </div>
        <div v-show="tab === 'advanced'">
          <v-switch
            v-model="draft.enabled"
            color="primary"
            label="启用站点工具箱"
            hide-details
          /><v-switch
            v-model="draft.patch_userdata"
            color="primary"
            label="启用用户数据解析规则"
            hide-details
          />
          <v-select
            v-model="draft.error_retention_days"
            :items="[
              { title: '1 天', value: 1 },
              { title: '3 天', value: 3 },
              { title: '7 天', value: 7 },
            ]"
            label="系统错误保留时间"
            aria-label="系统错误保留时间"
            variant="outlined"
            class="mt-5"
          />
          <h3 class="mb-2">站点适配规则</h3>
          <p class="stb-field-note mb-4">
            兼容 JSON、JSON 数组和 domain|base64(JSON)。请勿将账号、Cookie
            或密钥写入规则。
          </p>
          <v-textarea
            v-model="draft.site_conf"
            label="规则内容"
            aria-label="规则内容"
            variant="outlined"
            rows="12"
            no-resize
            spellcheck="false"
            class="stb-code-input"
          />
        </div>
      </div>
      <footer class="stb-settings-footer">
        <span>{{ accountsChanged ? "账号有未保存的修改" : dirty ? "有未保存的修改" : "设置已同步" }}</span
        ><v-btn variant="text" @click="close">取消</v-btn
        ><v-btn
          type="submit"
          color="primary"
          variant="flat"
          prepend-icon="mdi-content-save-outline"
          :loading="saving"
          :disabled="busy || saving || accountsChanged"
          >保存设置</v-btn
        >
      </footer>
    </v-form>
    <v-dialog v-model="discard" max-width="420"
      ><v-card
        title="放弃未保存的修改？"
        text="这次修改尚未保存，关闭后将恢复原设置。"
        ><v-card-actions
          ><v-spacer /><v-btn @click="discard = false">继续编辑</v-btn
          ><v-btn
            color="primary"
            @click="
              discard = false;
              emit('close');
            "
            >放弃修改</v-btn
          ></v-card-actions
        ></v-card
      ></v-dialog
    >
  </section>
</template>
