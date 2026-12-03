<script setup>
import { computed, onBeforeUnmount, ref, watch } from "vue";

const props = defineProps({
  label: { type: String, required: true },
  secretName: { type: String, required: true },
  hasSavedValue: Boolean,
  active: Boolean,
  disabled: Boolean,
  revealSaved: { type: Function, required: true },
});
const model = defineModel({ type: String, required: true });
const visible = ref(false);
const savedValue = ref("");
const loading = ref(false);
const error = ref("");
let requestId = 0;

const fieldValue = computed({
  get: () => model.value || savedValue.value,
  set: (value) => {
    savedValue.value = "";
    model.value = value ?? "";
  },
});
const actionLabel = computed(() => `${visible.value ? "隐藏" : "显示"} ${props.secretName}`);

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

watch(() => props.active && !props.disabled, (isActive) => {
  if (!isActive) hide();
});
onBeforeUnmount(hide);
</script>

<template>
  <v-text-field
    v-model="fieldValue"
    :label="label"
    :type="visible ? 'text' : 'password'"
    :placeholder="hasSavedValue ? '••••••••' : undefined"
    :persistent-placeholder="hasSavedValue"
    :error-messages="error"
    :disabled="disabled"
    autocomplete="new-password"
    variant="outlined"
  >
    <template #append-inner>
      <v-btn
        type="button"
        :icon="visible ? 'mdi-eye-off-outline' : 'mdi-eye-outline'"
        :aria-label="actionLabel"
        :title="actionLabel"
        :disabled="disabled || (!hasSavedValue && !model)"
        :loading="loading"
        :size="44"
        variant="text"
        @click.stop="toggle"
        @keydown.enter.stop
      />
    </template>
  </v-text-field>
</template>
